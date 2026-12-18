"""Analytics endpoints — deterministic calculations, no LLM required."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from alt_agi.contracts.errors import ValidationFailed
from alt_agi.contracts.core import SourceType
from alt_agi.api.auth import require_token
from alt_agi.services import analytics as analytics_svc
from alt_agi.analytics import portfolio as pfl
from alt_agi.analytics import execution as exc_
from alt_agi.analytics import performance as perf
from alt_agi.contracts.intel_gate import IntelligenceGateValue
from alt_agi.contracts.levers import LeverRegistry

router = APIRouter(prefix="/v1/analytics", tags=["analytics"])


def _d(x) -> Decimal:
    return Decimal(str(x))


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
    positions = body.get("positions", [])
    equity = _d(body.get("equity") or 0)
    sectors = body.get("sectors", {})

    result: dict[str, Any] = {}
    if positions and equity > 0:
        result["gross_exposure"] = str(pfl.gross_exposure(positions))
        result["net_exposure"] = str(pfl.net_exposure(positions))
        weights = pfl.position_weights(positions, equity)
        result["position_weights"] = {k: str(v) for k, v in weights.items()}
        result["max_concentration"] = str(pfl.max_concentration(weights))
        s_weights = pfl.sector_weights(positions, sectors, equity)
        result["sector_weights"] = {k: str(v) for k, v in s_weights.items()}
    else:
        result["note"] = "No positions or zero equity — no metrics computed"

    return result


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
    orders = body.get("orders", [])
    summary = exc_.order_outcome_summary(orders)
    order_rows = exc_.per_order_metrics(orders)
    summary.update(exc_.execution_quality_stats(order_rows))

    def _s(v):
        return str(v) if isinstance(v, Decimal) else v

    result = {k: _s(v) for k, v in summary.items()}
    # Per-order rows + no_trade flag: the response is a valid ExecutionAnalysis
    # typed_output once the producer adds evidence_ids.
    result["orders"] = [{k: _s(v) for k, v in r.items()} for r in order_rows]
    result["no_trade"] = len(orders) == 0

    participation_rate = body.get("participation_rate")
    daily_vol = body.get("daily_volatility_pct")
    if participation_rate is not None and daily_vol is not None:
        try:
            impact = exc_.market_impact_estimate_bps(
                float(participation_rate),
                float(daily_vol),
                k=float(body.get("impact_k", 0.5)),
            )
            result["market_impact_estimate_bps"] = str(impact)
        except (ValueError, Exception) as exc:
            result["market_impact_estimate_bps"] = None
            result["market_impact_error"] = str(exc)

    return result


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
    trades = body.get("trades", [])
    for t in trades:
        t.setdefault("gross_pnl", "0")
        t.setdefault("costs_known", False)

    stats = perf.trade_statistics(trades)

    equity_curve = [_d(e) for e in body.get("equity_curve", [])]
    if equity_curve:
        mdd = perf.maximum_drawdown(equity_curve)
        stats["max_drawdown"] = mdd

    if body.get("equity_start") and body.get("equity_end"):
        mdr = perf.cash_flow_aware_return(
            _d(body["equity_start"]),
            _d(body["equity_end"]),
            _d(body.get("deposits", "0")),
            _d(body.get("withdrawals", "0")),
        )
        stats["modified_dietz_return"] = mdr

    # Extended risk metrics — only computed when return series is provided
    raw_returns = body.get("returns", [])
    if raw_returns:
        returns = [_d(r) for r in raw_returns]
        risk_free = _d(body.get("risk_free_rate", "0"))
        ppy = int(body.get("periods_per_year", 252))

        stats["sortino_ratio"] = perf.sortino_ratio(returns, risk_free, ppy)
        stats["historical_var_95"] = perf.historical_var(returns, Decimal("0.95"))

        # Calmar: annualized mean period return / max drawdown
        if len(returns) >= 2:
            mean_r = sum(returns) / _d(len(returns))
            annualized_r = mean_r * _d(ppy)
            # Use drawdown already computed above, or recompute from equity curve
            mdd_for_calmar = stats.get("max_drawdown")
            if mdd_for_calmar is None and equity_curve:
                mdd_for_calmar = perf.maximum_drawdown(equity_curve)
            if mdd_for_calmar is not None:
                calmar_mdd = mdd_for_calmar if isinstance(mdd_for_calmar, Decimal) else _d(str(mdd_for_calmar))
                stats["calmar_ratio"] = perf.calmar_ratio(annualized_r, calmar_mdd)
            else:
                stats["calmar_ratio"] = None

        raw_bench = body.get("benchmark_returns", [])
        if raw_bench and len(raw_bench) == len(raw_returns):
            bench = [_d(r) for r in raw_bench]
            stats["information_ratio"] = perf.information_ratio(returns, bench, ppy)
        else:
            stats["information_ratio"] = None

        # GARCH is CPU-bound (~200-800ms) — run in executor to avoid blocking the event loop
        import asyncio as _asyncio  # noqa: PLC0415
        import functools as _functools  # noqa: PLC0415

        forecast_horizon = int(body.get("forecast_horizon", 5))
        stats["garch_forecast"] = await _asyncio.get_running_loop().run_in_executor(
            None,
            _functools.partial(perf.garch_vol_forecast, returns, horizon=forecast_horizon, periods_per_year=ppy),
        )

    # Serialize Decimal/None — bool values must pass through unchanged
    # garch_forecast is already a dict of serializable values, skip it in the flat serialization
    garch_forecast = stats.pop("garch_forecast", None)
    serialized = {k: str(v) if isinstance(v, Decimal) else v for k, v in stats.items()}
    if garch_forecast is not None:
        serialized["garch_forecast"] = garch_forecast
    return serialized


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
    report = await intelligence_gate_value(
        get_duck(),
        environment=environment,
        strategy_id=strategy_id,
        start=start.isoformat() if start else None,
        end=end.isoformat() if end else None,
        cfg=cfg,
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
    report = await lever_registry(
        get_duck(),
        environment=environment,
        strategy_id=strategy_id,
        start=start.isoformat() if start else None,
        end=end.isoformat() if end else None,
        lever_id=lever_id,
        cfg=cfg,
    )
    return LeverRegistry.model_validate(report)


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
    from alt_agi.config import settings as _s  # noqa: PLC0415

    names = frozenset(n.strip() for n in (_s.EXPERIMENT_RUNNER_PRINCIPALS or "").split(",") if n.strip())
    require_named_principal(_auth, names, "EXPERIMENT_RUNNER_PRINCIPALS")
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
