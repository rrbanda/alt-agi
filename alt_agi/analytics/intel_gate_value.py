"""Intelligence-gate value check — does the AI gate improve results versus trading without it?

Deterministic, no LLM. Joins each realized ORB trade (TRADE_OUTCOME snapshots) to the
intelligence tier the worker used for that symbol and session, and compares the P&L of
the size *with* the gate against the size *without* it.

Inputs (all read from alt-agi's own store, under the caller's environment isolation):

* ``TRADE_OUTCOME`` snapshots (alt-backend ``orb_eod``) — ``payload.closed_trades[]``:
  symbol, gross_pnl, quantity, avg_entry, stop_price, close_reason. The realized result.
* ``DECISION`` snapshots (alt-backend ``/intelligence-export/decisions``, a row of
  ``orb_decision_attribution`` per accepted entry) — tier (``intelligence_tier`` /
  ``reason_code`` / ``consumption_result``), ``baseline_quantity``, ``shadow_quantity``
  (the worker's ``doubtful_counterfactual_qty``) and ``actual_quantity``. The *recorded*
  counterfactual. Imported best-effort by the post-close import
  (agent_tier/post_close_import.import_decisions).
* Deterministic ``CandidateRanking`` intelligence (alt-agi's own decision record, the one
  the worker gates on) — ``rankings[].tier`` per symbol. Used for the tier only when no
  DECISION record exists for the symbol; a ranked session's symbol that is absent from
  the ranking is ``unranked`` (the worker's rule).

The gate (alt-backend ``orb_entry.compute_entry_size``) only ever changes the size of
``doubtful`` symbols (×0.5, floored); ``approved`` / ``unranked`` are sized identically
with or without it. With ``ALT_AGI_DOUBTFUL_SIZING_ENABLED=false`` (the worker default)
the reduction is *observe-only*: the traded size is the no-gate size and the gated size
is the counterfactual. With it enabled the traded size is the gated size.

Effects are reported as ``gate_effect = pnl_with_gate − pnl_without_gate`` (positive =
the gate helped), whichever arm was actually traded.
"""

from __future__ import annotations

import json
import math
import random
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from typing import Any
from collections.abc import Iterable

TIERS = ("approved", "doubtful", "unranked", "unknown")
GATED_TIERS = frozenset({"approved", "doubtful"})
VERDICTS = ("COLLECTING", "HELPS", "HURTS", "NO_DETECTABLE_EFFECT")
METHOD_VERSION = "intel-gate-value-v1"

DEFINITIONS: dict[str, str] = {
    "trade": "one closed, filled position from a TRADE_OUTCOME snapshot (latest snapshot per "
    "environment and session; a symbol traded twice in a session is summed)",
    "tier": "the intelligence tier of the trade's symbol for that session: from the DECISION "
    "attribution record when stored (tier_source=decision), else from alt-agi's "
    "deterministic CandidateRanking for that session (tier_source=ranking; a symbol "
    "absent from a stored ranking is 'unranked'), else 'unknown'",
    "per_share_pnl": "gross_pnl / quantity of the realized trade",
    "qty_with_gate / qty_without_gate": "approved / unranked: both equal the traded quantity (the "
    "gate never changes their size). doubtful: g = shadow_quantity / baseline_quantity "
    "(recorded; the published 0.5 when floor(baseline × 0.5) == shadow_quantity) or 0.5 (rule_derived, only "
    "with allow_rule_derived); observe-only sizing: "
    "without = traded qty, with = floor(traded qty × g); applied sizing: with = traded qty, "
    "without = floor(traded qty / g)",
    "pnl_with_gate / pnl_without_gate": "per_share_pnl × qty_with_gate / qty_without_gate",
    "gate_effect": "pnl_with_gate − pnl_without_gate (positive = the gate improved P&L)",
    "evaluable trade": "a trade whose tier is known and whose counterfactual quantity is known",
    "gated trade": "an evaluable trade the gate classified (tier approved or doubtful)",
    "session effect": "sum of gate_effect over the session's evaluable trades",
    "complete session": "a session in which every trade is evaluable; only complete sessions (and their "
    "gated trades) count toward the verdict thresholds and the bootstrap",
    "significance": "percentile bootstrap of the mean session effect (resampling sessions with "
    "replacement, seeded PRNG); HELPS when the whole interval is > 0, HURTS when "
    "it is < 0",
}

CAVEATS: list[str] = [
    "The counterfactual assumes identical fills: the other size is assumed to have filled at the "
    "same average entry and exited at the same price (per-share P&L unchanged). Real fills, partial "
    "fills and slippage at a different size are not modelled.",
    "Symbols the gate kept out of the book (a doubtful 50% size below the minimum quantity is "
    "rejected before any attribution is written) have no position and no outcome; they are not "
    "counted. Their outcome is not knowable from stored data.",
    "Only the doubtful-tier size reduction is attributed here. The other alt-agi levers (regime "
    "multipliers, predicted-return scaling, deterministic-model haircut) are measured per lever by "
    "GET /v1/levers from the recorded lever_effects.",
    "A ranking-derived tier (tier_source=ranking) assumes the worker ran with the gate active "
    "and had the ranking at its freeze; that is not guaranteed (a ranking published after the freeze leaves "
    "the worker's decisions unranked although the ranking tiers them). The DECISION record is authoritative.",
    "Gross P&L only — costs are not stored.",
]


# ── configuration ─────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class GateValueConfig:
    min_sessions: int = 20
    min_gated_trades: int = 30
    # The gate only changes doubtful sizes (approved / unranked effects are 0), so a verdict
    # also needs enough doubtful trades and enough sessions where it changed something: a
    # percentile bootstrap over mostly-zero session effects is anti-conservative.
    min_doubtful_trades: int = 30
    min_nonzero_sessions: int = 10
    bootstrap_resamples: int = 5000
    confidence: float = 0.95
    seed: int = 1729
    doubtful_factor: Decimal = Decimal("0.5")
    # Use the published rule (×0.5) for doubtful trades with no recorded shadow quantity.
    allow_rule_derived: bool = False
    # Worker ALT_AGI_DOUBTFUL_SIZING_ENABLED (default False = observe-only). A DECISION
    # record carrying ``doubtful_sizing_applied`` overrides this per decision.
    doubtful_sizing_applied: bool = False


# ── normalisation ─────────────────────────────────────────────────────────────


def _dec(v: Any) -> Decimal | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        d = Decimal(str(v))
    except (InvalidOperation, ValueError):
        return None
    return d if d.is_finite() else None


def _int(v: Any) -> int | None:
    d = _dec(v)
    if d is None or d != d.to_integral_value():
        return None
    return int(d)


def _payload(row: dict[str, Any]) -> dict[str, Any]:
    p = row.get("payload")
    if isinstance(p, str):
        try:
            p = json.loads(p)
        except ValueError:
            return {}
    return p if isinstance(p, dict) else {}


def _session_date(row: dict[str, Any], payload: dict[str, Any]) -> str | None:
    sd = row.get("session_date") or payload.get("session_date")
    return str(sd)[:10] if sd else None


def _latest_per_session(rows: Iterable[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
    """Latest row (recorded_at, then snapshot_id) per (environment, session_date)."""
    best: dict[tuple[str, str], tuple[tuple[str, str], dict[str, Any]]] = {}
    for row in rows:
        payload = _payload(row)
        sd = _session_date(row, payload)
        if not sd:
            continue
        key = (str(row.get("environment") or ""), sd)
        rank = (str(row.get("recorded_at") or ""), str(row.get("snapshot_id") or row.get("intelligence_id") or ""))
        if key not in best or rank > best[key][0]:
            best[key] = (rank, {**row, "payload": payload, "session_date": sd})
    return {k: v for k, (_, v) in best.items()}


@dataclass
class TradeRow:
    environment: str
    session_date: str
    symbol: str
    gross_pnl: Decimal
    quantity: int
    snapshot_id: str


def normalize_trades(snapshots: Iterable[dict[str, Any]]) -> tuple[list[TradeRow], list[str]]:
    """Realized trades from TRADE_OUTCOME snapshots. Returns (trades, skipped-reasons)."""
    out: dict[tuple[str, str, str], TradeRow] = {}
    skipped: list[str] = []
    for (env, sd), snap in sorted(_latest_per_session(snapshots).items()):
        for t in snap["payload"].get("closed_trades") or []:
            if not isinstance(t, dict):
                continue
            sym = str(t.get("symbol") or "").upper()
            pnl, qty = _dec(t.get("gross_pnl")), _int(t.get("quantity"))
            if not sym or pnl is None or qty is None or qty <= 0:
                skipped.append(f"{sd} {sym or '?'}: trade without symbol / gross_pnl / positive quantity")
                continue
            key = (env, sd, sym)
            if key in out:
                out[key].gross_pnl += pnl
                out[key].quantity += qty
            else:
                out[key] = TradeRow(env, sd, sym, pnl, qty, str(snap.get("snapshot_id") or ""))
    return [out[k] for k in sorted(out)], skipped


def _decision_tier(d: dict[str, Any]) -> str | None:
    for v in (d.get("intelligence_tier"), d.get("reason_code")):
        if isinstance(v, str) and v.lower() in ("approved", "doubtful", "unranked"):
            return v.lower()
    cr = d.get("consumption_result")
    if isinstance(cr, str):
        if cr.upper() == "DISABLED":
            return "unranked"
        if cr.upper().startswith("GATE_") and cr[5:].lower() in ("approved", "doubtful", "unranked"):
            return cr[5:].lower()
    return None


def normalize_decisions(snapshots: Iterable[dict[str, Any]]) -> dict[tuple[str, str, str], dict[str, Any]]:
    """(environment, session_date, SYMBOL) → decision dict (last decision for the symbol wins)."""
    out: dict[tuple[str, str, str], dict[str, Any]] = {}
    for (env, sd), snap in sorted(_latest_per_session(snapshots).items()):
        for d in snap["payload"].get("decisions") or []:
            if not isinstance(d, dict) or not d.get("symbol"):
                continue
            rec = {
                "tier": _decision_tier(d),
                "baseline_quantity": _int(d.get("baseline_quantity")),
                "shadow_quantity": _int(d.get("shadow_quantity")),
                "actual_quantity": _int(d.get("actual_quantity")),
                "doubtful_sizing_applied": d.get("doubtful_sizing_applied")
                if isinstance(d.get("doubtful_sizing_applied"), bool)
                else None,
                "snapshot_id": str(snap.get("snapshot_id") or ""),
            }
            _apply_doubtful_lever(rec, d.get("lever_effects"))
            out[(env, sd, str(d["symbol"]).upper())] = rec
    return out


def _apply_doubtful_lever(rec: dict[str, Any], lever_effects: Any) -> None:
    """alt-backend 0079+ records carry per-lever effects; the doubtful_sizing entry is the
    authoritative record of whether the ×0.5 was applied (mode active) and of the size it
    was applied to (qty_before). It supersedes the deprecated shadow_quantity."""
    if not isinstance(lever_effects, list):
        return
    for e in lever_effects:
        if not isinstance(e, dict) or e.get("lever_id") != "doubtful_sizing":
            continue
        before = _int(e.get("qty_before"))
        if e.get("mode") in ("active", "off"):
            rec["doubtful_sizing_applied"] = e.get("mode") == "active"
        if rec["tier"] == "doubtful" and before is not None and before > 0:
            rec["baseline_quantity"] = before
            rec["shadow_quantity"] = math.floor(Fraction(before) * Fraction(1, 2))
        return


def normalize_ranking_tiers(records: Iterable[dict[str, Any]]) -> dict[tuple[str, str], dict[str, str]]:
    """(environment, session_date) → {SYMBOL: tier} from deterministic CandidateRanking records."""
    rows = []
    for r in records:
        typed = r.get("typed_output")
        if isinstance(typed, str):
            try:
                typed = json.loads(typed)
            except ValueError:
                continue
        if not isinstance(typed, dict):
            continue
        rows.append({**r, "payload": typed})
    out: dict[tuple[str, str], dict[str, str]] = {}
    for key, rec in _latest_per_session(rows).items():
        tiers: dict[str, str] = {}
        for e in rec["payload"].get("rankings") or []:
            if isinstance(e, dict) and e.get("symbol") and e.get("tier") in ("approved", "doubtful"):
                tiers[str(e["symbol"]).upper()] = e["tier"]
        out[key] = tiers
    return out


# ── per-trade join ────────────────────────────────────────────────────────────


def _money(x: Decimal | None) -> float | None:
    return None if x is None else float(x.quantize(Decimal("0.01")))


def join_trade(t: TradeRow, decisions: dict, rankings: dict, cfg: GateValueConfig) -> dict[str, Any]:
    dec = decisions.get((t.environment, t.session_date, t.symbol))
    ranking = rankings.get((t.environment, t.session_date))
    if dec is not None and dec["tier"] is not None:
        tier, tier_source = dec["tier"], "decision"
    elif ranking is not None:
        tier, tier_source = ranking.get(t.symbol, "unranked"), "ranking"
    else:
        tier, tier_source = "unknown", "none"

    per_share = t.gross_pnl / Decimal(t.quantity)
    q_with = q_without = None
    applied: bool | None = None
    note = None
    if tier == "unknown":
        cf_source = "missing"
        note = "no DECISION record and no deterministic CandidateRanking for this session"
    elif tier != "doubtful":
        cf_source, q_with, q_without = "not_applicable", t.quantity, t.quantity
    else:
        g: Fraction | None = None
        rule = Fraction(str(cfg.doubtful_factor))
        if dec is not None and dec["shadow_quantity"] is not None and (dec["baseline_quantity"] or 0) > 0:
            shadow, base = dec["shadow_quantity"], dec["baseline_quantity"]
            # shadow = floor(baseline × factor): when the published factor reproduces the recorded
            # shadow exactly, use it (avoids a floor-of-a-floor off-by-one), else the raw ratio.
            g = rule if math.floor(base * rule) == shadow else Fraction(shadow, base)
            cf_source = "recorded"
        elif cfg.allow_rule_derived:
            g, cf_source = rule, "rule_derived"
        else:
            cf_source = "missing"
            note = (
                "doubtful trade without a recorded shadow_quantity/baseline_quantity "
                "(no DECISION record, gate not active, or pre-attribution data)"
            )
        if g is not None:
            applied = cfg.doubtful_sizing_applied
            if dec is not None and dec["doubtful_sizing_applied"] is not None:
                applied = dec["doubtful_sizing_applied"]
            if applied:
                if g > 0:
                    q_with, q_without = t.quantity, math.floor(t.quantity / g)
                else:
                    cf_source, note = "missing", "recorded gate factor is 0 — no-gate size not derivable"
            else:
                q_with, q_without = math.floor(t.quantity * g), t.quantity

    evaluable = q_with is not None and q_without is not None
    pnl_with: Decimal | None = None
    pnl_without: Decimal | None = None
    effect: Decimal | None = None
    if q_with is not None and q_without is not None:
        pnl_with, pnl_without = per_share * q_with, per_share * q_without
        effect = pnl_with - pnl_without
    return {
        "environment": t.environment,
        "session_date": t.session_date,
        "symbol": t.symbol,
        "tier": tier,
        "tier_source": tier_source,
        "quantity": t.quantity,
        "gross_pnl": _money(t.gross_pnl),
        "qty_with_gate": q_with,
        "qty_without_gate": q_without,
        "counterfactual_source": cf_source,
        "traded_arm": (
            None
            if not evaluable
            else "same"
            if cf_source == "not_applicable"
            else "with_gate"
            if applied
            else "without_gate"
        ),
        "pnl_with_gate": _money(pnl_with),
        "pnl_without_gate": _money(pnl_without),
        "gate_effect": _money(effect),
        "evaluable": evaluable,
        "note": note,
        "_pnl": t.gross_pnl,
        "_effect": effect,
        "_with": pnl_with,
        "_without": pnl_without,
    }


# ── statistics ────────────────────────────────────────────────────────────────


def bootstrap_mean_ci(values: list[float], *, resamples: int, confidence: float, seed: int) -> dict[str, Any]:
    """Percentile bootstrap CI of the mean. Deterministic for a given seed and input order."""
    n = len(values)
    out: dict[str, Any] = {
        "method": "percentile bootstrap of the mean session effect",
        "n": n,
        "resamples": resamples,
        "confidence": confidence,
        "seed": seed,
        "mean": None,
        "ci_low": None,
        "ci_high": None,
    }
    if n == 0:
        return out
    out["mean"] = round(sum(values) / n, 4)
    if n < 2 or resamples < 1:
        return out
    rng = random.Random(seed)
    means = sorted(sum(rng.choices(values, k=n)) / n for _ in range(resamples))
    alpha = (1.0 - confidence) / 2.0
    lo_i = min(resamples - 1, max(0, int(alpha * resamples)))
    hi_i = min(resamples - 1, max(0, int((1.0 - alpha) * resamples) - 1))
    out["ci_low"], out["ci_high"] = round(means[lo_i], 4), round(means[hi_i], 4)
    return out


def _tier_stats(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    stats: dict[str, dict[str, Any]] = {}
    for tier in TIERS:
        sel = [r for r in rows if r["tier"] == tier]
        total = sum((r["_pnl"] for r in sel), Decimal("0"))
        wins = sum(1 for r in sel if r["_pnl"] > 0)
        stats[tier] = {
            "n_trades": len(sel),
            "total_pnl": _money(total),
            "mean_pnl": _money(total / len(sel)) if sel else None,
            "wins": wins,
            "win_rate": round(wins / len(sel), 4) if sel else None,
        }
    return stats


def _effect_totals(rows: list[dict[str, Any]]) -> dict[str, Any]:
    ev = [r for r in rows if r["evaluable"]]
    sources: dict[str, int] = {}
    for r in rows:
        if r["tier"] == "doubtful" or r["counterfactual_source"] == "missing":
            sources[r["counterfactual_source"]] = sources.get(r["counterfactual_source"], 0) + 1
    with_ = sum((r["_with"] for r in ev), Decimal("0"))
    without = sum((r["_without"] for r in ev), Decimal("0"))
    return {
        "n_evaluable_trades": len(ev),
        "n_gated_trades": sum(1 for r in ev if r["tier"] in GATED_TIERS),
        "n_size_changed_trades": sum(1 for r in ev if r["qty_with_gate"] != r["qty_without_gate"]),
        "n_not_evaluable_trades": len(rows) - len(ev),
        "total_pnl_with_gate": _money(with_) if ev else None,
        "total_pnl_without_gate": _money(without) if ev else None,
        "total_gate_effect": _money(with_ - without) if ev else None,
        "counterfactual_sources": dict(sorted(sources.items())),
    }


def _session_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for r in rows:
        by.setdefault((r["environment"], r["session_date"]), []).append(r)
    out = []
    for (env, sd), rs in sorted(by.items()):
        ev = [r for r in rs if r["evaluable"]]
        eff = sum((r["_effect"] for r in ev), Decimal("0")) if ev else None
        out.append(
            {
                "environment": env,
                "session_date": sd,
                "n_trades": len(rs),
                "n_evaluable_trades": len(ev),
                "complete": len(ev) == len(rs),
                "n_gated_trades": sum(1 for r in ev if r["tier"] in GATED_TIERS),
                "actual_pnl": _money(sum((r["_pnl"] for r in rs), Decimal("0"))),
                "gate_effect": _money(eff),
                "_effect": eff,
            }
        )
    return out


# ── report ────────────────────────────────────────────────────────────────────


def evaluate(
    trade_snapshots: Iterable[dict[str, Any]],
    decision_snapshots: Iterable[dict[str, Any]],
    ranking_records: Iterable[dict[str, Any]],
    cfg: GateValueConfig | None = None,
    *,
    environment: str | None = "paper",
    strategy_id: str | None = None,
    start: str | None = None,
    end: str | None = None,
) -> dict[str, Any]:
    """Full report (the ``IntelligenceGateValue`` contract) from stored rows. Pure."""
    cfg = cfg or GateValueConfig()

    def _in_window(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for r in rows:
            sd = _session_date(r, _payload(r))
            if sd and (start is None or sd >= start) and (end is None or sd <= end):
                out.append(r)
        return out

    trade_snapshots = _in_window(trade_snapshots)
    decision_snapshots = _in_window(decision_snapshots)
    ranking_records = _in_window(ranking_records)

    trades, skipped = normalize_trades(trade_snapshots)
    decisions = normalize_decisions(decision_snapshots)
    rankings = normalize_ranking_tiers(ranking_records)
    rows = [join_trade(t, decisions, rankings, cfg) for t in trades]

    sessions = _session_rows(rows)
    # Only complete sessions (every trade evaluable) enter the verdict: a session whose
    # doubtful trade has no counterfactual would otherwise look like "no effect".
    eval_sessions = [s for s in sessions if s["complete"]]
    effects = [float(s["_effect"]) for s in eval_sessions]
    totals = _effect_totals(rows)
    boot = bootstrap_mean_ci(effects, resamples=cfg.bootstrap_resamples, confidence=cfg.confidence, seed=cfg.seed)

    n_sessions, n_gated = len(eval_sessions), sum(s["n_gated_trades"] for s in eval_sessions)
    complete_keys = {(s["environment"], s["session_date"]) for s in eval_sessions}
    n_doubtful = sum(
        1
        for r in rows
        if r["evaluable"] and r["tier"] == "doubtful" and (r["environment"], r["session_date"]) in complete_keys
    )
    n_nonzero = sum(1 for e in effects if e != 0)
    if (
        n_sessions < cfg.min_sessions
        or n_gated < cfg.min_gated_trades
        or n_doubtful < cfg.min_doubtful_trades
        or n_nonzero < cfg.min_nonzero_sessions
    ):
        verdict = "COLLECTING"
        reason = (
            f"{n_sessions} evaluable session(s) (need {cfg.min_sessions}), {n_gated} gated "
            f"trade(s) (need {cfg.min_gated_trades}), {n_doubtful} doubtful trade(s) (need "
            f"{cfg.min_doubtful_trades}) and {n_nonzero} session(s) where the gate changed P&L "
            f"(need {cfg.min_nonzero_sessions}) — not enough data to judge the gate"
        )
    elif all(e == 0 for e in effects):
        verdict = "NO_DETECTABLE_EFFECT"
        reason = "the gate never changed a traded size in the window (no evaluable doubtful trades)"
    elif boot["ci_low"] is None:
        verdict = "NO_DETECTABLE_EFFECT"
        reason = "fewer than 2 complete sessions — no confidence interval can be formed"
    elif boot["ci_low"] is not None and boot["ci_low"] > 0:
        verdict = "HELPS"
        reason = (
            f"mean session gate effect {boot['mean']} with {int(cfg.confidence * 100)}% CI "
            f"[{boot['ci_low']}, {boot['ci_high']}] entirely above 0"
        )
    elif boot["ci_high"] is not None and boot["ci_high"] < 0:
        verdict = "HURTS"
        reason = (
            f"mean session gate effect {boot['mean']} with {int(cfg.confidence * 100)}% CI "
            f"[{boot['ci_low']}, {boot['ci_high']}] entirely below 0"
        )
    else:
        verdict = "NO_DETECTABLE_EFFECT"
        reason = (
            f"mean session gate effect {boot['mean']} with {int(cfg.confidence * 100)}% CI "
            f"[{boot['ci_low']}, {boot['ci_high']}] includes 0"
        )

    by_env: dict[str, Any] = {}
    for env in sorted({r["environment"] for r in rows}):
        sel = [r for r in rows if r["environment"] == env]
        by_env[env] = {
            "per_tier": _tier_stats(sel),
            "gate_effect": _effect_totals(sel),
            "n_sessions": len({r["session_date"] for r in sel}),
        }

    n_dec_trades = sum(1 for r in rows if r["tier_source"] == "decision")
    n_rank_trades = sum(1 for r in rows if r["tier_source"] == "ranking")
    trade_keys = {(r["environment"], r["session_date"], r["symbol"]) for r in rows}
    missing: list[str] = []
    if not decisions:
        missing.append(
            "No DECISION (decision-attribution) snapshots are stored for the window: the "
            "recorded counterfactual (shadow_quantity = the worker's doubtful_counterfactual_qty) "
            "and baseline_quantity are unavailable. The post-close import fetches them best-effort "
            "from alt-backend /intelligence-export/decisions (altagi_backend_decision_imports)."
        )
    if totals["counterfactual_sources"].get("missing"):
        missing.append(
            f"{totals['counterfactual_sources']['missing']} trade(s) have no knowable "
            "counterfactual size (see trades[].note) and are excluded from the gate effect."
        )
    missing.append(
        "Gate-rejected symbols (doubtful size below the minimum quantity) are not recorded "
        "anywhere alt-agi can read, so the number of trades the gate prevented is unknown."
    )
    missing.append(
        "The other alt-agi levers (regime, predicted-return, model haircut) are not part of "
        "this check — see GET /v1/levers."
    )
    caveats = list(CAVEATS)
    if totals["counterfactual_sources"].get("rule_derived"):
        caveats.append(
            "Some doubtful counterfactuals are rule_derived: the published ×0.5 rule applied to the traded "
            f"quantity, assuming {'applied' if cfg.doubtful_sizing_applied else 'observe-only'} doubtful sizing "
            "(ALT_AGI_DOUBTFUL_SIZING_ENABLED="
            f"{'true' if cfg.doubtful_sizing_applied else 'false'}) — not a recorded value."
        )

    session_dates = sorted({r["session_date"] for r in rows})
    return {
        "method_version": METHOD_VERSION,
        "environment": environment,
        "strategy_id": strategy_id,
        "window": {
            "start": start,
            "end": end,
            "first_session": session_dates[0] if session_dates else None,
            "last_session": session_dates[-1] if session_dates else None,
        },
        "config": {
            "min_sessions": cfg.min_sessions,
            "min_gated_trades": cfg.min_gated_trades,
            "min_doubtful_trades": cfg.min_doubtful_trades,
            "min_nonzero_sessions": cfg.min_nonzero_sessions,
            "bootstrap_resamples": cfg.bootstrap_resamples,
            "confidence": cfg.confidence,
            "seed": cfg.seed,
            "doubtful_factor": float(cfg.doubtful_factor),
            "allow_rule_derived": cfg.allow_rule_derived,
            "doubtful_sizing_applied": cfg.doubtful_sizing_applied,
        },
        "verdict": {
            "verdict": verdict,
            "reason": reason,
            "evaluable_sessions": n_sessions,
            "gated_trades": n_gated,
            "doubtful_trades": n_doubtful,
            "nonzero_sessions": n_nonzero,
            "sessions_helped": sum(1 for e in effects if e > 0),
            "sessions_hurt": sum(1 for e in effects if e < 0),
            "sessions_neutral": sum(1 for e in effects if e == 0),
            "significance": boot,
        },
        "per_tier": _tier_stats(rows),
        "gate_effect": totals,
        "by_environment": by_env,
        "sessions": [{k: v for k, v in s.items() if not k.startswith("_")} for s in sessions],
        "trades": [{k: v for k, v in r.items() if not k.startswith("_")} for r in rows],
        "data_availability": {
            "trade_outcome_sessions": len({k for k in _latest_per_session(trade_snapshots)}),
            "decision_sessions": len({k for k in _latest_per_session(decision_snapshots)}),
            "ranking_sessions": len(rankings),
            "trades_total": len(rows),
            "trades_tier_from_decision": n_dec_trades,
            "trades_tier_from_ranking": n_rank_trades,
            "trades_tier_unknown": sum(1 for r in rows if r["tier_source"] == "none"),
            "decisions_without_outcome": sum(1 for k in decisions if k not in trade_keys),
            "gate_rejections_counted": 0,
            "skipped_trade_rows": skipped,
        },
        "missing": missing,
        "definitions": dict(DEFINITIONS),
        "caveats": caveats,
    }


# ── storage loader ────────────────────────────────────────────────────────────


@dataclass
class GateInputs:
    trade_snapshots: list[dict[str, Any]] = field(default_factory=list)
    decision_snapshots: list[dict[str, Any]] = field(default_factory=list)
    ranking_records: list[dict[str, Any]] = field(default_factory=list)


async def load_inputs(
    db, *, environment: str | None, strategy_id: str | None, start: str | None = None, end: str | None = None
) -> GateInputs:
    """Read the three inputs under ``isolation_clause(environment)`` (fail closed: no
    environment → PUBLIC_OBSERVATION only, which carries no account-scoped trades)."""
    from alt_agi.api.provenance import trusted_evidence_sql  # noqa: PLC0415
    from alt_agi.storage.duckdb_repositories import isolation_clause  # noqa: PLC0415

    iso_sql, iso_params = isolation_clause(environment, True)
    # defense in depth: account-sourced rows from trusted producers only (a PUBLIC_OBSERVATION
    # or untrusted-producer TRADE_OUTCOME / DECISION must never move a verdict)
    trusted = {st: trusted_evidence_sql(st) for st in ("TRADE_OUTCOME", "DECISION")}

    def _window(col: str) -> tuple[str, list[Any]]:
        sql, params = "", []
        if strategy_id:
            sql += " AND strategy_id=?"
            params.append(strategy_id)
        if start:
            sql += f" AND {col} >= ?"
            params.append(start)
        if end:
            sql += f" AND {col} <= ?"
            params.append(end)
        return sql, params

    def _do() -> GateInputs:
        conn = db._db
        w_sql, w_params = _window("COALESCE(session_date, json_extract_string(payload, '$.session_date'))")
        r_sql, r_params = _window("session_date")
        snaps: dict[str, list[dict[str, Any]]] = {"TRADE_OUTCOME": [], "DECISION": []}
        for stype in snaps:
            rows = conn.execute(
                f"""SELECT snapshot_id, environment, source_type, session_date, recorded_at, payload
                    FROM snapshots WHERE snapshot_type=? AND {iso_sql}{trusted[stype][0]}{w_sql}
                    ORDER BY recorded_at, snapshot_id""",
                [stype, *iso_params, *trusted[stype][1], *w_params],
            ).fetchall()
            snaps[stype] = [
                {
                    "snapshot_id": r[0],
                    "environment": r[1],
                    "source_type": r[2],
                    "session_date": r[3],
                    "recorded_at": str(r[4]),
                    "payload": r[5],
                }
                for r in rows
            ]
        rows = conn.execute(
            f"""SELECT intelligence_id, environment, source_type, session_date, recorded_at, typed_output
                FROM intelligence
                WHERE typed_output_type='CandidateRanking' AND model_id='deterministic'
                  AND status='COMPLETE' AND {iso_sql}{r_sql}
                ORDER BY recorded_at, intelligence_id""",
            [*iso_params, *r_params],
        ).fetchall()
        ranks = [
            {
                "intelligence_id": r[0],
                "environment": r[1],
                "source_type": r[2],
                "session_date": r[3],
                "recorded_at": str(r[4]),
                "typed_output": r[5],
            }
            for r in rows
        ]
        return GateInputs(snaps["TRADE_OUTCOME"], snaps["DECISION"], ranks)

    return await db.run_async(_do)


async def intelligence_gate_value(
    db,
    *,
    environment: str | None = "paper",
    strategy_id: str | None = "ALT-ORB-01",
    start: str | None = None,
    end: str | None = None,
    cfg: GateValueConfig | None = None,
) -> dict[str, Any]:
    inputs = await load_inputs(db, environment=environment, strategy_id=strategy_id, start=start, end=end)
    return evaluate(
        inputs.trade_snapshots,
        inputs.decision_snapshots,
        inputs.ranking_records,
        cfg,
        environment=environment,
        strategy_id=strategy_id,
        start=start,
        end=end,
    )
