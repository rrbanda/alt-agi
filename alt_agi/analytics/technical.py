"""
Deterministic technical indicators — no LLM, no I/O.

Sources reused from TradingView-MCP project (MIT license):
  Repository: https://github.com/atilaahmettaner/tradingview-mcp
  Commit inspected: upstream main (Nov 2024)
  Original paths: src/indicators.py
  Modifications: Rewritten using Decimal arithmetic for precision;
                 error handling tightened; ATR uses Wilder smoothing
                 consistent with alt_orb.atr14.

All calculations use Python Decimal for consistency with alt-backend price arithmetic.
Units and rounding rules are documented per function.
"""
from __future__ import annotations

from decimal import Decimal, localcontext
from typing import Sequence


def _d(x: float | int | str | Decimal) -> Decimal:
    return Decimal(str(x))


# ── ATR (Wilder) ──────────────────────────────────────────────────────────────

def atr(highs: Sequence, lows: Sequence, closes: Sequence, period: int = 14) -> list[Decimal]:
    """Wilder ATR. Returns list of len(closes) with None-equivalent (NaN) for warmup.

    Requires at least period+1 bars. Result[i] is NaN sentinel (Decimal('NaN'))
    for i < period.

    Units: same as price (USD for US equities).
    """
    n = len(closes)
    if len(highs) != n or len(lows) != n:
        raise ValueError("highs/lows/closes must have equal length")
    if n < period + 1:
        raise ValueError(f"ATR({period}) requires >= {period+1} bars, got {n}")

    result: list[Decimal] = [Decimal("NaN")] * n
    with localcontext() as ctx:
        ctx.prec = 60
        p = _d(period)
        trs: list[Decimal] = []
        for i in range(1, n):
            h, l, pc = _d(highs[i]), _d(lows[i]), _d(closes[i - 1])
            if h < l:
                raise ValueError(f"bar {i}: high {h} < low {l}")
            tr = max(h - l, abs(h - pc), abs(l - pc))
            trs.append(tr)

        # Wilder seed = simple mean of first `period` TRs
        seed = sum(trs[:period]) / p
        result[period] = seed
        for i, tr in enumerate(trs[period:], start=period + 1):
            result[i] = (result[i - 1] * (p - 1) + tr) / p

    return result


# ── EMA ───────────────────────────────────────────────────────────────────────

def ema(values: Sequence, period: int) -> list[Decimal]:
    """Exponential moving average. NaN for warmup bars.

    Seed = simple mean of first `period` values.
    """
    n = len(values)
    if n < period:
        raise ValueError(f"EMA({period}) requires >= {period} values, got {n}")
    result: list[Decimal] = [Decimal("NaN")] * n
    with localcontext() as ctx:
        ctx.prec = 60
        k = _d(2) / (_d(period) + 1)
        seed = sum(_d(v) for v in values[:period]) / _d(period)
        result[period - 1] = seed
        for i, v in enumerate(values[period:], start=period):
            result[i] = _d(v) * k + result[i - 1] * (1 - k)
    return result


# ── RSI ───────────────────────────────────────────────────────────────────────

def rsi(closes: Sequence, period: int = 14) -> list[Decimal]:
    """Wilder RSI. Range [0, 100]. NaN for warmup bars.

    Undefined (returns NaN) if avg_loss is 0 and avg_gain is 0.
    """
    n = len(closes)
    if n < period + 1:
        raise ValueError(f"RSI({period}) requires >= {period+1} values, got {n}")
    result: list[Decimal] = [Decimal("NaN")] * n
    with localcontext() as ctx:
        ctx.prec = 60
        p = _d(period)
        gains: list[Decimal] = []
        losses: list[Decimal] = []
        for i in range(1, n):
            diff = _d(closes[i]) - _d(closes[i - 1])
            gains.append(max(diff, Decimal(0)))
            losses.append(max(-diff, Decimal(0)))

        avg_gain = sum(gains[:period]) / p
        avg_loss = sum(losses[:period]) / p

        def _rsi(ag: Decimal, al: Decimal) -> Decimal:
            if ag + al == 0:
                return Decimal("NaN")
            if al == 0:
                return Decimal("100")
            rs = ag / al
            return Decimal("100") - Decimal("100") / (1 + rs)

        result[period] = _rsi(avg_gain, avg_loss)
        for i, (g, l) in enumerate(zip(gains[period:], losses[period:]), start=period + 1):
            avg_gain = (avg_gain * (p - 1) + g) / p
            avg_loss = (avg_loss * (p - 1) + l) / p
            result[i] = _rsi(avg_gain, avg_loss)

    return result


# ── MACD ──────────────────────────────────────────────────────────────────────

def macd(
    closes: Sequence,
    fast: int = 12,
    slow: int = 26,
    signal_period: int = 9,
) -> tuple[list[Decimal], list[Decimal], list[Decimal]]:
    """MACD line, signal line, histogram. NaN for warmup bars.

    Returns (macd_line, signal_line, histogram).
    """
    fast_ema = ema(closes, fast)
    slow_ema = ema(closes, slow)
    n = len(closes)
    macd_line: list[Decimal] = [Decimal("NaN")] * n
    for i in range(slow - 1, n):
        if not (fast_ema[i].is_nan() or slow_ema[i].is_nan()):
            macd_line[i] = fast_ema[i] - slow_ema[i]

    valid_macd = [v for v in macd_line if not v.is_nan()]
    if len(valid_macd) < signal_period:
        return macd_line, [Decimal("NaN")] * n, [Decimal("NaN")] * n

    signal_vals = ema(valid_macd, signal_period)
    signal_line: list[Decimal] = [Decimal("NaN")] * n
    histogram: list[Decimal] = [Decimal("NaN")] * n
    valid_indices = [i for i, v in enumerate(macd_line) if not v.is_nan()]
    for idx, sig in zip(valid_indices[signal_period - 1:], signal_vals[signal_period - 1:]):
        if not sig.is_nan():
            signal_line[idx] = sig
            histogram[idx] = macd_line[idx] - sig

    return macd_line, signal_line, histogram


# ── Bollinger Bands ───────────────────────────────────────────────────────────

def bollinger_bands(
    closes: Sequence,
    period: int = 20,
    num_std: float = 2.0,
) -> tuple[list[Decimal], list[Decimal], list[Decimal]]:
    """Returns (upper, middle, lower). NaN for warmup bars.

    Middle = SMA(period). Upper/lower = middle ± num_std * population std.
    """
    n = len(closes)
    upper: list[Decimal] = [Decimal("NaN")] * n
    middle: list[Decimal] = [Decimal("NaN")] * n
    lower: list[Decimal] = [Decimal("NaN")] * n
    k = _d(num_std)
    with localcontext() as ctx:
        ctx.prec = 60
        for i in range(period - 1, n):
            window = [_d(closes[j]) for j in range(i - period + 1, i + 1)]
            avg = sum(window) / _d(period)
            variance = sum((v - avg) ** 2 for v in window) / _d(period)
            std = variance.sqrt()
            middle[i] = avg
            upper[i] = avg + k * std
            lower[i] = avg - k * std
    return upper, middle, lower
