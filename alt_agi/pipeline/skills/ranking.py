"""opportunity-ranking: the CandidateRanking of one CANDIDATES snapshot.

fetch (existing ranking, premarket scan, SPY premarket gap, after-hours moves) →
compute (off-market signals → ``POST /v1/analytics/ranking`` → tiers, projections,
evidence and the record; pure apart from the ranking call) → publish (content-addressed
id per snapshot; a 409 means the snapshot is already ranked — keep that record).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any

import httpx

from alt_agi.pipeline.skills.common import (
    HTTP_CONFLICT,
    intel_id,
    isoformat,
    logger,
    producer_run_id,
    session_valid_until_or_fallback,
    strategy_tag,
    typed_output,
)
from alt_agi.pipeline.skills.ranking_features import (
    _ah_confirmation_score,
    _catalyst_gap_term,
    _degraded_input_limitations,
    _gap_quality_score,
    _predicted_return_pct,
    _premarket_vol_score,
    _risk_estimate_pct,
    _spy_gap_match_score,
    catalyst_signals,
    conflicting_symbols,
    regime_features,
)

if TYPE_CHECKING:
    from alt_agi.pipeline.deterministic import DeterministicSkillRunner

RANKING_LOOKUP_LIMIT = 200
# Gate threshold: top 50% by contextual_rank = approved, bottom 50% = doubtful. Matches the
# ALT_AGI_GATE_THRESHOLD=0.50 default in alt-backend's IntelligenceConsumer — both sides
# must use the same fraction.
GATE_THRESHOLD = 0.50
GAP_SWEET_SPOT_PCT = 2.0
RANKING_WEIGHTS = {
    # RVOL is the primary ORB selection feature (Zarattini et al., SSRN 4729284).
    # No inverted-ATR term: stops are ATR-scaled, so preferring low ATR%
    # buys no risk benefit and just selects quiet names.
    "relative_volume": "2.0",
    "premarket_vol": "0.5",  # premarket volume / ADV — pre-open RVOL proxy
    "dollar_or_volume": "0.5",  # liquidity, price-normalized
    "gap_quality": "0.3",  # bigger gaps fade more often — floor, not driver
    "catalyst_gap_term": "0.2",
    "ah_confirmation": "0.15",
    "spy_gap_match": "0.10",
}


@dataclass
class RankingRun:
    """Everything one ranking run gathers and derives (scope, inputs, signals, output)."""

    session_date: str
    now: datetime
    context: dict[str, Any]
    snapshot: dict[str, Any]
    regime_record: dict[str, Any] | None
    catalyst_record: dict[str, Any] | None
    regime: tuple[str, str, str] = ("NEUTRAL", "UNKNOWN", "NORMAL")
    degraded_limitations: list[str] = field(default_factory=list)
    premarket_lookup: dict[str, dict] = field(default_factory=dict)
    spy_gap: dict[str, Any] = field(default_factory=dict)
    ah_data: dict[str, dict] = field(default_factory=dict)
    boosts: dict[str, float] = field(default_factory=dict)
    catalyst_types: dict[str, str] = field(default_factory=dict)
    catalyst_evidence_ids: dict[str, list[str]] = field(default_factory=dict)
    enriched: list[dict[str, Any]] = field(default_factory=list)
    rankings: list[dict[str, Any]] = field(default_factory=list)

    @property
    def snap_id(self) -> str:
        return self.snapshot["snapshot_id"]

    @property
    def content_digest(self) -> str:
        return self.snapshot.get("content_digest", "")

    @property
    def raw_candidates(self) -> list[dict[str, Any]]:
        return self.snapshot.get("payload", {}).get("candidates", [])

    @property
    def all_symbols(self) -> list[Any]:
        return [c.get("symbol") for c in self.raw_candidates if c.get("symbol")]

    @property
    def degraded_inputs(self) -> list[str]:
        return [lim.split(":", 1)[0] for lim in self.degraded_limitations]

    @property
    def spy_direction(self) -> str:
        return self.spy_gap.get("direction", "flat")


# ── fetch ────────────────────────────────────────────────────────────────────


def _existing_ranking(rt: DeterministicSkillRunner, snap_id: str, content_digest: str) -> dict[str, Any] | None:
    """One ranking per CANDIDATES snapshot. Expired rankings count too (they expire at
    16:30 ET; a later re-run must not re-rank the same snapshot), and the environment is
    required — CandidateRanking is PAPER_ACTUAL/LIVE_ACTUAL and the list endpoint fails
    closed to PUBLIC_OBSERVATION without it."""
    params = {
        "typed_output_type": "CandidateRanking",
        "strategy_id": rt._ctx["strategy_id"],
        "session_date": rt._session_date,
        "exclude_expired": "false",
        "limit": "200",
    }
    if rt._ctx.get("environment"):
        params["environment"] = rt._ctx["environment"]
    existing = rt._get("/v1/intelligence", params=params)
    if len(existing.get("items", [])) >= RANKING_LOOKUP_LIMIT:
        logger.warning(
            "pipeline: ranking dedupe lookup returned 200 records for session=%s — list may be truncated",
            rt._session_date,
        )
    for rec in existing.get("items", []):
        if rt._ranking_matches(rec, snap_id, content_digest):
            logger.info("pipeline: v2 ranking already exists for snap=%s digest=%s", snap_id[:12], content_digest[:12])
            return {
                "created": False,
                "existing": rec,
                "degraded_inputs": list((rec.get("metrics") or {}).get("degraded_inputs") or []),
            }
    return None


def _premarket_lookup(rt: DeterministicSkillRunner) -> dict[str, dict]:
    """symbol → premarket scan row (gap data stored at 08:00-09:28 ET); {} when unavailable."""
    lookup: dict[str, dict] = {}
    try:
        pm_resp = rt._get(
            "/v1/intelligence",
            params={
                "typed_output_type": "PremktScanResult",
                "strategy_id": rt._ctx.get("strategy_id", ""),
                "session_date": rt._session_date,
                "exclude_expired": "true",
                "limit": "1",
            },
        )
        for pm_item in pm_resp.get("items", []):
            if pm_item.get("status") in ("COMPLETE", "PARTIAL"):
                for pm_cand in typed_output(pm_item).get("candidates", []):
                    if pm_cand.get("symbol"):
                        lookup[pm_cand["symbol"]] = pm_cand
        logger.info("pipeline: premarket lookup loaded symbols=%d session=%s", len(lookup), rt._session_date)
    except Exception as exc:
        logger.warning("pipeline: could not load PremktScanResult: %s", exc)
    return lookup


def _spy_premarket_gap() -> dict[str, Any]:
    from alt_agi.adapters.yahoo_finance import _fetch_spy_premarket_gap_sync  # noqa: PLC0415

    spy_gap = _fetch_spy_premarket_gap_sync()
    logger.debug(
        "pipeline: spy_gap direction=%s gap_pct=%.2f", spy_gap.get("direction", "flat"), spy_gap.get("gap_pct", 0)
    )
    return spy_gap


def _after_hours(symbols: list[str], session_date: str) -> dict[str, dict]:
    if not symbols:
        return {}
    try:
        from alt_agi.adapters.yahoo_finance import fetch_ah_data_batch_sync  # noqa: PLC0415

        ah_data = fetch_ah_data_batch_sync(symbols, session_date)
        ah_available = sum(1 for v in ah_data.values() if v.get("available"))
        logger.info("pipeline: AH data symbols=%d available=%d", len(symbols), ah_available)
    except Exception as exc:
        logger.warning("pipeline: AH data fetch failed (non-critical): %s", exc)
        return {}
    else:
        return ah_data


# ── compute ──────────────────────────────────────────────────────────────────


def _enriched_candidate(run: RankingRun, c: dict[str, Any]) -> dict[str, Any]:
    """The candidate with every off-market signal pre-computed to [0,1] or a small offset."""
    direction, structure, volatility = run.regime
    sym = c.get("symbol", "")
    pm = run.premarket_lookup.get(sym, {})
    ah = run.ah_data.get(sym, {})
    gap_pct: float | None = pm.get("gap_pct")
    catalyst_boost = run.boosts.get(sym, 0.0)
    catalyst_type = run.catalyst_types.get(sym, "NONE")
    ah_move: float | None = ah.get("ah_move_pct") if ah.get("available") else None
    return {
        **c,
        # Legacy field — kept for backward compat with existing skill consumers
        "catalyst_boost": catalyst_boost,
        "gap_quality": _gap_quality_score(gap_pct, volatility, direction, structure),
        "premarket_vol": _premarket_vol_score(pm.get("premarket_volume"), pm.get("avg_volume_10d")),
        "catalyst_gap_term": _catalyst_gap_term(catalyst_boost, gap_pct),
        "ah_confirmation": _ah_confirmation_score(ah_move, gap_pct),
        "spy_gap_match": _spy_gap_match_score(run.spy_direction, gap_pct, catalyst_type),
        # Pass-through audit fields (not scored — no extractor reads these)
        "_gap_pct": gap_pct,
        "_ah_move_pct": ah_move,
        "_spy_direction": run.spy_direction,
        "_catalyst_type": catalyst_type,
    }


def enrich_candidates(run: RankingRun) -> list[dict[str, Any]]:
    """Statically eligible candidates with their off-market signals (missing data → 0)."""
    return [_enriched_candidate(run, c) for c in run.raw_candidates if c.get("static_eligible", True)]


def _float_or_none(value: Any) -> float | None:
    return float(value or 0) or None


def tiered_rankings(run: RankingRun, raw_rankings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Ranking entries with tier (approved = top GATE_THRESHOLD by contextual rank) and the
    ATR-based projections downstream sizing and stop placement use."""
    direction, structure, volatility = run.regime
    n_ranked = len(raw_rankings)
    enriched_lookup = {c["symbol"]: c for c in run.enriched}
    rankings = []
    for r in raw_rankings:
        sym = r.get("symbol", "")
        ec = enriched_lookup.get(sym, {})
        atr_val, or_open_val = _float_or_none(ec.get("atr")), _float_or_none(ec.get("or_open"))
        approved = n_ranked > 0 and r.get("contextual_rank", n_ranked) / n_ranked <= GATE_THRESHOLD
        rankings.append(
            {
                "symbol": sym,
                "baseline_rank": r.get("baseline_rank", 0),
                "contextual_rank": r.get("contextual_rank", 0),
                "tier": "approved" if approved else "doubtful",
                "feature_contributions": r.get("feature_contributions", {}),
                "evidence_ids": run.catalyst_evidence_ids.get(sym, []),
                # predicted_return_pct: expected gain if OR breakout follows through.
                # risk_estimate_pct:    natural stop distance (OR-low or ATR fraction).
                "predicted_return_pct": _predicted_return_pct(
                    atr_val, or_open_val, direction, structure, float(ec.get("catalyst_boost") or 0)
                ),
                "risk_estimate_pct": _risk_estimate_pct(
                    atr_val, or_open_val, _float_or_none(ec.get("or_low")), volatility
                ),
            }
        )
    return rankings


def _completeness(expected: int, actual: int) -> str:
    if actual == expected and actual > 0:
        return "COMPLETE"
    return "PARTIAL" if actual > 0 else "INSUFFICIENT"


@dataclass(frozen=True)
class RankingAudit:
    """Counts the record reports (completeness, coverage, catalyst effects)."""

    expected: int
    actual: int
    completeness: str
    gapped: list[str]
    ah_confirmed: list[str]
    boosted: list[str]
    conflicting: list[str]

    @classmethod
    def of(cls, run: RankingRun) -> RankingAudit:
        expected, actual = len(run.enriched), len(run.rankings)
        return cls(
            expected=expected,
            actual=actual,
            completeness=_completeness(expected, actual),
            gapped=[c["symbol"] for c in run.enriched if (c.get("_gap_pct") or 0) >= GAP_SWEET_SPOT_PCT],
            ah_confirmed=[c["symbol"] for c in run.enriched if c.get("ah_confirmation", 0) > 0],
            boosted=[s for s, b in run.boosts.items() if b > 0],
            conflicting=conflicting_symbols(run.catalyst_record),
        )


class _Evidence:
    """Evidence entries observed/available at one instant."""

    def __init__(self, as_of: str) -> None:
        self.as_of = as_of

    def __call__(self, evidence_id: str, source: str, ref: str, description: str) -> dict[str, Any]:
        return {
            "evidence_id": evidence_id,
            "source": source,
            "source_reference": ref,
            "observed_at": self.as_of,
            "available_at": self.as_of,
            "description": description,
        }


def _input_evidence(run: RankingRun, a: RankingAudit, ev: _Evidence) -> list[dict]:
    """One entry per upstream input that was available (regime, catalysts, scan, AH, SPY)."""
    sd = run.session_date
    direction, structure, volatility = run.regime
    optional = (
        (
            run.regime_record,
            lambda: ev(
                f"ev-regime-{sd}",
                "market-regime-intelligence",
                (run.regime_record or {}).get("intelligence_id", ""),
                f"MarketRegimeAssessment: {direction} {structure} {volatility}. "
                f"Used for gap_quality multiplier and volatility cap.",
            ),
        ),
        (
            run.catalyst_record,
            lambda: ev(
                f"ev-catalyst-{sd}",
                "catalyst-research-intelligence",
                (run.catalyst_record or {}).get("intelligence_id", ""),
                f"CatalystAssessment: catalyst_gap_term applied for {len(run.boosts)} symbols",
            ),
        ),
        (
            run.premarket_lookup,
            lambda: ev(
                f"ev-premarket-{sd}",
                "premarket-scan-intelligence",
                f"PremktScanResult-{sd}",
                f"Pre-market gap data for {len(run.premarket_lookup)} symbols from TradingView. "
                f"Gapping ≥2%: {len(a.gapped)} symbols.",
            ),
        ),
        (
            run.ah_data,
            lambda: ev(
                f"ev-ah-{sd}",
                "yahoo-finance-ah-adapter",
                "yfinance-prepost",
                f"After-hours data (prior session) for {len(run.all_symbols)} symbols. "
                f"AH-confirmed: {len(a.ah_confirmed)} symbols {a.ah_confirmed[:5]}.",
            ),
        ),
        (
            run.spy_gap.get("available"),
            lambda: ev(
                f"ev-spy-gap-{sd}",
                "yahoo-finance-spy-premarket",
                "yfinance-prepost-SPY",
                f"SPY pre-market gap: {run.spy_gap.get('gap_pct', 0):.2f}% direction={run.spy_direction}. "
                f"Used for spy_gap_match signal.",
            ),
        ),
    )
    return [make() for present, make in optional if present]


def _evidence(run: RankingRun, a: RankingAudit, as_of: str) -> list[dict]:
    """The evidence chain: snapshot first, then each upstream input that was available."""
    ev = _Evidence(as_of)
    snapshot = {
        **ev(
            f"ev-candidates-{run.session_date}",
            "candidates-snapshot",
            run.snap_id,
            f"Frozen CANDIDATES snapshot {run.snap_id} with {len(run.raw_candidates)} symbols",
        ),
        "content_digest": run.content_digest[:16] if run.content_digest else None,
    }
    return [snapshot, *_input_evidence(run, a, ev)]


def _findings(run: RankingRun, a: RankingAudit) -> list[dict[str, Any]]:
    sd = run.session_date
    direction, structure, volatility = run.regime
    gap_mult = "1.1× (BULLISH+TRENDING)" if direction == "BULLISH" and structure == "TRENDING" else "1.0×"
    return [
        {
            "finding": (
                f"Ranked {a.actual} of {a.expected} eligible candidates. completeness={a.completeness}. "
                f"Pre-market gap data for {len(run.premarket_lookup)} of {a.expected} candidates. "
                f"Gapping ≥2% (sweet spot): {len(a.gapped)} symbols."
            ),
            "evidence_ids": [f"ev-candidates-{sd}"],
        },
        {
            "finding": (
                f"AH confirmation: {len(a.ah_confirmed)} symbols had prior-day AH move "
                f">1% in same direction as gap: {a.ah_confirmed}."
            ),
            "evidence_ids": [f"ev-ah-{sd}"],
        },
        {
            "finding": (
                f"SPY pre-market: direction={run.spy_direction} "
                f"gap={run.spy_gap.get('gap_pct', 0):.2f}%. "
                f"Catalyst boosts applied to {len(a.boosted)} symbols. "
                f"Earnings proximity (CONFLICTING): {a.conflicting}."
            ),
            "evidence_ids": [f"ev-spy-gap-{sd}", f"ev-catalyst-{sd}"],
        },
        {
            "finding": (
                f"Regime: {direction} {structure} volatility={volatility}. "
                f"Gap multiplier: {gap_mult}. "
                f"Vol cap: {'4% (HIGH)' if volatility == 'HIGH' else '8% (normal)'}."
            ),
            "evidence_ids": ([f"ev-regime-{sd}"] if run.regime_record else []),
        },
    ]


def _metrics(run: RankingRun, a: RankingAudit) -> dict[str, Any]:
    return {
        "total_candidates": len(run.raw_candidates),
        "eligible_candidates": a.expected,
        "ranked_candidates": a.actual,
        "catalyst_boosted": len(a.boosted),
        "earnings_conflicting": len(a.conflicting),
        "gapped_ge2pct": len(a.gapped),
        "ah_confirmed": len(a.ah_confirmed),
        "premarket_data_coverage": len(run.premarket_lookup),
        "spy_direction": run.spy_direction,
        "regime_direction": run.regime[0],
        "regime_volatility": run.regime[2],
        "completeness": a.completeness,
        "degraded_inputs": run.degraded_inputs,
    }


def _summary(run: RankingRun, a: RankingAudit) -> str:
    direction, structure, volatility = run.regime
    degraded = run.degraded_inputs
    return (
        f"Ranking v2 (off-market signals): {a.actual} candidates ranked. "
        f"Top 3: {', '.join(r['symbol'] for r in run.rankings[:3]) if run.rankings else 'none'}. "
        f"Gap coverage: {len(run.premarket_lookup)}/{a.expected}. "
        f"AH-confirmed: {len(a.ah_confirmed)}. "
        f"SPY: {run.spy_direction}. "
        f"Regime: {direction} {structure} {volatility}. "
        f"Catalyst boosts: {a.boosted}. Conflicts: {a.conflicting}. "
        + (f"DEGRADED inputs: {', '.join(degraded)}. " if degraded else "")
        + "Agent tier may supersede with enriched analysis and refined projections."
    )


def _limitations(run: RankingRun, a: RankingAudit) -> list[str]:
    n_ah = sum(1 for v in run.ah_data.values() if v.get("available"))
    spy = (
        "SPY pre-market gap available"
        if run.spy_gap.get("available")
        else "SPY pre-market gap unavailable — spy_gap_match set to 0 for all candidates"
    )
    return run.degraded_limitations + [
        "DETERMINISTIC: ranking weights are research-derived but unvalidated on live paper data — use shadow period to validate before tightening gate threshold",  # noqa: E501
        f"GAP_COVERAGE: pre-market gap data for {len(run.premarket_lookup)}/{a.expected} candidates — missing gap defaults to 0 (neutral, not penalized)",  # noqa: E501
        f"AH_COVERAGE: AH data for {n_ah}/{len(run.all_symbols)} candidates — missing defaults to 0 (neutral)",
        f"SPY_GAP: {spy}",
        "FAIL_OPEN: all missing signals default to 0 (neutral contribution) — no candidate is penalized for missing data",  # noqa: E501
    ]


def build_ranking_record(run: RankingRun) -> dict[str, Any]:
    """The CandidateRanking record (pure)."""
    a = RankingAudit.of(run)
    as_of = isoformat(run.now)
    return {
        # One ranking per candidates snapshot: a re-freeze gets its own record
        # (consumers match on candidate_snapshot_id) instead of a 409.
        "intelligence_id": intel_id(
            "opportunity-ranking",
            run.session_date,
            f"{strategy_tag(run.context.get('strategy_id'))}-{(run.content_digest or run.snap_id)[:16]}",
        ),
        "producer_run_id": producer_run_id(run.session_date),
        "skill_name": "opportunity-ranking",
        "skill_version": "2.0.0",
        "model_id": "deterministic",
        "context": run.context,
        "input_snapshot_ids": [run.snap_id],
        "as_of": as_of,
        # 16:30 ET session EOD (as_of + 8h after a manual / backfill run past the close)
        "valid_until": session_valid_until_or_fallback(run.session_date, run.now, 8),
        "status": "COMPLETE" if a.completeness in ("COMPLETE", "PARTIAL") else "INSUFFICIENT_DATA",
        "evidence": _evidence(run, a, as_of),
        "findings": _findings(run, a),
        "metrics": _metrics(run, a),
        "typed_output": {
            "candidate_snapshot_id": run.snap_id,
            "candidate_content_digest": run.content_digest,
            "ranking_method_id": "deterministic-weighted-v2",
            "ranking_method_version": "2.0.0",
            "feature_definition_version": "2.0.0",
            "completeness": a.completeness,
            "rankings": run.rankings,
        },
        "typed_output_type": "CandidateRanking",
        "summary": _summary(run, a),
        "limitations": _limitations(run, a),
    }


# ── publish ──────────────────────────────────────────────────────────────────


def _publish(rt: DeterministicSkillRunner, run: RankingRun, record: dict[str, Any]) -> dict[str, Any]:
    try:
        result = rt._post("/v1/intelligence", record)
    except httpx.HTTPStatusError as exc:
        if exc.response is None or exc.response.status_code != HTTP_CONFLICT:
            raise
        # The ranking id is content-addressed per snapshot: a 409 means this snapshot
        # was already ranked (by an earlier run, with earlier prices). That stored
        # ranking is the decision of record — treat as done, never re-publish.
        prev = rt._get(f"/v1/intelligence/{record['intelligence_id']}")
        if not (isinstance(prev, dict) and rt._ranking_matches(prev, run.snap_id, run.content_digest)):
            raise
        logger.info(
            "pipeline: ranking %s already stored for snap=%s — keeping it", record["intelligence_id"], run.snap_id[:12]
        )
        return {
            "created": False,
            "existing": prev,
            "intelligence_id": record["intelligence_id"],
            "degraded_inputs": list((prev.get("metrics") or {}).get("degraded_inputs") or []),
        }
    result = {**result, "degraded_inputs": run.degraded_inputs}
    a = RankingAudit.of(run)
    logger.info(
        "pipeline: opportunity-ranking v2 published session=%s created=%s completeness=%s "
        "gap_coverage=%d/%d ah_confirmed=%d spy=%s",
        run.session_date,
        result.get("created"),
        a.completeness,
        len(run.premarket_lookup),
        a.expected,
        len(a.ah_confirmed),
        run.spy_direction,
    )
    return result


# ── skill ────────────────────────────────────────────────────────────────────


def _gather(rt: DeterministicSkillRunner, run: RankingRun, upstream_errors: dict[str, str]) -> None:
    """Regime / catalyst inputs and the off-market data sources, in the historical order."""
    run.regime = regime_features(run.regime_record)
    run.degraded_limitations = _degraded_input_limitations(run.regime_record, run.catalyst_record, upstream_errors)
    if run.degraded_inputs:
        logger.warning(
            "pipeline: opportunity-ranking with degraded inputs %s session=%s", run.degraded_inputs, run.session_date
        )
    run.premarket_lookup = _premarket_lookup(rt)
    run.spy_gap = _spy_premarket_gap()
    run.ah_data = _after_hours(run.all_symbols, run.session_date)
    run.boosts, run.catalyst_types, run.catalyst_evidence_ids = catalyst_signals(run.catalyst_record)


def run_opportunity_ranking(
    rt: DeterministicSkillRunner,
    candidates_snapshot: dict[str, Any],
    regime_record: dict[str, Any] | None,
    catalyst_record: dict[str, Any] | None,
    upstream_errors: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Opportunity ranking with full off-market signal integration (see the facade docstring)."""
    logger.info("pipeline: running opportunity-ranking session=%s", rt._session_date)
    run = RankingRun(rt._session_date, rt.now(), rt._ctx, candidates_snapshot, regime_record, catalyst_record)
    done = _existing_ranking(rt, run.snap_id, run.content_digest)
    if done is not None:
        return done
    if not run.raw_candidates:
        logger.warning("pipeline: no candidates in snapshot %s", run.snap_id)
        return {"created": False, "reason": "no_candidates"}
    _gather(rt, run, upstream_errors or {})
    run.enriched = enrich_candidates(run)
    if not run.enriched:
        logger.warning("pipeline: no eligible candidates after filtering snap=%s", run.snap_id)
        return {"created": False, "reason": "no_eligible_candidates"}
    ranking_resp = rt._post(
        "/v1/analytics/ranking",
        {"candidates": run.enriched, "weights": RANKING_WEIGHTS, "normalization": "percentile"},
    )
    run.rankings = tiered_rankings(run, ranking_resp.get("rankings", []))
    return _publish(rt, run, build_ranking_record(run))
