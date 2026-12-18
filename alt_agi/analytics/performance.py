"""Performance analytics — trade statistics, expectancy, drawdown, returns.

All monetary inputs must be Decimal.
Unknown/unavailable costs must remain None — never coerced to zero.
Undefined ratios remain None with a documented reason.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from collections.abc import Sequence


def _d(x) -> Decimal:
    return Decimal(str(x))


def trade_statistics(trades: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Compute closed-trade statistics.

    Each trade dict requires: gross_pnl (Decimal), net_pnl (Decimal | None),
                               costs_known (bool).

    Returns:
        closed_trade_count, win_count, loss_count, breakeven_count,
        gross_realized_pnl, net_realized_pnl (None if any costs unknown),
        avg_win_gross, avg_loss_gross (None if no wins/losses),
        win_rate (None if 0 trades),
        expectancy_gross (mean trade gross P&L, None if 0 trades),
        profit_factor (None if gross_loss == 0),
        all_costs_known.
    """
    n = len(trades)
    if n == 0:
        return {
            "closed_trade_count": 0,
            "win_count": 0,
            "loss_count": 0,
            "breakeven_count": 0,
            "gross_realized_pnl": Decimal(0),
            "net_realized_pnl": None,
            "avg_win_gross": None,
            "avg_loss_gross": None,
            "win_rate": None,
            "expectancy_gross": None,
            "profit_factor": None,
            "all_costs_known": True,
        }

    wins: list[Decimal] = []
    losses: list[Decimal] = []
    breakevens: list[Decimal] = []
    gross_total = Decimal(0)
    net_total: Decimal | None = Decimal(0)
    all_costs_known = True

    for t in trades:
        g = _d(t["gross_pnl"])
        gross_total += g
        if g > 0:
            wins.append(g)
        elif g < 0:
            losses.append(g)
        else:
            breakevens.append(g)

        if not t.get("costs_known", False):
            all_costs_known = False
        if net_total is not None and t.get("net_pnl") is not None:
            net_total += _d(t["net_pnl"])
        else:
            net_total = None

    win_rate = _d(len(wins)) / _d(n)
    expectancy = gross_total / _d(n)
    avg_win = sum(wins) / _d(len(wins)) if wins else None
    avg_loss = sum(losses) / _d(len(losses)) if losses else None
    gross_loss = sum(losses, Decimal(0))
    profit_factor = (sum(wins) / abs(gross_loss)) if losses else None

    return {
        "closed_trade_count": n,
        "win_count": len(wins),
        "loss_count": len(losses),
        "breakeven_count": len(breakevens),
        "gross_realized_pnl": gross_total,
        "net_realized_pnl": net_total if all_costs_known else None,
        "avg_win_gross": avg_win,
        "avg_loss_gross": avg_loss,
        "win_rate": win_rate,
        "expectancy_gross": expectancy,
        "profit_factor": profit_factor,
        "all_costs_known": all_costs_known,
    }


def maximum_drawdown(equity_curve: Sequence[Decimal]) -> Decimal:
    """Maximum drawdown as a positive fraction [0, 1].

    MDD = max((peak - trough) / peak) over the equity curve.
    Returns 0 if the curve is monotonically increasing or has < 2 points.
    """
    if len(equity_curve) < 2:
        return Decimal(0)
    peak = _d(equity_curve[0])
    mdd = Decimal(0)
    for eq in equity_curve[1:]:
        eq = _d(eq)
        peak = max(peak, eq)
        if peak > 0:
            dd = (peak - eq) / peak
            mdd = max(mdd, dd)
    return mdd


def cash_flow_aware_return(
    equity_start: Decimal,
    equity_end: Decimal,
    deposits: Decimal,
    withdrawals: Decimal,
) -> Decimal | None:
    """Modified Dietz return, adjusting for external cash flows.

    Assumes cash flows occur at the midpoint of the period.
    Returns None if starting equity is zero (undefined).

    Formula: (end - start - net_flows) / (start + net_flows/2)
    """
    if equity_start == 0:
        return None
    net_flows = deposits - withdrawals
    denominator = equity_start + net_flows / 2
    if denominator == 0:
        return None
    return (equity_end - equity_start - net_flows) / denominator


def sortino_ratio(
    returns: Sequence[Decimal],
    risk_free_rate: Decimal = Decimal("0"),
    periods_per_year: int = 252,
) -> Decimal | None:
    """Sortino ratio: annualized mean excess return / annualized downside deviation.

    More appropriate than Sharpe for ORB's asymmetric profile — only penalizes
    downside volatility (returns below the per-period risk-free rate), not upside.
    risk_free_rate is annualized and converted to per-period as rf / periods_per_year.

    Returns None when fewer than 2 returns or when downside deviation is zero
    (all returns are non-negative — ratio would be infinite, which is uninformative).
    """
    if len(returns) < 2:
        return None
    n = _d(len(returns))
    # risk_free_rate is ANNUALIZED (as documented at the API); returns are per period.
    rf_period = _d(risk_free_rate) / _d(periods_per_year)
    excess = [_d(r) - rf_period for r in returns]
    mean_excess = sum(excess) / n
    # Only returns below the per-period threshold count as downside
    downside_sq = [min(e, Decimal("0")) ** 2 for e in excess]
    downside_variance_period = sum(downside_sq) / n
    if downside_variance_period == 0:
        return None
    downside_deviation_annualized = (downside_variance_period * _d(periods_per_year)).sqrt()
    annualized_mean_excess = mean_excess * _d(periods_per_year)
    return annualized_mean_excess / downside_deviation_annualized


def calmar_ratio(
    annualized_return: Decimal,
    max_drawdown: Decimal,
) -> Decimal | None:
    """Calmar ratio: annualized return / maximum drawdown depth.

    Measures return per unit of peak-to-trough risk. Higher is better.
    Returns None when max_drawdown is zero (no drawdown over the period —
    ratio is infinite or undefined, not meaningful to report).
    """
    if max_drawdown == 0:
        return None
    return annualized_return / max_drawdown


def historical_var(
    returns: Sequence[Decimal],
    confidence_level: Decimal = Decimal("0.95"),
) -> Decimal | None:
    """Historical Value at Risk at given confidence level (1-day, expressed as positive loss).

    Returns the loss threshold exceeded only (1 - confidence_level) of the time.
    Example: 95% VaR of 0.021 means losses exceeded 2.1% only 5% of observed sessions.

    Returns None when fewer than 20 observations — insufficient for a reliable percentile.
    VaR is returned as a positive number (loss magnitude). If the tail return is positive
    (all returns non-negative), the negation yields a negative number; callers should treat
    negative VaR as indicating no meaningful loss tail was observed.
    """
    if len(returns) < 20:
        return None
    sorted_returns = sorted(_d(r) for r in returns)
    # Index of the (1 - confidence_level) quantile: floor of tail fraction
    tail_index = int(float((Decimal("1") - confidence_level) * _d(len(sorted_returns))))
    tail_index = max(0, min(tail_index, len(sorted_returns) - 1))
    # Negate: loss expressed as positive loss magnitude
    return -sorted_returns[tail_index]


def information_ratio(
    strategy_returns: Sequence[Decimal],
    benchmark_returns: Sequence[Decimal],
    periods_per_year: int = 252,
) -> Decimal | None:
    """Information ratio: annualized active return / annualized tracking error.

    Active return = strategy return − benchmark return per period.
    Use to compare intelligence-adjusted ORB mode against baseline ORB.

    Returns None when fewer than 2 observations, mismatched lengths, or when
    tracking error is zero (strategy and benchmark move identically — ratio undefined).
    """
    n = len(strategy_returns)
    if n < 2 or n != len(benchmark_returns):
        return None
    active = [_d(s) - _d(b) for s, b in zip(strategy_returns, benchmark_returns, strict=False)]
    nd = _d(n)
    mean_active = sum(active) / nd
    # Sample variance (denominator n-1)
    variance = sum((r - mean_active) ** 2 for r in active) / (nd - 1)
    if variance == 0:
        return None
    tracking_error_annualized = (variance * _d(periods_per_year)).sqrt()
    annualized_active = mean_active * _d(periods_per_year)
    return annualized_active / tracking_error_annualized


def garch_vol_forecast(
    returns: Sequence[Decimal],
    horizon: int = 5,
    periods_per_year: int = 252,
) -> dict[str, Any]:
    """GARCH(1,1) forward volatility forecast with Student-t distribution.

    Complements backward-looking realized vol with a forward-looking estimate.
    Student-t handles fat tails more appropriately than Gaussian for equity returns.
    Requires the `arch` package (pip install arch).

    Args:
        returns: Period returns as Decimal sequence (need ≥60 observations)
        horizon: Forecast horizon in trading days (default 5 = 1 week)
        periods_per_year: Trading periods per year for annualization (default 252)

    Returns dict with:
        available: False if arch not installed or fewer than 60 observations
        garch_vol_ann: Annualized forecasted vol (string Decimal) or None
        garch_vol_pct: Same expressed as percentage string or None
        persistence: alpha + beta from fit (closer to 1 = more persistent vol shocks)
        converged: whether the optimizer converged
        horizon_days: the forecast horizon used
        observations_used: number of return observations fed to the model
        limitations: list of any issues encountered
    """
    if len(returns) < 60:
        return {
            "available": False,
            "garch_vol_ann": None,
            "garch_vol_pct": None,
            "persistence": None,
            "converged": False,
            "horizon_days": horizon,
            "observations_used": len(returns),
            "limitations": [f"GARCH requires ≥60 return observations, got {len(returns)}"],
        }

    try:
        import math  # noqa: PLC0415
        import warnings as _w  # noqa: PLC0415

        import numpy as np  # noqa: PLC0415
        from arch import arch_model  # noqa: PLC0415
    except ImportError as exc:
        return {
            "available": False,
            "garch_vol_ann": None,
            "garch_vol_pct": None,
            "persistence": None,
            "converged": False,
            "horizon_days": horizon,
            "observations_used": len(returns),
            "limitations": [f"GARCH requires 'arch' package: pip install arch. Error: {exc}"],
        }

    try:
        _w.filterwarnings("ignore", category=UserWarning, module="arch")

        # arch expects percentage-scale returns (multiply by 100)
        log_returns = np.array([float(r) * 100 for r in returns])

        model = arch_model(log_returns, vol="garch", p=1, q=1, dist="t", rescale=False)
        with _w.catch_warnings():
            _w.simplefilter("ignore")
            fit_result = model.fit(disp="off", show_warning=False)

        forecast = fit_result.forecast(horizon=horizon)
        daily_var = float(forecast.variance.iloc[-1].mean())
        daily_vol = math.sqrt(daily_var) / 100  # convert back from percentage scale
        ann_vol = daily_vol * math.sqrt(periods_per_year)

        params = fit_result.params
        alpha = float(params.get("alpha[1]", 0))
        beta = float(params.get("beta[1]", 0))
        persistence = alpha + beta
        converged = int(fit_result.convergence_flag) == 0

        return {
            "available": True,
            "garch_vol_ann": str(round(_d(str(ann_vol)), 4)),
            "garch_vol_pct": str(round(_d(str(ann_vol * 100)), 2)),
            "persistence": str(round(_d(str(persistence)), 4)),
            "converged": converged,
            "horizon_days": horizon,
            "observations_used": len(returns),
            "limitations": [] if converged else ["GARCH_NOT_CONVERGED: estimate may be unreliable"],
        }

    except Exception as exc:
        return {
            "available": False,
            "garch_vol_ann": None,
            "garch_vol_pct": None,
            "persistence": None,
            "converged": False,
            "horizon_days": horizon,
            "observations_used": len(returns),
            "limitations": [f"GARCH_ERROR: {type(exc).__name__}: {exc}"],
        }
