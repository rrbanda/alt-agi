"""Deterministic analytics use cases behind ``POST /v1/analytics/{market,ranking,portfolio,execution,performance}``.

Pure computations over the request body (no persistence). Shared by the HTTP router and
the pipeline's in-process transport so both produce exactly the same response.
"""

from __future__ import annotations

import asyncio
import functools
from decimal import Decimal
from typing import Any

from alt_agi.analytics import execution as exc_
from alt_agi.analytics import market as mkt
from alt_agi.analytics import performance as perf
from alt_agi.analytics import portfolio as pfl
from alt_agi.analytics import ranking as rnk
from alt_agi.contracts.errors import ValidationFailed


def _d(x) -> Decimal:
    return Decimal(str(x))


def _stringify(values: dict[str, Any]) -> dict[str, Any]:
    return {k: str(v) if isinstance(v, Decimal) else v for k, v in values.items()}


def _return_features(body: dict[str, Any], result: dict[str, Any]) -> None:
    spy_returns = [_d(r) for r in body.get("spy_returns", [])]
    if len(spy_returns) >= 2:
        result["spy_realized_vol_annualized"] = str(mkt.realized_volatility_annualized(spy_returns))
    qqq_returns = [_d(r) for r in body.get("qqq_returns", [])]
    if spy_returns and qqq_returns and len(spy_returns) == len(qqq_returns):
        result["qqq_relative_strength"] = str(mkt.relative_strength(qqq_returns, spy_returns))


def _session_features(body: dict[str, Any], result: dict[str, Any]) -> None:
    advance = body.get("advance")
    decline = body.get("decline")
    if advance is not None and decline is not None:
        breadth = mkt.market_breadth(int(advance), int(decline), int(body.get("unchanged", 0)))
        result["breadth"] = _stringify(breadth)
    if "or_open" in body and "prev_close" in body:
        result["opening_gap"] = str(mkt.opening_gap(_d(body["prev_close"]), _d(body["or_open"])))
    if body.get("bar_opens") and body.get("bar_closes"):
        opens = [_d(o) for o in body["bar_opens"]]
        closes = [_d(c) for c in body["bar_closes"]]
        result["intraday_trend"] = _stringify(mkt.intraday_trend(opens, closes))


def _ftd_features(body: dict[str, Any], result: dict[str, Any]) -> None:
    """Follow-through day + distribution-day count: bar_closes, bar_highs, bar_lows and
    bar_volumes all present and the same length."""
    bar_highs_raw = body.get("bar_highs", [])
    bar_lows_raw = body.get("bar_lows", [])
    bar_volumes_raw = body.get("bar_volumes", [])
    bar_closes_raw = body.get("bar_closes", [])
    if not (bar_closes_raw and bar_highs_raw and bar_lows_raw and bar_volumes_raw):
        return
    c = [_d(x) for x in bar_closes_raw]
    h = [_d(x) for x in bar_highs_raw]
    lo = [_d(x) for x in bar_lows_raw]
    v = [int(x) for x in bar_volumes_raw]
    if len(c) == len(h) == len(lo) == len(v):
        result["follow_through_day"] = mkt.follow_through_day(c, h, lo, v)
        result["distribution_day_count"] = mkt.distribution_day_count(c, h, lo, v)


def market_features(body: dict[str, Any]) -> dict[str, Any]:
    """Market regime features from supplied observations (see the router docstring)."""
    result: dict[str, Any] = {}
    _return_features(body, result)
    _session_features(body, result)
    _ftd_features(body, result)
    return result


def rank(body: dict[str, Any]) -> dict[str, Any]:
    """Rank candidates deterministically (percentile or min-max normalisation)."""
    candidates = body.get("candidates", [])
    if not candidates:
        raise ValidationFailed(detail="candidates list required")

    weight_input = body.get(
        "weights",
        {
            "relative_volume": "1.0",
            "or_volume": "0.5",
            "atr_inverted": "0.3",
        },
    )
    weights = {k: _d(v) for k, v in weight_input.items()}

    def _num(c: dict, key: str) -> float | None:
        """Field as float, or None when absent — a missing value must earn no
        credit (rank_candidates scores NaN as 0), never be treated as a real 0."""
        v = c.get(key)
        if v is None or v == "":
            return None
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    def _price(c: dict) -> float | None:
        for key in ("or_open", "or_close", "prior_close", "close"):
            p = _num(c, key)
            if p is not None and p > 0:
                return p
        return None

    def _atr_pct(c: dict) -> float | None:
        atr, price = _num(c, "atr"), _price(c)
        return atr / price * 100.0 if atr is not None and price else None

    def _dollar_or_volume(c: dict) -> float | None:
        vol, price = _num(c, "or_volume"), _price(c)
        return vol * price if vol is not None and price else None

    def _neg(v: float | None) -> float | None:
        return -v if v is not None else None

    extractors = {
        "relative_volume": lambda c: _num(c, "relative_volume"),
        "or_volume": lambda c: _num(c, "or_volume"),
        # Dollar ATR (legacy): biased toward low-priced stocks — prefer atr_pct_inverted
        "atr_inverted": lambda c: _neg(_num(c, "atr")),
        # Scale-free: ATR as % of price, inverted (lower relative volatility scores higher)
        "atr_pct_inverted": lambda c: _neg(_atr_pct(c)),
        # Opening-range dollar volume — liquidity comparable across price levels
        "dollar_or_volume": _dollar_or_volume,
        "catalyst_boost": lambda c: float(c.get("catalyst_boost") or 0),
        # Off-market signal extractors — pre-computed scores where 0 means "no signal"
        "gap_quality": lambda c: float(c.get("gap_quality") or 0),
        "premarket_vol": lambda c: float(c.get("premarket_vol") or 0),
        "catalyst_gap_term": lambda c: float(c.get("catalyst_gap_term") or 0),
        "ah_confirmation": lambda c: float(c.get("ah_confirmation") or 0),
        "spy_gap_match": lambda c: float(c.get("spy_gap_match") or 0),
    }

    normalization = body.get("normalization", "percentile")
    if normalization not in ("percentile", "minmax"):
        raise ValidationFailed(detail="normalization must be 'percentile' or 'minmax'")
    ranked = rnk.rank_candidates(candidates, weights, extractors, normalization=normalization)
    return {"rankings": ranked, "candidate_count": len(ranked)}


# ── portfolio / execution / performance (``POST /v1/analytics/{portfolio,execution,performance}``) ──


def portfolio_metrics(body: dict[str, Any]) -> dict[str, Any]:
    """Portfolio exposure and concentration metrics."""
    positions = body.get("positions", [])
    equity = _d(body.get("equity") or 0)
    sectors = body.get("sectors", {})
    result: dict[str, Any] = {}
    if positions and equity > 0:
        try:
            result["gross_exposure"] = str(pfl.gross_exposure(positions))
            result["net_exposure"] = str(pfl.net_exposure(positions))
            weights = pfl.position_weights(positions, equity)
            result["position_weights"] = {k: str(v) for k, v in weights.items()}
            result["max_concentration"] = str(pfl.max_concentration(weights))
            s_weights = pfl.sector_weights(positions, sectors, equity)
            result["sector_weights"] = {k: str(v) for k, v in s_weights.items()}
        except (KeyError, ValueError, ArithmeticError) as exc:
            raise ValidationFailed(detail=f"position value is missing or not a number: {exc}") from None
    else:
        result["note"] = "No positions or zero equity — no metrics computed"
    return result


def _plain(v: Any) -> Any:
    return str(v) if isinstance(v, Decimal) else v


def _market_impact(body: dict[str, Any], result: dict[str, Any]) -> None:
    """Optional pre-trade square-root impact estimate (participation_rate + daily_volatility_pct)."""
    participation_rate = body.get("participation_rate")
    daily_vol = body.get("daily_volatility_pct")
    if participation_rate is None or daily_vol is None:
        return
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


def execution_metrics(body: dict[str, Any]) -> dict[str, Any]:
    """Execution quality metrics (an ``ExecutionAnalysis`` typed_output minus evidence_ids)."""
    orders = body.get("orders", [])
    summary = exc_.order_outcome_summary(orders)
    order_rows = exc_.per_order_metrics(orders)
    summary.update(exc_.execution_quality_stats(order_rows))
    result = {k: _plain(v) for k, v in summary.items()}
    # Per-order rows + no_trade flag: the response is a valid ExecutionAnalysis
    # typed_output once the producer adds evidence_ids.
    result["orders"] = [{k: _plain(v) for k, v in r.items()} for r in order_rows]
    result["no_trade"] = len(orders) == 0
    _market_impact(body, result)
    return result


def _equity_stats(body: dict[str, Any], stats: dict[str, Any]) -> list[Decimal]:
    """Drawdown (equity_curve) and Modified Dietz (equity_start/end); returns the curve."""
    equity_curve = [_d(e) for e in body.get("equity_curve", [])]
    if equity_curve:
        stats["max_drawdown"] = perf.maximum_drawdown(equity_curve)
    if body.get("equity_start") and body.get("equity_end"):
        stats["modified_dietz_return"] = perf.cash_flow_aware_return(
            _d(body["equity_start"]),
            _d(body["equity_end"]),
            _d(body.get("deposits", "0")),
            _d(body.get("withdrawals", "0")),
        )
    return equity_curve


def _calmar(returns: list[Decimal], ppy: int, stats: dict[str, Any], equity_curve: list[Decimal]) -> None:
    """Calmar: annualized mean period return / max drawdown (needs >= 2 returns)."""
    if len(returns) < 2:
        return
    annualized_r = sum(returns) / _d(len(returns)) * _d(ppy)
    mdd = stats.get("max_drawdown")
    if mdd is None and equity_curve:
        mdd = perf.maximum_drawdown(equity_curve)
    if mdd is None:
        stats["calmar_ratio"] = None
        return
    stats["calmar_ratio"] = perf.calmar_ratio(annualized_r, mdd if isinstance(mdd, Decimal) else _d(str(mdd)))


async def _risk_stats(body: dict[str, Any], stats: dict[str, Any], equity_curve: list[Decimal]) -> None:
    """Sortino, VaR, Calmar, information ratio and GARCH — only with a return series."""
    raw_returns = body.get("returns", [])
    if not raw_returns:
        return
    returns = [_d(r) for r in raw_returns]
    ppy = int(body.get("periods_per_year", 252))
    stats["sortino_ratio"] = perf.sortino_ratio(returns, _d(body.get("risk_free_rate", "0")), ppy)
    stats["historical_var_95"] = perf.historical_var(returns, Decimal("0.95"))
    _calmar(returns, ppy, stats, equity_curve)
    raw_bench = body.get("benchmark_returns", [])
    if raw_bench and len(raw_bench) == len(raw_returns):
        stats["information_ratio"] = perf.information_ratio(returns, [_d(r) for r in raw_bench], ppy)
    else:
        stats["information_ratio"] = None
    # GARCH is CPU-bound (~200-800ms) — run in executor to avoid blocking the event loop
    horizon = int(body.get("forecast_horizon", 5))
    stats["garch_forecast"] = await asyncio.get_running_loop().run_in_executor(
        None, functools.partial(perf.garch_vol_forecast, returns, horizon=horizon, periods_per_year=ppy)
    )


async def performance_stats(body: dict[str, Any]) -> dict[str, Any]:
    """Trade statistics plus optional drawdown / Modified Dietz / risk ratios / GARCH."""
    trades = body.get("trades", [])
    for t in trades:
        t.setdefault("gross_pnl", "0")
        t.setdefault("costs_known", False)
    stats = perf.trade_statistics(trades)
    equity_curve = _equity_stats(body, stats)
    await _risk_stats(body, stats, equity_curve)
    # Serialize Decimal/None — bool values must pass through unchanged; garch_forecast is
    # already a dict of serializable values and is appended last.
    garch_forecast = stats.pop("garch_forecast", None)
    serialized = {k: _plain(v) for k, v in stats.items()}
    if garch_forecast is not None:
        serialized["garch_forecast"] = garch_forecast
    return serialized
