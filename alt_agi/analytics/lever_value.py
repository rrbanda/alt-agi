"""AI lever registry and per-lever value check — ``GET /v1/levers``.

Deterministic, no LLM. Every way alt-agi influences an ALT-ORB-01 entry is a named
*lever*. The worker (alt-backend ``orb_entry.compute_entry_size``) records, for each
accepted entry, what every lever did to the size, in application order
(``orb_decision_attribution.lever_effects``, exported in DECISION snapshots as
``payload.decisions[].lever_effects``)::

    {"lever_id": "regime_sizing", "source": "alt-agi", "mode": "active", "applied": true,
     "qty_before": 50, "qty_after": 37, "factor": "0.75", "detail": "..."}

This module joins those records to the realized trades (TRADE_OUTCOME snapshots) and,
per lever, measures

    lever_effect = per_share_pnl × (qty_after − qty_before) × traded_qty / final_qty

i.e. the P&L with the lever minus the P&L without that one lever step, holding the other
levers fixed (positive = the lever helped). Levers are reduce-only, so a lever that cut
the size of a loser helped and one that cut a winner cost money.

The verdict per lever uses the same rules as the intelligence-gate value check
(analytics/intel_gate_value): complete sessions only, a seeded percentile bootstrap of
the mean session effect, COLLECTING until enough sessions and applied trades exist.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from collections.abc import Iterable

from alt_agi.analytics.intel_gate_value import (
    GateInputs,
    _int,
    _latest_per_session,
    _money,
    _payload,
    _session_date,
    bootstrap_mean_ci,
    load_inputs,
    normalize_trades,
)

METHOD_VERSION = "lever-value-v1"

# The published lever catalog. Must match alt-backend app/orb_entry.py / orb_utilities.py.
# kind: how the lever acts on an entry — "size" (reduce-only size change) or "skip"
# (the symbol is not traded). bound: the hard limit the worker enforces.
LEVER_CATALOG: tuple[dict[str, Any], ...] = (
    {
        "lever_id": "doubtful_sizing",
        "source": "alt-agi",
        "kind": "size",
        "order": 1,
        "bound": "×0.5 for a symbol alt-agi tiers 'doubtful'; never increases size",
        "description": "Halves the size of entries alt-agi's CandidateRanking marks doubtful.",
    },
    {
        "lever_id": "market_regime_rule",
        "source": "rule",
        "kind": "size",
        "order": 2,
        "bound": "×0.5 floor; SPY below SMA200 or VIX stress",
        "description": "The strategy's own regime haircut (not alt-agi). Reported as the baseline "
        "the alt-agi regime lever is measured beyond.",
    },
    {
        "lever_id": "regime_sizing",
        "source": "alt-agi",
        "kind": "size",
        "order": 3,
        "bound": "only the cut beyond the rule; combined with min(), floored at ×0.5",
        "description": "alt-agi market-regime direction / tail-risk multipliers, credited only "
        "where they cut deeper than the strategy's own regime rule.",
    },
    {
        "lever_id": "predicted_return_scaling",
        "source": "alt-agi",
        "kind": "size",
        "order": 4,
        "bound": "approved tier only; scale = predicted_return/1.5 clamped to [0.8, 1.0]",
        "description": "Trims approved entries whose predicted return is weak.",
    },
    {
        "lever_id": "model_haircut",
        "source": "alt-agi",
        "kind": "size",
        "order": 5,
        "bound": "×0.85 when the ranking came from the deterministic fallback model and the book is ≥60% deployed",
        "description": "Lower conviction when only the deterministic fallback ranking is available.",
    },
    {
        "lever_id": "risk_budget_cap",
        "source": "rule",
        "kind": "size",
        "order": 6,
        "bound": "never above the risk-budget allocation",
        "description": "Final sizing invariant (not alt-agi).",
    },
    {
        "lever_id": "eligibility_exclusion",
        "source": "alt-agi",
        "kind": "skip",
        "order": 0,
        "bound": "skip-only; recorded as orb_signals.decision ELIGIBILITY_EXCLUDED:<reasons>",
        "description": "Removes symbols alt-agi marks ineligible before the candidate freeze. "
        "Excluded symbols are never traded, so their outcome is not knowable from stored "
        "data and no P&L effect is computed.",
    },
    {
        "lever_id": "catalyst_veto",
        "source": "alt-agi",
        "kind": "skip",
        "order": 7,
        "bound": "skip-only; SEC filings since the previous close (offering, PIPE, delisting, "
        "non-reliance, bankruptcy, late filing); recorded as CATALYST_VETO:<reasons>",
        "description": "Vetoes a remaining candidate intraday when a negative SEC filing lands "
        "(GET /v1/market-data/catalyst-vetoes). Vetoed symbols are never traded, so no "
        "P&L effect is computed.",
    },
)
CATALOG_BY_ID = {lv["lever_id"]: lv for lv in LEVER_CATALOG}

DEFINITIONS: dict[str, str] = {
    "lever_effect": "per_share_pnl × (qty_after − qty_before) × traded_qty / final_qty for one trade: the "
    "P&L with the lever minus without that one lever step, other levers held fixed "
    "(positive = the lever helped)",
    "final_qty": "qty_after of the last recorded lever (the submitted size); traded_qty may be smaller "
    "on a partial fill, so the step is scaled by traded_qty / final_qty",
    "applied trade": "a trade on which the lever was active and changed the size (applied=true)",
    "evaluable trade": "a trade whose DECISION record carries lever_effects",
    "complete session": "a session in which every trade is evaluable and the lever was active at least "
    "once; only complete sessions count toward the verdict",
    "observed_mode": "the lever's mode on the most recent decision that recorded it (active | off); "
    "never_seen when no decision has recorded it",
}

CAVEATS: list[str] = [
    "Identical-fill assumption: the other size is assumed to have filled and exited at the same prices.",
    "Entries a lever pushed below the minimum quantity never trade: they are counted (n_blocked_entries, "
    "from SIGNALS refusals with lever_effects) but have no outcome, so they are not in lever_effect.",
    "Lever steps are measured one at a time in the worker's fixed order; interactions between levers "
    "are attributed to whichever lever applied the cut.",
    "Gross P&L only — costs are not stored.",
]


@dataclass(frozen=True)
class LeverValueConfig:
    min_sessions: int = 20
    min_applied_trades: int = 10
    # sessions where the lever changed P&L (a bootstrap over mostly-zero sessions is
    # anti-conservative)
    min_nonzero_sessions: int = 10
    bootstrap_resamples: int = 5000
    confidence: float = 0.95
    seed: int = 1729


def parse_lever_effects(raw: Any) -> list[dict[str, Any]] | None:
    """Normalised lever_effects list, or None when the record carries none (pre-0079)."""
    if not isinstance(raw, list) or not raw:
        return None
    out = []
    for e in raw:
        if not isinstance(e, dict) or not e.get("lever_id"):
            continue
        before, after = _int(e.get("qty_before")), _int(e.get("qty_after"))
        if before is None or after is None:
            continue
        out.append(
            {
                "lever_id": str(e["lever_id"]),
                "source": str(e.get("source") or ""),
                "mode": str(e.get("mode") or ""),
                "applied": e.get("applied") is True,
                "qty_before": before,
                "qty_after": after,
                "factor": e.get("factor"),
                "detail": e.get("detail"),
            }
        )
    return out or None


def _decisions_with_levers(snapshots: Iterable[dict[str, Any]]) -> dict[tuple[str, str, str], dict[str, Any]]:
    out: dict[tuple[str, str, str], dict[str, Any]] = {}
    for (env, sd), snap in sorted(_latest_per_session(snapshots).items()):
        for d in snap["payload"].get("decisions") or []:
            if not isinstance(d, dict) or not d.get("symbol"):
                continue
            out[(env, sd, str(d["symbol"]).upper())] = {
                "lever_effects": parse_lever_effects(d.get("lever_effects")),
                "recorded_at": str(snap.get("recorded_at") or ""),
            }
    return out


def _verdict(effects: list[float], n_applied: int, cfg: LeverValueConfig) -> dict[str, Any]:
    boot = bootstrap_mean_ci(effects, resamples=cfg.bootstrap_resamples, confidence=cfg.confidence, seed=cfg.seed)
    n = len(effects)
    pct = int(cfg.confidence * 100)
    n_nonzero = sum(1 for e in effects if e != 0)
    if n < cfg.min_sessions or n_applied < cfg.min_applied_trades or n_nonzero < cfg.min_nonzero_sessions:
        v, why = (
            "COLLECTING",
            (
                f"{n} evaluable session(s) (need {cfg.min_sessions}), {n_applied} applied "
                f"trade(s) (need {cfg.min_applied_trades}) and {n_nonzero} session(s) where "
                f"the lever changed P&L (need {cfg.min_nonzero_sessions})"
            ),
        )
    elif all(e == 0 for e in effects):
        v, why = "NO_DETECTABLE_EFFECT", "the lever never changed a traded size in the window"
    elif boot["ci_low"] is None:
        v, why = "NO_DETECTABLE_EFFECT", "fewer than 2 complete sessions — no confidence interval"
    elif boot["ci_low"] > 0:
        v, why = "HELPS", f"mean session effect {boot['mean']}, {pct}% CI [{boot['ci_low']}, {boot['ci_high']}] > 0"
    elif boot["ci_high"] < 0:
        v, why = "HURTS", f"mean session effect {boot['mean']}, {pct}% CI [{boot['ci_low']}, {boot['ci_high']}] < 0"
    else:
        v, why = (
            "NO_DETECTABLE_EFFECT",
            f"mean session effect {boot['mean']}, {pct}% CI [{boot['ci_low']}, {boot['ci_high']}] includes 0",
        )
    return {
        "verdict": v,
        "reason": why,
        "evaluable_sessions": n,
        "applied_trades": n_applied,
        "sessions_helped": sum(1 for e in effects if e > 0),
        "sessions_hurt": sum(1 for e in effects if e < 0),
        "significance": boot,
    }


SKIP_DECISION_PREFIX = {"CATALYST_VETO": "catalyst_veto", "ELIGIBILITY_EXCLUDED": "eligibility_exclusion"}


def signal_counts(signal_snapshots: Iterable[dict[str, Any]]) -> tuple[dict[str, int], dict[str, int], int]:
    """From SIGNALS snapshots (latest per session): entries each lever blocked outright
    (a BELOW_MIN_QUANTITY_* refusal whose lever_effects end at that lever's applied step),
    signals each skip lever vetoed, and the number of sessions with signals."""
    blocked: dict[str, int] = {}
    skipped: dict[str, int] = {}
    latest = _latest_per_session(signal_snapshots)
    for snap in latest.values():
        for sig in snap["payload"].get("signals") or []:
            if not isinstance(sig, dict):
                continue
            decision = str(sig.get("decision") or "")
            for prefix, lid in SKIP_DECISION_PREFIX.items():
                if decision.startswith(prefix):
                    skipped[lid] = skipped.get(lid, 0) + 1
            if decision.startswith("BELOW_MIN_QUANTITY"):
                effects = parse_lever_effects(sig.get("lever_effects")) or []
                applied = [e for e in effects if e["applied"]]
                if applied:
                    lid = applied[-1]["lever_id"]
                    blocked[lid] = blocked.get(lid, 0) + 1
    return blocked, skipped, len(latest)


def skip_replay_effects(replay_snapshots: Iterable[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """{lever_id: {"sessions": {date: effect}, "n": filled replays, "total": Decimal}} from
    SKIP_REPLAY snapshots (latest per session). effect = −simulated gross P&L of the vetoed
    breakout (skipping a simulated loser helped)."""
    out: dict[str, dict[str, Any]] = {}
    for (_env, sd), snap in sorted(_latest_per_session(replay_snapshots).items()):
        for it in snap["payload"].get("items") or []:
            if not isinstance(it, dict) or it.get("lever_id") not in SKIP_DECISION_PREFIX.values():
                continue
            if not it.get("sim_filled"):
                continue
            pnl = _dec_or_none(it.get("sim_pnl_gross"))
            if pnl is None:
                continue
            lv = out.setdefault(str(it["lever_id"]), {"sessions": {}, "n": 0, "total": Decimal("0")})
            lv["sessions"][sd] = lv["sessions"].get(sd, Decimal("0")) - pnl
            lv["n"] += 1
            lv["total"] -= pnl
    return out


def _dec_or_none(v: Any) -> Decimal | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        d = Decimal(str(v))
    except Exception:  # noqa: BLE001
        return None
    return d if d.is_finite() else None


def evaluate(
    trade_snapshots: Iterable[dict[str, Any]],
    decision_snapshots: Iterable[dict[str, Any]],
    cfg: LeverValueConfig | None = None,
    *,
    environment: str | None = "paper",
    strategy_id: str | None = None,
    start: str | None = None,
    end: str | None = None,
    lever_id: str | None = None,
    signal_snapshots: Iterable[dict[str, Any]] = (),
    replay_snapshots: Iterable[dict[str, Any]] = (),
) -> dict[str, Any]:
    """The ``LeverRegistry`` report from stored rows. Pure."""
    cfg = cfg or LeverValueConfig()

    def _in_window(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for r in rows:
            sd = _session_date(r, _payload(r))
            if sd and (start is None or sd >= start) and (end is None or sd <= end):
                out.append(r)
        return out

    trade_snapshots = _in_window(trade_snapshots)
    decision_snapshots = _in_window(decision_snapshots)
    blocked, vetoed, signal_sessions = signal_counts(_in_window(signal_snapshots))
    replays = skip_replay_effects(_in_window(replay_snapshots))
    trades, skipped = normalize_trades(trade_snapshots)
    decisions = _decisions_with_levers(decision_snapshots)

    # Observed mode per lever: latest decision (session, then symbol order) that recorded it.
    observed: dict[str, dict[str, Any]] = {}
    for (env, sd, sym), dec in sorted(decisions.items(), key=lambda kv: (kv[0][1], kv[1]["recorded_at"], kv[0])):
        for e in dec["lever_effects"] or []:
            observed[e["lever_id"]] = {"mode": e["mode"], "session_date": sd}

    # Per-trade lever rows.
    trade_rows: list[dict[str, Any]] = []
    per_lever_trades: dict[str, list[dict[str, Any]]] = {}
    session_trades: dict[tuple[str, str], list[bool]] = {}
    for t in trades:
        trade_dec = decisions.get((t.environment, t.session_date, t.symbol))
        effects = trade_dec["lever_effects"] if trade_dec else None
        session_trades.setdefault((t.environment, t.session_date), []).append(effects is not None)
        if effects is None:
            continue
        final_qty = effects[-1]["qty_after"]
        per_share = t.gross_pnl / Decimal(t.quantity)
        scale = Decimal(t.quantity) / Decimal(final_qty) if final_qty > 0 else Decimal("1")
        for e in effects:
            delta = e["qty_after"] - e["qty_before"]
            eff = per_share * Decimal(delta) * scale if e["applied"] else Decimal("0")
            row = {
                "environment": t.environment,
                "session_date": t.session_date,
                "symbol": t.symbol,
                "lever_id": e["lever_id"],
                "mode": e["mode"],
                "applied": e["applied"],
                "qty_before": e["qty_before"],
                "qty_after": e["qty_after"],
                "factor": e["factor"],
                "traded_quantity": t.quantity,
                "gross_pnl": _money(t.gross_pnl),
                "lever_effect": _money(eff),
                "_effect": eff,
            }
            per_lever_trades.setdefault(e["lever_id"], []).append(row)
            trade_rows.append(row)

    complete = {k for k, flags in session_trades.items() if flags and all(flags)}

    levers_out: list[dict[str, Any]] = []
    known_ids = [lv["lever_id"] for lv in LEVER_CATALOG]
    extra_ids = sorted(set(per_lever_trades) - set(known_ids))
    for lid in known_ids + extra_ids:
        cat = CATALOG_BY_ID.get(
            lid,
            {
                "lever_id": lid,
                "source": "unknown",
                "kind": "size",
                "order": 99,
                "bound": "not in alt-agi's catalog",
                "description": "",
            },
        )
        rows = per_lever_trades.get(lid, [])
        by_session: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for r in rows:
            by_session.setdefault((r["environment"], r["session_date"]), []).append(r)
        sess_effects = [
            float(sum((r["_effect"] for r in rs), Decimal("0")))
            for k, rs in sorted(by_session.items())
            if k in complete and any(r["mode"] == "active" for r in rs)
        ]
        applied = [r for r in rows if r["applied"]]
        n_applied_complete = sum(1 for r in applied if (r["environment"], r["session_date"]) in complete)
        total = sum((r["_effect"] for r in rows), Decimal("0"))
        measurable = cat["kind"] == "size"
        rep = replays.get(lid) if cat["kind"] == "skip" else None
        obs = observed.get(lid)
        levers_out.append(
            {
                **{k: cat[k] for k in ("lever_id", "source", "kind", "order", "bound", "description")},
                "observed_mode": obs["mode"] if obs else "never_seen",
                "last_seen_session": obs["session_date"] if obs else None,
                "n_trades": len(rows),
                "n_applied_trades": len(applied),
                "shares_removed": sum(r["qty_before"] - r["qty_after"] for r in applied),
                "n_blocked_entries": blocked.get(lid, 0),
                "n_skipped_signals": vetoed.get(lid, 0),
                "total_effect": (_money(total) if rows else None) if rep is None else _money(rep["total"]),
                "value_source": "replay" if rep is not None else ("realized" if measurable else "none"),
                "value": (
                    _verdict(sess_effects, n_applied_complete, cfg)
                    if measurable
                    else _verdict([float(e) for _, e in sorted(rep["sessions"].items())], rep["n"], cfg)
                    if rep is not None
                    else {
                        "verdict": "NOT_MEASURABLE",
                        "reason": "skip lever — no counterfactual replays of its vetoed breakouts yet "
                        "(alt-backend drift monitor posts them nightly)",
                        "evaluable_sessions": 0,
                        "applied_trades": 0,
                        "sessions_helped": 0,
                        "sessions_hurt": 0,
                        "significance": None,
                    }
                ),
            }
        )
    if lever_id is not None:
        levers_out = [lv for lv in levers_out if lv["lever_id"] == lever_id]

    missing: list[str] = []
    if not any(d["lever_effects"] for d in decisions.values()):
        missing.append(
            "No DECISION record in the window carries lever_effects (alt-backend migration 0079+ "
            "exports them; the post-close import stores them best-effort)."
        )
    n_no_levers = sum(1 for flags in session_trades.values() for f in flags if not f)
    if n_no_levers:
        missing.append(
            f"{n_no_levers} trade(s) have no lever_effects record; their sessions are excluded from the verdicts."
        )
    sessions = sorted({sd for (_, sd) in session_trades})
    return {
        "method_version": METHOD_VERSION,
        "environment": environment,
        "strategy_id": strategy_id,
        "window": {
            "start": start,
            "end": end,
            "first_session": sessions[0] if sessions else None,
            "last_session": sessions[-1] if sessions else None,
        },
        "config": {
            "min_sessions": cfg.min_sessions,
            "min_applied_trades": cfg.min_applied_trades,
            "min_nonzero_sessions": cfg.min_nonzero_sessions,
            "bootstrap_resamples": cfg.bootstrap_resamples,
            "confidence": cfg.confidence,
            "seed": cfg.seed,
        },
        "levers": levers_out,
        "trades": [
            {k: v for k, v in r.items() if not k.startswith("_")}
            for r in trade_rows
            if lever_id is None or r["lever_id"] == lever_id
        ],
        "data_availability": {
            "signal_sessions": signal_sessions,
            "trades_total": len(trades),
            "trades_with_lever_effects": sum(1 for flags in session_trades.values() for f in flags if f),
            "complete_sessions": len(complete),
            "sessions": len(session_trades),
            "skipped_trade_rows": skipped,
        },
        "missing": missing,
        "definitions": dict(DEFINITIONS),
        "caveats": list(CAVEATS),
    }


async def lever_registry(
    db,
    *,
    environment: str | None = "paper",
    strategy_id: str | None = "ALT-ORB-01",
    start: str | None = None,
    end: str | None = None,
    lever_id: str | None = None,
    cfg: LeverValueConfig | None = None,
) -> dict[str, Any]:
    inputs: GateInputs = await load_inputs(db, environment=environment, strategy_id=strategy_id, start=start, end=end)
    signals = await load_signal_snapshots(db, environment=environment, strategy_id=strategy_id, start=start, end=end)
    replays = await load_signal_snapshots(
        db, environment=environment, strategy_id=strategy_id, start=start, end=end, snapshot_type="SKIP_REPLAY"
    )
    return evaluate(
        inputs.trade_snapshots,
        inputs.decision_snapshots,
        cfg,
        environment=environment,
        strategy_id=strategy_id,
        start=start,
        end=end,
        lever_id=lever_id,
        signal_snapshots=signals,
        replay_snapshots=replays,
    )


async def load_signal_snapshots(
    db,
    *,
    environment: str | None,
    strategy_id: str | None,
    start: str | None = None,
    end: str | None = None,
    snapshot_type: str = "SIGNALS",
) -> list[dict[str, Any]]:
    """SIGNALS (or SKIP_REPLAY) snapshots under the caller's environment isolation (fail
    closed). SKIP_REPLAY rows are research (SHADOW_SIMULATION) and are read only for an
    explicit account environment, scoped to it."""
    from alt_agi.api.provenance import trusted_evidence_sql  # noqa: PLC0415
    from alt_agi.storage.duckdb_repositories import isolation_clause  # noqa: PLC0415

    research = snapshot_type == "SKIP_REPLAY"
    if research and environment not in ("paper", "live"):
        return []
    iso_sql, iso_params = isolation_clause(environment, not research)
    col = "COALESCE(session_date, json_extract_string(payload, '$.session_date'))"
    # replays: only the drift monitor's SHADOW_SIMULATION rows (never fixtures)
    # SIGNALS: account-sourced rows from trusted producers; SKIP_REPLAY: the runner's
    # SHADOW_SIMULATION rows only (never fixtures / PUBLIC_OBSERVATION / other principals)
    sql, params = trusted_evidence_sql(snapshot_type)
    if strategy_id:
        sql, params = sql + " AND strategy_id=?", [*params, strategy_id]
    if start:
        sql, params = sql + f" AND {col} >= ?", [*params, start]
    if end:
        sql, params = sql + f" AND {col} <= ?", [*params, end]

    def _do() -> list[dict[str, Any]]:
        rows = db._db.execute(
            f"""SELECT snapshot_id, environment, source_type, session_date, recorded_at, payload
                FROM snapshots WHERE snapshot_type=? AND {iso_sql}{sql}
                ORDER BY recorded_at, snapshot_id""",
            [snapshot_type, *iso_params, *params],
        ).fetchall()
        return [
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

    return await db.run_async(_do)


__all__ = ["LEVER_CATALOG", "LeverValueConfig", "evaluate", "lever_registry", "parse_lever_effects"]
