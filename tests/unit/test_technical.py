"""Technical indicator unit tests."""
import pytest
from decimal import Decimal

from alt_agi.analytics.technical import atr, ema, rsi, macd, bollinger_bands


def _d(x) -> Decimal:
    return Decimal(str(x))


# ── ATR ───────────────────────────────────────────────────────────────────────

def test_atr_requires_enough_bars():
    with pytest.raises(ValueError):
        atr([10] * 5, [9] * 5, [9.5] * 5, period=14)


def test_atr_produces_values():
    highs = [float(10 + i * 0.1) for i in range(20)]
    lows = [float(9 + i * 0.1) for i in range(20)]
    closes = [float(9.5 + i * 0.1) for i in range(20)]
    result = atr(highs, lows, closes, period=14)
    assert len(result) == 20
    # Warmup bars should be NaN
    for i in range(14):
        assert result[i].is_nan()
    # Period bar should not be NaN
    assert not result[14].is_nan()
    assert result[14] > 0


def test_atr_high_less_than_low_raises():
    highs = [10.0] * 20
    lows = [11.0] * 20  # low > high
    closes = [10.5] * 20
    with pytest.raises(ValueError):
        atr(highs, lows, closes)


# ── EMA ───────────────────────────────────────────────────────────────────────

def test_ema_basic():
    closes = [float(100 + i) for i in range(30)]
    result = ema(closes, 10)
    assert len(result) == 30
    # First 9 should be NaN
    for i in range(9):
        assert result[i].is_nan()
    assert not result[9].is_nan()


def test_ema_insufficient_data():
    with pytest.raises(ValueError):
        ema([100.0, 101.0], period=10)


# ── RSI ───────────────────────────────────────────────────────────────────────

def test_rsi_range():
    closes = [float(100 + i * (1 if i % 3 else -0.5)) for i in range(30)]
    result = rsi(closes, 14)
    assert len(result) == 30
    for val in result[14:]:
        if not val.is_nan():
            assert _d(0) <= val <= _d(100)


def test_rsi_all_up():
    closes = [float(100 + i) for i in range(20)]
    result = rsi(closes, 14)
    assert result[14] == _d(100)


def test_rsi_all_flat():
    closes = [100.0] * 20
    result = rsi(closes, 14)
    # All zeros → NaN (0/0)
    assert result[14].is_nan()


# ── MACD ──────────────────────────────────────────────────────────────────────

def test_macd_lengths():
    closes = [float(100 + i * 0.5) for i in range(50)]
    ml, sl, hist = macd(closes)
    assert len(ml) == len(sl) == len(hist) == 50


# ── Bollinger Bands ───────────────────────────────────────────────────────────

def test_bollinger_width():
    closes = [100.0] * 30
    upper, middle, lower = bollinger_bands(closes, period=20)
    # Constant series → std=0 → bands equal middle
    assert upper[19] == middle[19] == lower[19]


def test_bollinger_bands_length():
    closes = [float(100 + i) for i in range(30)]
    upper, middle, lower = bollinger_bands(closes, period=20)
    assert len(upper) == len(middle) == len(lower) == 30
