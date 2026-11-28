"""Market analytics — returns, volatility, relative strength, gaps, breadth, FTD, distribution days."""
from __future__ import annotations

from decimal import Decimal, localcontext
from typing import Any, Sequence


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


def follow_through_day(
    closes: Sequence[Decimal],
    highs: Sequence[Decimal],
    lows: Sequence[Decimal],
    volumes: Sequence[int],
    *,
    lookback: int = 65,
    min_price_change: Decimal = Decimal("0.015"),
    ftd_day_min: int = 4,
    ftd_day_max: int = 10,
) -> dict[str, Any]:
    """Detect O'Neil Follow-Through Day on a price/volume series.

    FTD confirms a market bottom: on Day 4-10 of a rally attempt, the index closes
    up ≥1.5% on higher volume than the prior session. All inputs must be the same length.

    Returns:
        status: "FTD_CONFIRMED" | "RALLY_ATTEMPT" | "UNDER_CORRECTION" | "INSUFFICIENT_DATA"
        rally_day: current rally day count from the recent low
        ftd_date_index: index where FTD occurred (None if not confirmed)
        price_change_pct: price change % on FTD day (None if not confirmed)
        volume_expansion_pct: volume expansion % vs prior day on FTD (None if not confirmed)
        recent_low_index: index of the low used as the rally starting point
    """
    n = len(closes)
    if n < 10 or not (len(highs) == len(lows) == len(volumes) == n):
        return {
            "status": "INSUFFICIENT_DATA", "rally_day": 0,
            "ftd_date_index": None, "price_change_pct": None,
            "volume_expansion_pct": None, "recent_low_index": None,
        }

    # Find the recent low in the last `lookback` bars
    start = max(0, n - lookback)
    low_idx = start
    low_price = lows[start]
    for i in range(start, n):
        if lows[i] < low_price:
            low_price = lows[i]
            low_idx = i

    # Walk forward from the low, counting rally days
    rally_day = 0
    for i in range(low_idx, n):
        # Undercut: new low below the rally starting low → back under correction
        if lows[i] < low_price and i > low_idx:
            return {
                "status": "UNDER_CORRECTION", "rally_day": rally_day,
                "ftd_date_index": None, "price_change_pct": None,
                "volume_expansion_pct": None, "recent_low_index": low_idx,
            }

        rally_day += 1

        # Check FTD criteria on Days 4-10 of the rally
        if ftd_day_min <= rally_day <= ftd_day_max and i > 0:
            prev_close = _d(closes[i - 1])
            curr_close = _d(closes[i])
            if prev_close > 0:
                price_change = (curr_close - prev_close) / prev_close
                vol_expansion = None
                if volumes[i - 1] > 0:
                    vol_expansion = (Decimal(volumes[i]) / Decimal(volumes[i - 1]) - 1) * 100
                if price_change >= min_price_change and volumes[i] > volumes[i - 1]:
                    return {
                        "status": "FTD_CONFIRMED",
                        "rally_day": rally_day,
                        "ftd_date_index": i,
                        "price_change_pct": str(round(price_change * 100, 2)),
                        "volume_expansion_pct": str(round(vol_expansion, 1)) if vol_expansion is not None else None,
                        "recent_low_index": low_idx,
                    }

    return {
        "status": "RALLY_ATTEMPT", "rally_day": rally_day,
        "ftd_date_index": None, "price_change_pct": None,
        "volume_expansion_pct": None, "recent_low_index": low_idx,
    }


def distribution_day_count(
    closes: Sequence[Decimal],
    highs: Sequence[Decimal],
    lows: Sequence[Decimal],
    volumes: Sequence[int],
    *,
    window: int = 25,
    min_price_down: Decimal = Decimal("0.002"),
) -> dict[str, Any]:
    """Count O'Neil Distribution Days in the last `window` sessions.

    Distribution day: index closes down ≥0.2% on higher volume than the prior day.
    Stalling day: index closes up but in the lower half of its daily range on higher volume.

    ≥5 distribution days in 25 sessions signals a market under distribution (topping signal).

    Returns:
        distribution_days: count of distribution days
        stalling_days: count of stalling days
        total_days_analyzed: sessions analyzed
        verdict: "HEALTHY" | "CAUTION" | "DISTRIBUTION" | "DANGER" | "INSUFFICIENT_DATA"
        score: composite score 0-55 (mirrors O'Neil methodology)
    """
    n = len(closes)
    if n < 2 or not (len(highs) == len(lows) == len(volumes) == n):
        return {
            "distribution_days": 0, "stalling_days": 0,
            "total_days_analyzed": 0, "verdict": "INSUFFICIENT_DATA", "score": 0,
        }

    start = max(1, n - window)
    dist_count = 0
    stall_count = 0

    for i in range(start, n):
        prev_close = _d(closes[i - 1])
        curr_close = _d(closes[i])
        if prev_close <= 0:
            continue
        price_change = (curr_close - prev_close) / prev_close
        higher_vol = volumes[i] > volumes[i - 1]

        # Distribution: closed down ≥0.2% on higher volume
        if price_change <= -min_price_down and higher_vol:
            dist_count += 1
        # Stalling: closed up but in lower half of range on higher volume
        elif price_change > 0 and higher_vol:
            price_range = _d(highs[i]) - _d(lows[i])
            if price_range > 0 and (curr_close - _d(lows[i])) < price_range / 2:
                stall_count += 1

    total = n - start
    dist_score = 0
    if dist_count >= 6:
        dist_score = 40
    elif dist_count == 5:
        dist_score = 30
    elif dist_count == 4:
        dist_score = 20
    elif dist_count >= 2:
        dist_score = 10
    stall_score = min(15, stall_count * 3)
    score = dist_score + stall_score

    if score >= 55:
        verdict = "DANGER"
    elif score >= 35:
        verdict = "DISTRIBUTION"
    elif score >= 15:
        verdict = "CAUTION"
    else:
        verdict = "HEALTHY"

    return {
        "distribution_days": dist_count,
        "stalling_days": stall_count,
        "total_days_analyzed": total,
        "verdict": verdict,
        "score": score,
    }


def sector_uptrend_participation(
    sector_data: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Measure structural market breadth: % of sectors with Price > SMA50 > SMA200.

    Args:
        sector_data: {symbol: {close, ema50, ema200, label}} from YahooFinanceAdapter.sector_uptrend_data()
                     Keys ema50/ema200 may be SMA proxies — noted in return value.

    Returns:
        uptrend_pct: % of sectors in confirmed uptrend (string Decimal)
        confirmed_count: number of sectors with Price > SMA50 > SMA200
        total_sectors: total sectors analyzed
        verdict: "BROADLY_BULLISH" | "HEALTHY" | "SELECTIVE" | "WEAK" | "BEARISH" | "INSUFFICIENT_DATA"
        sectors: per-sector status string
    """
    if not sector_data:
        return {
            "uptrend_pct": None, "confirmed_count": 0,
            "total_sectors": 0, "verdict": "INSUFFICIENT_DATA", "sectors": {},
        }

    statuses: dict[str, str] = {}
    confirmed = 0

    for sym, data in sector_data.items():
        price = data.get("close")
        ema50 = data.get("ema50")
        ema200 = data.get("ema200")
        if price is None or ema50 is None or ema200 is None:
            statuses[sym] = "UNKNOWN"
            continue
        p = _d(price)
        e50 = _d(ema50)
        e200 = _d(ema200)
        if p > e50 > e200:
            statuses[sym] = "CONFIRMED_UPTREND"
            confirmed += 1
        elif p > e50:
            statuses[sym] = "EMERGING_UPTREND"
        elif p > e200:
            statuses[sym] = "SUPPORT_TEST"
        else:
            statuses[sym] = "NO_UPTREND"

    total = len(sector_data)
    if total == 0:
        return {
            "uptrend_pct": None, "confirmed_count": 0,
            "total_sectors": 0, "verdict": "INSUFFICIENT_DATA", "sectors": {},
        }

    pct = _d(confirmed) / _d(total) * 100

    if pct >= 80:
        verdict = "BROADLY_BULLISH"
    elif pct >= 60:
        verdict = "HEALTHY"
    elif pct >= 40:
        verdict = "SELECTIVE"
    elif pct >= 20:
        verdict = "WEAK"
    else:
        verdict = "BEARISH"

    return {
        "uptrend_pct": str(round(pct, 1)),
        "confirmed_count": confirmed,
        "total_sectors": total,
        "verdict": verdict,
        "sectors": statuses,
    }
