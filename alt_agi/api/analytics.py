"""Analytics endpoints — deterministic calculations, no LLM required."""

from __future__ import annotations

from datetime import date
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from alt_agi.contracts.errors import ValidationFailed
from alt_agi.contracts.core import SourceType
from alt_agi.api.auth import require_token
from alt_agi.services import analytics as analytics_svc
from alt_agi.contracts.intel_gate import IntelligenceGateValue
from alt_agi.contracts.levers import LeverRegistry

router = APIRouter(prefix="/v1/analytics", tags=["analytics"])


@router.post("/market")
async def market_analytics(body: dict[str, Any], _auth=Depends(require_token)) -> dict:
    """Compute market regime features from supplied observations.

    Input: {spy_returns: [...], qqq_returns: [...], advance: int, decline: int,
            or_open: float, prev_close: float}
    """
    return analytics_svc.market_features(body)


@router.post("/ranking")
async def ranking_analytics(body: dict[str, Any], _auth=Depends(require_token)) -> dict:
    """Rank candidates deterministically.

    Input: {candidates: [...], weights: {feature: weight},
            normalization: "percentile" (default, outlier-robust) | "minmax"}
    Default feature extractors: relative_volume, atr (inverted for sizing), or_volume.
    """
    return analytics_svc.rank(body)


@router.post("/portfolio")
async def portfolio_analytics(body: dict[str, Any], _auth=Depends(require_token)) -> dict:
    """Compute portfolio exposure and concentration metrics."""
    return analytics_svc.portfolio_metrics(body)


@router.post("/execution")
async def execution_analytics(body: dict[str, Any], _auth=Depends(require_token)) -> dict:
    """Compute execution quality metrics and optional pre-trade market impact estimate.

    Output fields match the ``ExecutionAnalysis`` typed output: outcome counts,
    fill_ratio_mean, no_fill_rate, avg/max adverse slippage (bps, positive = adverse),
    mean/max latency (seconds), ``orders[]`` per-order rows and ``no_trade``.

    Optional pre-trade impact (square-root model):
        participation_rate:   shares_to_trade / avg_daily_volume (float, e.g. 0.005)
        daily_volatility_pct: daily sigma as decimal (e.g. 0.02 for 2% daily vol).
                              ATR / price is an acceptable proxy.
        impact_k:             model constant (default 0.5, US equities)
    """
    return analytics_svc.execution_metrics(body)


@router.post("/performance")
async def performance_analytics(body: dict[str, Any], _auth=Depends(require_token)) -> dict:
    """Compute performance statistics from closed trade records and optional return series.

    Required inputs:
        trades: list of {gross_pnl, net_pnl?, costs_known}

    Optional inputs for extended risk metrics:
        equity_curve: list of equity observations for drawdown
        equity_start, equity_end, deposits, withdrawals: for Modified Dietz
        returns: list of period returns (floats) for Sortino, VaR, Calmar
        benchmark_returns: list matching returns length for Information Ratio
        risk_free_rate: annualized risk-free rate as float string (default "0")
        periods_per_year: int (default 252 trading days)
    """
    return await analytics_svc.performance_stats(body)


@router.get("/timeseries")
async def timeseries(
    strategy_id: str = Query(..., description="Strategy identifier"),
    skill: str = Query(..., description="Skill name, e.g. market-regime"),
    days: int = Query(90, ge=7, le=365, description="Days of history"),
    environment: str | None = Query(None, description="paper | live. Omitted → PUBLIC_OBSERVATION only (fail closed)."),
    _auth=Depends(require_token),
) -> dict:
    """Session-level time-series of typed_output for dashboard charting.

    Returns one entry per session_date — the latest COMPLETE non-superseded record for
    that session. Use to chart market regime history, ranking scores, or performance
    trends over time without client-side aggregation.

    Example:
        GET /v1/analytics/timeseries?strategy_id=ALT-ORB-01&skill=market-regime&days=30
        → {"points":[{"session_date":"2026-01-02","typed_output":{...},"model_id":"hermes"},...]}
    """
    from alt_agi.storage.duckdb_database import get_duck  # noqa: PLC0415
    from alt_agi.storage.duckdb_repositories import IntelligenceRepo  # noqa: PLC0415

    repo = IntelligenceRepo(get_duck())
    points = await repo.timeseries_query(
        strategy_id=strategy_id,
        skill_name=skill,
        days=days,
        environment=environment,
    )
    return {
        "strategy_id": strategy_id,
        "environment": environment,
        "skill": skill,
        "days": days,
        "point_count": len(points),
        "points": points,
    }


@router.get("/intelligence-gate", response_model=IntelligenceGateValue)
async def intelligence_gate(
    environment: str = Query(
        "paper",
        description="paper | live | public. Defaults to paper; "
        "public returns PUBLIC_OBSERVATION only (no account-scoped trades).",
    ),
    strategy_id: str = Query("ALT-ORB-01", max_length=64),
    start: date | None = Query(None, description="First session date (inclusive)"),
    end: date | None = Query(None, description="Last session date (inclusive)"),
    min_sessions: int = Query(20, ge=1, le=10000),
    min_gated_trades: int = Query(30, ge=1, le=100000),
    min_doubtful_trades: int = Query(30, ge=0, le=100000),
    min_nonzero_sessions: int = Query(10, ge=0, le=10000),
    allow_rule_derived: bool = Query(
        False,
        description="Use the published ×0.5 rule for doubtful trades "
        "with no recorded counterfactual (flagged rule_derived)",
    ),
    doubtful_sizing_applied: bool = Query(
        False,
        description="Worker ALT_AGI_DOUBTFUL_SIZING_ENABLED for "
        "rule-derived / recorded decisions without the flag (default false = "
        "observe-only, the worker default)",
    ),
    _auth=Depends(require_token),
) -> IntelligenceGateValue:
    """Does the AI intelligence gate improve results versus trading without it?

    Deterministic: joins TRADE_OUTCOME trades to the tier and counterfactual size the worker
    recorded (DECISION snapshots) or, for the tier only, alt-agi's deterministic
    CandidateRanking. Verdict COLLECTING | HELPS | HURTS | NO_DETECTABLE_EFFECT with a seeded
    bootstrap over per-session effects. Read scope; environment isolation as every
    account-scoped read (the default ``paper`` is enforced against the token's environments).
    """
    from alt_agi.analytics.intel_gate_value import GateValueConfig  # noqa: PLC0415
    from alt_agi.services.value_analytics import intelligence_gate_value  # noqa: PLC0415
    from alt_agi.api.auth import enforce_environment  # noqa: PLC0415
    from alt_agi.storage.duckdb_database import get_duck  # noqa: PLC0415

    if environment not in ("paper", "live", "public"):
        raise ValidationFailed(detail="environment must be paper, live or public")
    enforce_environment(_auth, environment)
    if start and end and start > end:
        raise ValidationFailed(detail="start must be on or before end")
    cfg = GateValueConfig(
        min_sessions=min_sessions,
        min_gated_trades=min_gated_trades,
        min_doubtful_trades=min_doubtful_trades,
        min_nonzero_sessions=min_nonzero_sessions,
        allow_rule_derived=allow_rule_derived,
        doubtful_sizing_applied=doubtful_sizing_applied,
    )
    s0, e0 = (start.isoformat() if start else None), (end.isoformat() if end else None)
    params: dict[str, Any] = {
        "environment": environment,
        "strategy_id": strategy_id,
        "start": s0,
        "end": e0,
        "cfg": cfg,
    }
    report = await _stored(
        "gate",
        params,
        lambda: intelligence_gate_value(
            get_duck(), environment=environment, strategy_id=strategy_id, start=s0, end=e0, cfg=cfg
        ),
    )
    return IntelligenceGateValue.model_validate(report)


@router.get("/levers", response_model=LeverRegistry)
async def levers(
    environment: str = Query("paper", description="paper | live | public (public carries no trades)"),
    strategy_id: str = Query("ALT-ORB-01", max_length=64),
    start: date | None = Query(None, description="First session date (inclusive)"),
    end: date | None = Query(None, description="Last session date (inclusive)"),
    lever_id: str | None = Query(None, max_length=64, description="Only this lever (and its trades)"),
    min_sessions: int = Query(20, ge=1, le=10000),
    min_applied_trades: int = Query(10, ge=1, le=100000),
    min_nonzero_sessions: int = Query(10, ge=0, le=10000),
    _auth=Depends(require_token),
) -> LeverRegistry:
    """The AI lever registry: every way alt-agi changes an ALT-ORB-01 entry, its bound, its
    observed mode, and whether it helps — measured per lever from the worker's recorded
    lever_effects joined to realized trades. Deterministic; read scope; environment isolation
    as every account-scoped read."""
    from alt_agi.analytics.lever_value import LeverValueConfig  # noqa: PLC0415
    from alt_agi.services.value_analytics import lever_registry  # noqa: PLC0415
    from alt_agi.api.auth import enforce_environment  # noqa: PLC0415
    from alt_agi.storage.duckdb_database import get_duck  # noqa: PLC0415

    if environment not in ("paper", "live", "public"):
        raise ValidationFailed(detail="environment must be paper, live or public")
    enforce_environment(_auth, environment)
    if start and end and start > end:
        raise ValidationFailed(detail="start must be on or before end")
    cfg = LeverValueConfig(
        min_sessions=min_sessions, min_applied_trades=min_applied_trades, min_nonzero_sessions=min_nonzero_sessions
    )
    s0, e0 = (start.isoformat() if start else None), (end.isoformat() if end else None)
    params: dict[str, Any] = {
        "environment": environment,
        "strategy_id": strategy_id,
        "start": s0,
        "end": e0,
        "lever_id": lever_id,
        "cfg": cfg,
    }
    report = await _stored(
        "levers",
        params,
        lambda: lever_registry(
            get_duck(), environment=environment, strategy_id=strategy_id, start=s0, end=e0, lever_id=lever_id, cfg=cfg
        ),
    )
    return LeverRegistry.model_validate(report)


async def _stored(kind: str, params: dict[str, Any], compute: Any) -> dict[str, Any]:
    """Spec 0021: a report is computed once per evidence state and stored (value_evidence); a read returns the
    stored report until a new session's records change the evidence."""
    from alt_agi.analytics.value_store import evidence_key  # noqa: PLC0415
    from alt_agi.storage.duckdb_database import get_duck  # noqa: PLC0415
    from alt_agi.storage.repos.value_evidence import ValueEvidenceRepo  # noqa: PLC0415

    from alt_agi.analytics import intel_gate_value, lever_value  # noqa: PLC0415
    from alt_agi.services.provenance import candidate_snapshot_producers, deterministic_producers  # noqa: PLC0415

    repo = ValueEvidenceRepo(get_duck())
    env, strategy = params["environment"], params.get("strategy_id")
    options = {k: v for k, v in params.items() if k not in ("environment", "strategy_id")}
    # the methods and the trust rules are part of the evidence: a deploy that changes either recomputes
    method = [
        lever_value.METHOD_VERSION,
        intel_gate_value.METHOD_VERSION,
        sorted(candidate_snapshot_producers()),
        sorted(deterministic_producers()),
    ]
    params_key = evidence_key(kind, env, strategy, options)
    key = evidence_key(kind, env, strategy, await repo.fingerprint(env, strategy), options, method)
    found = await repo.get(key)
    if found is not None:
        return found
    report = await compute()
    await repo.put(key, kind, params_key, report)
    return report


class SkipReplayItem(BaseModel):
    model_config = {"extra": "forbid"}

    symbol: str = Field(min_length=1, max_length=16, pattern=r"^[A-Z0-9.\-]+$")
    lever_id: Literal["catalyst_veto", "eligibility_exclusion"]
    decision: str = Field(min_length=1, max_length=200)
    sim_filled: bool
    sim_quantity: int = Field(ge=0)
    sim_pnl_gross: float | None = None
    sim_pnl_optimistic: float | None = None


class SkipReplayBody(BaseModel):
    model_config = {"extra": "forbid"}

    session_date: date
    items: list[SkipReplayItem] = Field(max_length=200)
    engine_ref: str | None = Field(default=None, max_length=64)
    engine_digest: str | None = Field(default=None, max_length=64)
    note: str = Field(default="", max_length=500)


@router.post("/levers/skip-replays", status_code=201)
async def post_skip_replays(body: SkipReplayBody, _auth=Depends(require_token)) -> dict:
    # POST /v1/analytics/* is read scope at the policy layer: restrict this one write to the
    # runner principal(s) so no read token can inject counterfactuals.
    from alt_agi.api.auth import require_named_principal  # noqa: PLC0415
    from alt_agi.config.roles import Role, role_registry  # noqa: PLC0415

    require_named_principal(_auth, role_registry().names(Role.EXPERIMENT_RUNNER), "EXPERIMENT_RUNNER_PRINCIPALS")
    """Store the nightly counterfactual replay of breakouts an alt-agi skip lever vetoed
    (alt-backend drift monitor: the engine simulates every frozen candidate, vetoed or not).
    Stored as a SKIP_REPLAY snapshot (paper, SHADOW_SIMULATION, BAR_MODELED); the lever
    registry turns it into skip-lever value verdicts. Idempotent per (date, items)."""
    import hashlib  # noqa: PLC0415
    import json as _json  # noqa: PLC0415

    from alt_agi.api.snapshots import snapshot_row  # noqa: PLC0415
    from alt_agi.storage.duckdb_database import get_duck  # noqa: PLC0415
    from alt_agi.storage.duckdb_repositories import SnapshotRepo  # noqa: PLC0415

    sd = body.session_date.isoformat()
    items = [i.model_dump() for i in body.items]
    digest = hashlib.sha256(_json.dumps(items, sort_keys=True).encode()).hexdigest()
    snap_id = f"skip-replay-{sd}-{digest[:16]}"
    # deterministic content (the id hashes the items): a re-post is the same snapshot
    now = f"{sd}T23:00:00+00:00"
    snap = {
        "snapshot_id": snap_id,
        "snapshot_type": "SKIP_REPLAY",
        "context": {
            "installation_id": "alt-backend",
            "environment": "paper",
            "account_ref": "replay",
            "strategy_id": "ALT-ORB-01",
            "strategy_version": "",
            "config_digest": body.engine_digest or "",
            "session_id": None,
            "session_date": sd,
            "data_feed": "sip",
            "source_type": SourceType.SHADOW_SIMULATION.value,
        },
        "observed_at": now,
        "available_at": now,
        "quality": "COMPLETE",
        "payload": {
            "session_date": sd,
            "items": items,
            "label": "BAR_MODELED",
            "engine_ref": body.engine_ref,
            "engine_digest": body.engine_digest,
            "note": body.note,
        },
        "limitations": [
            "counterfactual: the backtest engine's simulation of a breakout that "
            "live vetoed (BAR_MODELED, identical-fill assumption)"
        ],
        "source_ref": f"alt-backend drift {sd}",
    }
    from alt_agi.storage.duckdb_repositories import ConflictError  # noqa: PLC0415

    try:
        row = snapshot_row(snap)
        row["produced_by"] = getattr(_auth, "name", None)  # the lever registry trusts runner rows only
        result = await SnapshotRepo(get_duck()).insert(row)
    except ConflictError:
        result = "exists"  # same id = same items; metadata (engine digest) may differ
    return {"snapshot_id": snap_id, "result": result, "items": len(items)}
