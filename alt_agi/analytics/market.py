"""Market analytics — returns, volatility, relative strength, gaps, breadth."""
from __future__ import annotations

from decimal import Decimal, localcontext
from typing import Sequence


def _d(x: float | int | str | Decimal) -> Decimal:
    return Decimal(str(x))


def log_return(prev: Decimal, curr: Decimal) -> Decimal:
    """Continuous log return. Requires positive prices."""
    if prev <= 0 or curr <= 0:
        raise ValueError("prices must be positive for log return")
    import math
    with localcontext() as ctx:
        ctx.prec = 60
        return Decimal(str(math.log(float(curr / prev))))


def simple_return(prev: Decimal, curr: Decimal) -> Decimal:
    """Simple (arithmetic) return = (curr - prev) / prev."""
    if prev == 0:
        raise ValueError("prev price cannot be zero")
    return (curr - prev) / prev


def realized_volatility_annualized(returns: Sequence[Decimal], trading_days: int = 252) -> Decimal:
    """Population std of log returns, annualized by sqrt(trading_days).

    Returns NaN if fewer than 2 returns provided.
    """
    n = len(returns)
    if n < 2:
        return Decimal("NaN")
    with localcontext() as ctx:
        ctx.prec = 60
        mean = sum(returns) / _d(n)
        variance = sum((r - mean) ** 2 for r in returns) / _d(n)
        daily_vol = variance.sqrt()
        return daily_vol * _d(trading_days).sqrt()


def relative_strength(symbol_returns: Sequence[Decimal], benchmark_returns: Sequence[Decimal]) -> Decimal:
    """Cumulative relative strength = product(1+r_sym) / product(1+r_bench) - 1.

    Both sequences must have equal length >= 1.
    """
    if len(symbol_returns) != len(benchmark_returns):
        raise ValueError("symbol and benchmark return sequences must have equal length")
    if not symbol_returns:
        return Decimal("NaN")
    with localcontext() as ctx:
        ctx.prec = 60
        sym_cum = Decimal(1)
        bench_cum = Decimal(1)
        for s, b in zip(symbol_returns, benchmark_returns):
            sym_cum *= (1 + _d(s))
            bench_cum *= (1 + _d(b))
        if bench_cum == 0:
            return Decimal("NaN")
        return sym_cum / bench_cum - 1


def opening_gap(prev_close: Decimal, today_open: Decimal) -> Decimal:
    """Opening gap = (today_open - prev_close) / prev_close.

    Positive = gap up, negative = gap down.
    """
    if prev_close <= 0:
        raise ValueError("prev_close must be positive")
    return (today_open - prev_close) / prev_close


def market_breadth(advancing: int, declining: int, unchanged: int = 0) -> dict:
    """Advance/decline ratio and breadth thrust.

    Returns ratio (NaN if declining==0), net_breadth, total_issues.
    """
    total = advancing + declining + unchanged
    ratio = _d(advancing) / _d(declining) if declining > 0 else Decimal("NaN")
    return {
        "advancing": advancing,
        "declining": declining,
        "unchanged": unchanged,
        "total_issues": total,
        "ad_ratio": ratio,
        "net_breadth": advancing - declining,
    }


def intraday_trend(opens: Sequence[Decimal], closes: Sequence[Decimal]) -> dict:
    """Simple intraday trend characterization from bar-level data.

    Returns direction (UP/DOWN/FLAT), slope approximation, and consistency ratio.
    """
    n = len(opens)
    if n < 2:
        return {"direction": "UNKNOWN", "slope": Decimal("NaN"), "consistency_ratio": Decimal("NaN")}
    bar_returns = [_d(closes[i]) - _d(opens[i]) for i in range(n)]
    positive = sum(1 for r in bar_returns if r > 0)
    negative = sum(1 for r in bar_returns if r < 0)
    total_move = _d(closes[-1]) - _d(opens[0])
    slope = total_move / _d(n)
    consistency = _d(max(positive, negative)) / _d(n)
    if total_move > 0:
        direction = "UP"
    elif total_move < 0:
        direction = "DOWN"
    else:
        direction = "FLAT"
    return {"direction": direction, "slope": slope, "consistency_ratio": consistency}
