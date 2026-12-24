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
  (services/post_close_import.import_decisions).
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
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from typing import Any

from alt_agi.analytics.baseline import against_random, complete_session_rows, cost_caveat
from alt_agi.analytics.value_common import (
    net_per_share,
    TradeRow,
    _int,
    _latest_per_session,
    _money,
    bootstrap_mean_ci,
    in_window,
    normalize_trades,
)

TIERS = ("approved", "doubtful", "unranked", "unknown")
GATED_TIERS = frozenset({"approved", "doubtful"})
VERDICTS = ("COLLECTING", "HELPS", "HURTS", "NO_DETECTABLE_EFFECT")
METHOD_VERSION = "intel-gate-value-v2"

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
    # spec 0021: effects net of costs (bps of the entry price, per side); HELPS / HURTS must beat the same size
    # changes applied to random trades
    cost_bps_per_side: float = 15.0
    baseline_resamples: int = 2000
    alpha: float = 0.05


# ── normalisation ─────────────────────────────────────────────────────────────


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


def _tier_for(t: TradeRow, dec: dict[str, Any] | None, ranking: dict[str, str] | None) -> tuple[str, str]:
    """(tier, tier_source): the DECISION record wins, then the session's ranking."""
    if dec is not None and dec["tier"] is not None:
        return dec["tier"], "decision"
    if ranking is not None:
        return ranking.get(t.symbol, "unranked"), "ranking"
    return "unknown", "none"


@dataclass
class _Counterfactual:
    source: str
    q_with: int | None = None
    q_without: int | None = None
    applied: bool | None = None
    note: str | None = None


def _doubtful_factor(dec: dict[str, Any] | None, cfg: GateValueConfig) -> tuple[Fraction | None, str, str | None]:
    """(gate factor g, counterfactual source, note) for a doubtful trade."""
    rule = Fraction(str(cfg.doubtful_factor))
    if dec is not None and dec["shadow_quantity"] is not None and (dec["baseline_quantity"] or 0) > 0:
        shadow, base = dec["shadow_quantity"], dec["baseline_quantity"]
        # shadow = floor(baseline × factor): when the published factor reproduces the recorded
        # shadow exactly, use it (avoids a floor-of-a-floor off-by-one), else the raw ratio.
        return (rule if math.floor(base * rule) == shadow else Fraction(shadow, base)), "recorded", None
    if cfg.allow_rule_derived:
        return rule, "rule_derived", None
    return (
        None,
        "missing",
        (
            "doubtful trade without a recorded shadow_quantity/baseline_quantity "
            "(no DECISION record, gate not active, or pre-attribution data)"
        ),
    )


def _doubtful_counterfactual(t: TradeRow, dec: dict[str, Any] | None, cfg: GateValueConfig) -> _Counterfactual:
    g, source, note = _doubtful_factor(dec, cfg)
    cf = _Counterfactual(source, note=note)
    if g is None:
        return cf
    cf.applied = cfg.doubtful_sizing_applied
    if dec is not None and dec["doubtful_sizing_applied"] is not None:
        cf.applied = dec["doubtful_sizing_applied"]
    if not cf.applied:
        cf.q_with, cf.q_without = math.floor(t.quantity * g), t.quantity
    elif g > 0:
        cf.q_with, cf.q_without = t.quantity, math.floor(t.quantity / g)
    else:
        cf.source, cf.note = "missing", "recorded gate factor is 0 — no-gate size not derivable"
    return cf


def _counterfactual(t: TradeRow, tier: str, dec: dict[str, Any] | None, cfg: GateValueConfig) -> _Counterfactual:
    if tier == "unknown":
        return _Counterfactual(
            "missing", note="no DECISION record and no deterministic CandidateRanking for this session"
        )
    if tier != "doubtful":
        return _Counterfactual("not_applicable", t.quantity, t.quantity)
    return _doubtful_counterfactual(t, dec, cfg)


def _traded_arm(cf: _Counterfactual, evaluable: bool) -> str | None:
    if not evaluable:
        return None
    if cf.source == "not_applicable":
        return "same"
    return "with_gate" if cf.applied else "without_gate"


def join_trade(t: TradeRow, decisions: dict, rankings: dict, cfg: GateValueConfig) -> dict[str, Any]:
    dec = decisions.get((t.environment, t.session_date, t.symbol))
    tier, tier_source = _tier_for(t, dec, rankings.get((t.environment, t.session_date)))
    per_share = net_per_share(t, cfg.cost_bps_per_side)
    cf = _counterfactual(t, tier, dec, cfg)
    evaluable = cf.q_with is not None and cf.q_without is not None
    pnl_with: Decimal | None = None
    pnl_without: Decimal | None = None
    effect: Decimal | None = None
    if cf.q_with is not None and cf.q_without is not None:
        pnl_with, pnl_without = per_share * cf.q_with, per_share * cf.q_without
        effect = pnl_with - pnl_without
    return {
        "environment": t.environment,
        "session_date": t.session_date,
        "symbol": t.symbol,
        "tier": tier,
        "tier_source": tier_source,
        "quantity": t.quantity,
        "gross_pnl": _money(t.gross_pnl),
        "qty_with_gate": cf.q_with,
        "qty_without_gate": cf.q_without,
        "counterfactual_source": cf.source,
        "traded_arm": _traded_arm(cf, evaluable),
        "pnl_with_gate": _money(pnl_with),
        "pnl_without_gate": _money(pnl_without),
        "gate_effect": _money(effect),
        "evaluable": evaluable,
        "note": cf.note,
        "_pnl": t.gross_pnl,
        "_net_per_share": float(per_share),
        "_effect": effect,
        "_with": pnl_with,
        "_without": pnl_without,
    }


# ── statistics ────────────────────────────────────────────────────────────────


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


def _counterfactual_sources(rows: list[dict[str, Any]]) -> dict[str, int]:
    sources: dict[str, int] = {}
    for r in rows:
        if r["tier"] == "doubtful" or r["counterfactual_source"] == "missing":
            sources[r["counterfactual_source"]] = sources.get(r["counterfactual_source"], 0) + 1
    return dict(sorted(sources.items()))


def _effect_totals(rows: list[dict[str, Any]]) -> dict[str, Any]:
    ev = [r for r in rows if r["evaluable"]]
    with_ = sum((r["_with"] for r in ev), Decimal("0"))
    without = sum((r["_without"] for r in ev), Decimal("0"))
    totals: dict[str, Any] = {
        "n_evaluable_trades": len(ev),
        "n_gated_trades": sum(1 for r in ev if r["tier"] in GATED_TIERS),
        "n_size_changed_trades": sum(1 for r in ev if r["qty_with_gate"] != r["qty_without_gate"]),
        "n_not_evaluable_trades": len(rows) - len(ev),
        "total_pnl_with_gate": None,
        "total_pnl_without_gate": None,
        "total_gate_effect": None,
        "counterfactual_sources": _counterfactual_sources(rows),
    }
    if ev:
        totals["total_pnl_with_gate"] = _money(with_)
        totals["total_pnl_without_gate"] = _money(without)
        totals["total_gate_effect"] = _money(with_ - without)
    return totals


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


@dataclass(frozen=True)
class _Evidence:
    """Counts the verdict thresholds are checked against (complete sessions only)."""

    effects: list[float]
    sessions: int
    gated: int
    doubtful: int
    nonzero: int


def _verdict_evidence(rows: list[dict[str, Any]], sessions: list[dict[str, Any]]) -> _Evidence:
    # Only complete sessions (every trade evaluable) enter the verdict: a session whose
    # doubtful trade has no counterfactual would otherwise look like "no effect".
    eval_sessions = [s for s in sessions if s["complete"]]
    effects = [float(s["_effect"]) for s in eval_sessions]
    complete_keys = {(s["environment"], s["session_date"]) for s in eval_sessions}
    n_doubtful = sum(
        1
        for r in rows
        if r["evaluable"] and r["tier"] == "doubtful" and (r["environment"], r["session_date"]) in complete_keys
    )
    return _Evidence(
        effects=effects,
        sessions=len(eval_sessions),
        gated=sum(s["n_gated_trades"] for s in eval_sessions),
        doubtful=n_doubtful,
        nonzero=sum(1 for e in effects if e != 0),
    )


def _ci_text(boot: dict[str, Any], cfg: GateValueConfig, where: str) -> str:
    return (
        f"mean session gate effect {boot['mean']} with {int(cfg.confidence * 100)}% CI "
        f"[{boot['ci_low']}, {boot['ci_high']}] {where}"
    )


def _collecting(ev: _Evidence, cfg: GateValueConfig) -> bool:
    return (
        ev.sessions < cfg.min_sessions
        or ev.gated < cfg.min_gated_trades
        or ev.doubtful < cfg.min_doubtful_trades
        or ev.nonzero < cfg.min_nonzero_sessions
    )


def _gate_verdict(ev: _Evidence, boot: dict[str, Any], cfg: GateValueConfig) -> tuple[str, str]:
    if _collecting(ev, cfg):
        return "COLLECTING", (
            f"{ev.sessions} evaluable session(s) (need {cfg.min_sessions}), {ev.gated} gated "
            f"trade(s) (need {cfg.min_gated_trades}), {ev.doubtful} doubtful trade(s) (need "
            f"{cfg.min_doubtful_trades}) and {ev.nonzero} session(s) where the gate changed P&L "
            f"(need {cfg.min_nonzero_sessions}) — not enough data to judge the gate"
        )
    if all(e == 0 for e in ev.effects):
        return (
            "NO_DETECTABLE_EFFECT",
            "the gate never changed a traded size in the window (no evaluable doubtful trades)",
        )
    if boot["ci_low"] is None:
        return "NO_DETECTABLE_EFFECT", "fewer than 2 complete sessions — no confidence interval can be formed"
    if boot["ci_low"] > 0:
        return "HELPS", _ci_text(boot, cfg, "entirely above 0")
    if boot["ci_high"] is not None and boot["ci_high"] < 0:
        return "HURTS", _ci_text(boot, cfg, "entirely below 0")
    return "NO_DETECTABLE_EFFECT", _ci_text(boot, cfg, "includes 0")


def _by_environment(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_env: dict[str, Any] = {}
    for env in sorted({r["environment"] for r in rows}):
        sel = [r for r in rows if r["environment"] == env]
        by_env[env] = {
            "per_tier": _tier_stats(sel),
            "gate_effect": _effect_totals(sel),
            "n_sessions": len({r["session_date"] for r in sel}),
        }
    return by_env


def _missing_data(decisions: dict, totals: dict[str, Any]) -> list[str]:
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
    return missing


def _caveats(totals: dict[str, Any], cfg: GateValueConfig) -> list[str]:
    caveats = [*CAVEATS, cost_caveat(cfg.cost_bps_per_side)]
    if totals["counterfactual_sources"].get("rule_derived"):
        caveats.append(
            "Some doubtful counterfactuals are rule_derived: the published ×0.5 rule applied to the traded "
            f"quantity, assuming {'applied' if cfg.doubtful_sizing_applied else 'observe-only'} doubtful sizing "
            "(ALT_AGI_DOUBTFUL_SIZING_ENABLED="
            f"{'true' if cfg.doubtful_sizing_applied else 'false'}) — not a recorded value."
        )
    return caveats


def _window(start: str | None, end: str | None, rows: list[dict[str, Any]]) -> dict[str, Any]:
    session_dates = sorted({r["session_date"] for r in rows})
    return {
        "start": start,
        "end": end,
        "first_session": session_dates[0] if session_dates else None,
        "last_session": session_dates[-1] if session_dates else None,
    }


def _config_dict(cfg: GateValueConfig) -> dict[str, Any]:
    return {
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
    }


def _verdict_block(
    ev: _Evidence, boot: dict[str, Any], cfg: GateValueConfig, rows: list, sessions: list[dict[str, Any]]
) -> dict[str, Any]:
    verdict, reason = against_random(_gate_verdict(ev, boot, cfg), complete_session_rows(rows, sessions), cfg)
    return {
        "verdict": verdict,
        "reason": reason,
        "evaluable_sessions": ev.sessions,
        "gated_trades": ev.gated,
        "doubtful_trades": ev.doubtful,
        "nonzero_sessions": ev.nonzero,
        "sessions_helped": sum(1 for e in ev.effects if e > 0),
        "sessions_hurt": sum(1 for e in ev.effects if e < 0),
        "sessions_neutral": sum(1 for e in ev.effects if e == 0),
        "significance": boot,
    }


def _public(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Report rows without their private (``_``-prefixed) working fields."""
    return [{k: v for k, v in r.items() if not k.startswith("_")} for r in items]


def _data_availability(
    rows: list[dict[str, Any]], inputs: tuple[list, list, dict, dict], skipped: list[str]
) -> dict[str, Any]:
    trade_snapshots, decision_snapshots, decisions, rankings = inputs
    trade_keys = {(r["environment"], r["session_date"], r["symbol"]) for r in rows}
    return {
        "trade_outcome_sessions": len({k for k in _latest_per_session(trade_snapshots)}),
        "decision_sessions": len({k for k in _latest_per_session(decision_snapshots)}),
        "ranking_sessions": len(rankings),
        "trades_total": len(rows),
        "trades_tier_from_decision": sum(1 for r in rows if r["tier_source"] == "decision"),
        "trades_tier_from_ranking": sum(1 for r in rows if r["tier_source"] == "ranking"),
        "trades_tier_unknown": sum(1 for r in rows if r["tier_source"] == "none"),
        "decisions_without_outcome": sum(1 for k in decisions if k not in trade_keys),
        "gate_rejections_counted": 0,
        "skipped_trade_rows": skipped,
    }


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
    trade_snapshots = in_window(trade_snapshots, start, end)
    decision_snapshots = in_window(decision_snapshots, start, end)
    ranking_records = in_window(ranking_records, start, end)

    trades, skipped = normalize_trades(trade_snapshots)
    decisions = normalize_decisions(decision_snapshots)
    rankings = normalize_ranking_tiers(ranking_records)
    rows = [join_trade(t, decisions, rankings, cfg) for t in trades]

    sessions = _session_rows(rows)
    ev = _verdict_evidence(rows, sessions)
    totals = _effect_totals(rows)
    boot = bootstrap_mean_ci(ev.effects, resamples=cfg.bootstrap_resamples, confidence=cfg.confidence, seed=cfg.seed)
    return {
        "method_version": METHOD_VERSION,
        "environment": environment,
        "strategy_id": strategy_id,
        "window": _window(start, end, rows),
        "config": _config_dict(cfg),
        "verdict": _verdict_block(ev, boot, cfg, rows, sessions),
        "per_tier": _tier_stats(rows),
        "gate_effect": totals,
        "by_environment": _by_environment(rows),
        "sessions": _public(sessions),
        "trades": _public(rows),
        "data_availability": _data_availability(
            rows, (trade_snapshots, decision_snapshots, decisions, rankings), skipped
        ),
        "missing": _missing_data(decisions, totals),
        "definitions": dict(DEFINITIONS),
        "caveats": _caveats(totals, cfg),
    }
