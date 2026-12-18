""" "Explain my day": server-side validation of a SESSION_DEBRIEF's ``trade_explanations``.

The agent writes the prose; alt-agi checks it against the run's evidence ledger. Hard
rules (a violation rejects the publish with a 422 naming the item, and fails run
verification when re-checked):

* every item cites evidence (``grounded_in``) from this run's ledger, and the ``symbol``
  appears in that cited evidence;
* an **entered** trade cites the session's TRADE_OUTCOME read (``get_snapshot`` of a
  TRADE_OUTCOME snapshot whose session date / environment / strategy are the run's) and
  is one of its ``closed_trades``: no fabricated trades. If several TRADE_OUTCOME reads
  are cited, the latest snapshot (``recorded_at``) is authoritative;
* its ``exit_reason`` equals that trade's ``close_reason`` and its ``pnl`` equals the
  trade's ``gross_pnl`` to the cent (|diff| <= 0.005). A symbol traded N times needs N
  distinct matching items at most;
* a ``tier`` must be recorded for that symbol in the cited evidence (a ranking read with
  ``{"symbol": S, "tier": T}`` or a ``{S: T}`` map) — otherwise leave it out ("not
  recorded");
* every number in ``entry_reason`` / ``skip_reason`` / ``explanation`` appears in the
  evidence the item cites (agent_tier/evidence/ number rules), and every ticker or id
  those texts name appears in that evidence;
* explanations are account data: never on a ``public`` / PUBLIC_OBSERVATION record.

Coverage (``explanation_coverage``) is computed here, stamped by the MCP publish tool and
re-checked on write: ``complete`` when every closed trade of the authoritative
TRADE_OUTCOME has a matching entered explanation, ``incomplete`` (with
``missing_symbols``) otherwise, ``not_assessed`` when the debrief cites no TRADE_OUTCOME.
An incomplete debrief is accepted but flagged (record + read API); it is not a hard error.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any
from alt_agi.contracts.core import SourceType


def _as_dict(value: Any) -> dict[str, Any]:
    """``value`` if it is a dict, else a new empty dict."""
    return value if isinstance(value, dict) else {}


PNL_TOLERANCE = Decimal("0.005")
_RAW_TOKEN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9_.:/-]*[A-Za-z0-9])?")
# Upper-case words a plain-English trade explanation may use that name no instrument.
_TEXT_STOP = frozenset(
    {
        "US",
        "EOD",
        "PNL",
        "AM",
        "PM",
        "EST",
        "EDT",
        "RTH",
        "OTO",
        "TTL",
        "GTC",
        "NYSE",
        "USD",
        "OR",
        "ETF",
        "IPO",
        "ORB",
        "ATR",
        "RVOL",
        "VWAP",
        "SMA",
        "EMA",
        "RSI",
    }
)


def _ids(value: Any) -> list[str]:
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def _dec(value: Any) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        d = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return d if d.is_finite() else None


# ── TRADE_OUTCOME reads in the ledger ────────────────────────────────────────


def trade_outcome_snapshot(entry: dict[str, Any] | None) -> dict[str, Any] | None:
    """The snapshot object of a kept ``get_snapshot`` read of a TRADE_OUTCOME, else None."""
    if not entry or entry.get("tool") != "get_snapshot" or not entry.get("payload_kept"):
        return None
    snap = entry.get("payload")
    if not isinstance(snap, dict) or snap.get("snapshot_type") != "TRADE_OUTCOME":
        return None
    return snap


def _snapshot_scope_error(
    snap: dict[str, Any], session_date: str | None, environment: str | None, strategy_id: str | None
) -> str | None:
    ctx = _as_dict(snap.get("context"))
    payload = _as_dict(snap.get("payload"))
    sd = ctx.get("session_date") or payload.get("session_date")
    if session_date and sd != session_date:
        return f"is the TRADE_OUTCOME of session {sd!r}, not the run's session {session_date!r}"
    if environment and ctx.get("environment") != environment:
        return f"is a TRADE_OUTCOME of environment {ctx.get('environment')!r}, not {environment!r}"
    if strategy_id and ctx.get("strategy_id") not in (None, "", strategy_id):
        return f"is a TRADE_OUTCOME of strategy {ctx.get('strategy_id')!r}, not {strategy_id!r}"
    return None


def authoritative_outcome(
    cited: list[str],
    entries: dict[str, dict[str, Any]],
    *,
    session_date: str | None,
    environment: str | None,
    strategy_id: str | None,
) -> tuple[str | None, dict[str, Any] | None]:
    """(evidence id, snapshot) of the latest in-scope TRADE_OUTCOME read among ``cited``."""
    best: tuple[str, str, dict[str, Any]] | None = None
    for eid in dict.fromkeys(cited):
        snap = trade_outcome_snapshot(entries.get(eid))
        if snap is None or _snapshot_scope_error(snap, session_date, environment, strategy_id):
            continue
        key = str(snap.get("recorded_at") or snap.get("available_at") or "")
        if best is None or key > best[0]:
            best = (key, eid, snap)
    return (best[1], best[2]) if best else (None, None)


def closed_trades(snap: dict[str, Any] | None) -> list[dict[str, Any]]:
    payload = _as_dict(snap.get("payload")) if isinstance(snap, dict) else {}
    return [t for t in payload.get("closed_trades") or [] if isinstance(t, dict) and t.get("symbol")]


# ── matching ─────────────────────────────────────────────────────────────────


def _pnl_matches(pnl: Any, gross: Any) -> bool:
    a, b = _dec(pnl), _dec(gross)
    return a is not None and b is not None and abs(a - b) <= PNL_TOLERANCE


def _match_one(where: str, item: dict[str, Any], trades: list[dict[str, Any]], free: list[int]) -> int | str:
    """Index of the free closed trade ``item`` matches exactly, else the mismatch error."""
    exact = [
        j
        for j in free
        if trades[j].get("close_reason") == item.get("exit_reason")
        and _pnl_matches(item.get("pnl"), trades[j].get("gross_pnl"))
    ]
    if exact:
        return exact[0]
    t = trades[free[0]]
    if not any(trades[j].get("close_reason") == item.get("exit_reason") for j in free):
        return (
            f"{where}: exit_reason {item.get('exit_reason')!r} does not match TRADE_OUTCOME "
            f"close_reason {t.get('close_reason')!r} — copy close_reason verbatim"
        )
    return (
        f"{where}: pnl {item.get('pnl')!r} does not match TRADE_OUTCOME gross_pnl "
        f"{t.get('gross_pnl')!r} (to the cent) — copy gross_pnl from the cited read"
    )


def match_entered(
    items: list[dict[str, Any]], trades: list[dict[str, Any]], snapshot_id: str | None
) -> tuple[list[str], set[int]]:
    """Match each entered item to a distinct closed trade. Returns (errors, matched trade idx)."""
    errors: list[str] = []
    used: set[int] = set()
    for i, item in enumerate(items):
        if not isinstance(item, dict) or item.get("action") != "entered":
            continue
        sym = item.get("symbol")
        same = [j for j, t in enumerate(trades) if t.get("symbol") == sym]
        free = [j for j in same if j not in used]
        where = f"trade_explanations[{i}] ({sym})"
        if not same:
            errors.append(
                f"{where}: {sym} is not a closed trade in TRADE_OUTCOME {snapshot_id!r} — an entered "
                "trade must exist in the session's TRADE_OUTCOME (no fabricated trades)"
            )
            continue
        if not free:
            errors.append(
                f"{where}: more entered explanations for {sym} than its {len(same)} closed trade(s) "
                f"in TRADE_OUTCOME {snapshot_id!r}"
            )
            continue
        matched = _match_one(where, item, trades, free)
        if isinstance(matched, int):
            used.add(matched)
        else:
            errors.append(matched)
    return errors, used


def compute_coverage(
    typed: dict[str, Any],
    cited: list[str],
    entries: dict[str, dict[str, Any]],
    *,
    session_date: str | None,
    environment: str | None,
    strategy_id: str | None,
) -> dict[str, Any]:
    """ExplanationCoverage (as a dict) of ``typed['trade_explanations']``."""
    items = [i for i in typed.get("trade_explanations") or [] if isinstance(i, dict)]
    eid, snap = authoritative_outcome(
        cited, entries, session_date=session_date, environment=environment, strategy_id=strategy_id
    )
    if snap is None:
        return {
            "status": "not_assessed",
            "trade_outcome_snapshot_id": None,
            "trades": 0,
            "explained": 0,
            "missing_symbols": [],
        }
    trades = closed_trades(snap)
    citing = [it for it in items if eid in _ids(it.get("grounded_in"))]
    _, used = match_entered(citing, trades, snap.get("snapshot_id"))
    missing = [str(t.get("symbol")) for j, t in enumerate(trades) if j not in used]
    return {
        "status": "complete" if not missing else "incomplete",
        "trade_outcome_snapshot_id": snap.get("snapshot_id"),
        "trades": len(trades),
        "explained": len(used),
        "missing_symbols": missing,
    }


def _norm_coverage(cov: Any) -> Any:
    if not isinstance(cov, dict):
        return cov
    return {
        "status": cov.get("status"),
        "trade_outcome_snapshot_id": cov.get("trade_outcome_snapshot_id"),
        "trades": int(cov.get("trades") or 0),
        "explained": int(cov.get("explained") or 0),
        "missing_symbols": list(cov.get("missing_symbols") or []),
    }


# ── grounding of the text ────────────────────────────────────────────────────


def _strings(value: Any, out: list[str], depth: int = 0) -> None:
    if depth > 12:
        return
    if isinstance(value, str):
        out.append(value)
    elif isinstance(value, dict):
        for k, v in value.items():
            if isinstance(k, str):
                out.append(k)  # {symbol: tier} maps name the symbol in the key
            _strings(v, out, depth + 1)
    elif isinstance(value, list):
        for v in value:
            _strings(v, out, depth + 1)


def _evidence_tokens(ids: list[str], entries: dict[str, dict[str, Any]]) -> set[str]:
    strings: list[str] = []
    for i in ids:
        e = entries.get(i)
        if e is None:
            continue
        strings.append(str(e.get("source_reference") or ""))
        _strings(e.get("args"), strings)
        _strings(e.get("payload"), strings)
    out: set[str] = set()
    for s in strings:
        out.add(s.strip())
        out.update(_RAW_TOKEN.findall(s))
    return out


def _tier_recorded(value: Any, symbol: str, tier: str, depth: int = 0) -> bool:
    if depth > 12:
        return False
    if isinstance(value, dict):
        if isinstance(value.get(symbol), str) and value[symbol].lower() == tier:
            return True
        strings = [v for v in value.values() if isinstance(v, str)]
        if symbol in strings and any(v.lower() == tier for v in strings):
            return True
        return any(_tier_recorded(v, symbol, tier, depth + 1) for v in value.values())
    if isinstance(value, list):
        return any(_tier_recorded(v, symbol, tier, depth + 1) for v in value)
    return False


TEXT_FIELDS = ("entry_reason", "skip_reason", "explanation")


@dataclass(frozen=True)
class _Check:
    """Everything one record's trade_explanations are checked against."""

    entries: dict[str, dict[str, Any]]
    session_date: str | None
    environment: str | None
    strategy_id: str | None
    args_values: set[Decimal] | None
    eid: str | None  # authoritative TRADE_OUTCOME read among the record's evidence
    snap: dict[str, Any] | None


def _public_record_errors(body: dict[str, Any]) -> list[str]:
    ctx = _as_dict(body.get("context"))
    if ctx.get("environment") == "public" or ctx.get("source_type") == SourceType.PUBLIC_OBSERVATION.value:
        return ["trade_explanations are account data: they cannot be published on a public (PUBLIC_OBSERVATION) record"]
    return []


def _text_errors(where: str, item: dict[str, Any], grounded: list[str], chk: _Check) -> list[str]:
    """The symbol and every id / ticker / number in the free text come from the cited reads."""
    from alt_agi.agent_tier.evidence import _unsupported, text_tokens  # noqa: PLC0415

    errors: list[str] = []
    sym = str(item.get("symbol") or "")
    tokens = _evidence_tokens(grounded, chk.entries)
    lowered = {t.lower() for t in tokens}
    if sym not in tokens:
        errors.append(f"{where}: symbol {sym} does not appear in the evidence it cites {grounded}")
    for field in TEXT_FIELDS:
        text = str(item.get(field) or "")
        unknown = sorted(t for t in text_tokens(text) if t.upper() not in _TEXT_STOP and t.lower() not in lowered)
        if unknown:
            errors.append(
                f"{where}.{field}: names {unknown}, which do not appear in the evidence it "
                "cites — every symbol / id named must come from a cited read"
            )
        errors += _unsupported(f"{where}.{field}", text, grounded, chk.entries, chk.args_values)
    return errors


def _tier_errors(where: str, item: dict[str, Any], grounded: list[str], chk: _Check) -> list[str]:
    tier = item.get("tier")
    sym = str(item.get("symbol") or "")
    if tier and not any(_tier_recorded((chk.entries.get(g) or {}).get("payload"), sym, str(tier)) for g in grounded):
        return [
            f"{where}: tier {tier!r} for {sym} is not recorded in the evidence it cites — cite "
            "the ranking / candidates read that records it, or leave tier empty (not recorded)"
        ]
    return []


def _cited_scope_errors(where: str, grounded: list[str], chk: _Check) -> list[str]:
    errors: list[str] = []
    for g in grounded:
        s = trade_outcome_snapshot(chk.entries.get(g))
        reason = _snapshot_scope_error(s, chk.session_date, chk.environment, chk.strategy_id) if s else None
        if reason:
            errors.append(f"{where}: cited evidence {g} {reason}")
    return errors


def _entered_citation_error(where: str, grounded: list[str], chk: _Check) -> str | None:
    """An entered trade must cite the authoritative TRADE_OUTCOME read (None when it does)."""
    if chk.eid is None:
        return (
            f"{where}: an entered trade must cite the session's TRADE_OUTCOME read "
            "(get_snapshot of the latest TRADE_OUTCOME snapshot for the session date)"
        )
    if chk.eid not in grounded:
        return (
            f"{where}: an entered trade must cite the authoritative (latest) TRADE_OUTCOME "
            f"read {chk.eid} of snapshot {chk.snap.get('snapshot_id') if chk.snap else None!r}"
        )
    return None


def _item_errors(i: int, item: dict[str, Any], chk: _Check) -> tuple[list[str], bool]:
    """(errors, whether the item is an entered trade to match against TRADE_OUTCOME)."""
    where = f"trade_explanations[{i}] ({item.get('symbol')})"
    grounded = _ids(item.get("grounded_in"))
    if not grounded:
        return [], False  # reported by check_intelligence (empty grounded_in)
    errors = _text_errors(where, item, grounded, chk)
    errors += _tier_errors(where, item, grounded, chk)
    errors += _cited_scope_errors(where, grounded, chk)
    if item.get("action") != "entered":
        return errors, False
    citation = _entered_citation_error(where, grounded, chk)
    if citation:
        return [*errors, citation], False
    return errors, True


def _match_errors(items: list[Any], entered: list[int], chk: _Check) -> list[str]:
    if chk.eid is None or not entered:
        return []
    # Match in original order so the error index refers to the item as published.
    padded: list[dict[str, Any]] = [{} for _ in items]
    for i in entered:
        padded[i] = {**items[i], "_index": i}
    snapshot_id = chk.snap.get("snapshot_id") if chk.snap else None
    match_err, _ = match_entered(padded, closed_trades(chk.snap), snapshot_id)
    return match_err


def _coverage_errors(typed: dict[str, Any], cited: list[str], chk: _Check) -> list[str]:
    expected = compute_coverage(
        typed,
        cited,
        chk.entries,
        session_date=chk.session_date,
        environment=chk.environment,
        strategy_id=chk.strategy_id,
    )
    if _norm_coverage(typed.get("explanation_coverage")) == expected:
        return []
    return [
        f"explanation_coverage is computed by alt-agi from the cited TRADE_OUTCOME "
        f"(publish via publish_session_debrief); expected {expected}, got "
        f"{typed.get('explanation_coverage')!r}"
    ]


def explanation_errors(
    body: dict[str, Any],
    entries: dict[str, dict[str, Any]],
    *,
    session_date: str | None,
    environment: str | None,
    strategy_id: str | None,
    args_values: set[Decimal] | None = None,
) -> list[str]:
    """All hard-rule violations of a record's trade_explanations (``entries`` = this run's
    ledger entries, calc closure included)."""
    typed = _as_dict(body.get("typed_output"))
    items = typed.get("trade_explanations") or []
    if not items and typed.get("explanation_coverage") is None:
        return []
    errors = _public_record_errors(body)
    cited: list[Any] = [e.get("evidence_id") for e in body.get("evidence") or [] if isinstance(e, dict)]
    cited = [c for c in cited if isinstance(c, str)]
    eid, snap = authoritative_outcome(
        cited, entries, session_date=session_date, environment=environment, strategy_id=strategy_id
    )
    chk = _Check(entries, session_date, environment, strategy_id, args_values, eid, snap)
    entered: list[int] = []
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        item_errors, is_entered = _item_errors(i, item, chk)
        errors += item_errors
        if is_entered:
            entered.append(i)
    errors += _match_errors(items, entered, chk)
    if not errors:
        errors += _coverage_errors(typed, cited, chk)
    return errors
