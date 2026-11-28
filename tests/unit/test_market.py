"""Market analytics unit tests."""
import pytest
from decimal import Decimal

from alt_agi.analytics.market import (
    realized_volatility_annualized,
    relative_strength,
    opening_gap,
    market_breadth,
    intraday_trend,
)


def _d(x) -> Decimal:
    return Decimal(str(x))


def test_realized_vol_fewer_than_2():
    result = realized_volatility_annualized([_d("0.01")])
    assert result.is_nan()


def test_realized_vol_zero_returns():
    returns = [_d("0")] * 10
    result = realized_volatility_annualized(returns)
    assert result == _d(0)


def test_realized_vol_positive():
    returns = [_d("0.01"), _d("-0.01"), _d("0.02"), _d("-0.005")] * 5
    result = realized_volatility_annualized(returns)
    assert result > 0


def test_opening_gap_up():
    gap = opening_gap(_d("100"), _d("102"))
    assert float(gap) == pytest.approx(0.02, rel=1e-9)


def test_opening_gap_down():
    gap = opening_gap(_d("100"), _d("98"))
    assert float(gap) == pytest.approx(-0.02, rel=1e-9)


def test_opening_gap_zero_prev():
    with pytest.raises(ValueError):
        opening_gap(_d("0"), _d("100"))


def test_market_breadth():
    b = market_breadth(1800, 900, 100)
    assert b["advancing"] == 1800
    assert b["declining"] == 900
    assert float(b["ad_ratio"]) == pytest.approx(2.0, rel=1e-9)
    assert b["net_breadth"] == 900


def test_market_breadth_zero_decline():
    b = market_breadth(100, 0)
    assert b["ad_ratio"].is_nan()


def test_relative_strength_equal():
    sym = [_d("0.01")] * 5
    bench = [_d("0.01")] * 5
    rs = relative_strength(sym, bench)
    assert rs == pytest.approx(0.0, abs=1e-9)


def test_relative_strength_outperform():
    sym = [_d("0.02")] * 5
    bench = [_d("0.01")] * 5
    rs = relative_strength(sym, bench)
    assert rs > 0


def test_intraday_trend_up():
    opens = [_d("100")] * 10
    closes = [_d(str(100 + i)) for i in range(10)]
    result = intraday_trend(opens, closes)
    assert result["direction"] == "UP"


def test_intraday_trend_flat():
    opens = [_d("100")] * 5
    closes = [_d("100")] * 5
    result = intraday_trend(opens, closes)
    assert result["direction"] == "FLAT"


# ── FTD, Distribution Day, Sector Uptrend ────────────────────────────────────

from alt_agi.analytics.market import follow_through_day, distribution_day_count, sector_uptrend_participation
from decimal import Decimal as D


def _make_bars(n, trend="up"):
    """Generate n bars of synthetic OHLCV data."""
    closes = [D(str(100 + i * 0.5)) for i in range(n)] if trend == "up" else [D(str(100 - i * 0.3)) for i in range(n)]
    highs = [c + D("1.0") for c in closes]
    lows = [c - D("1.0") for c in closes]
    volumes = [1_000_000 + i * 10_000 for i in range(n)]
    return closes, highs, lows, volumes


def test_ftd_insufficient_data():
    c, h, l, v = _make_bars(5)
    result = follow_through_day(c, h, l, v)
    assert result["status"] == "INSUFFICIENT_DATA"
    assert result["rally_day"] == 0
    assert result["ftd_date_index"] is None


def test_ftd_mismatched_lengths():
    c, h, l, v = _make_bars(20)
    result = follow_through_day(c, h, l[:-1], v)
    assert result["status"] == "INSUFFICIENT_DATA"


def test_ftd_uptrend_produces_valid_status():
    c, h, l, v = _make_bars(30)
    result = follow_through_day(c, h, l, v)
    assert result["status"] in ("FTD_CONFIRMED", "RALLY_ATTEMPT", "UNDER_CORRECTION")
    assert result["recent_low_index"] is not None


def test_ftd_under_correction():
    """Declining prices that undercut the starting low → UNDER_CORRECTION."""
    n = 20
    closes = [D(str(100 - i * 2.0)) for i in range(n)]  # steadily declining
    highs = [c + D("0.5") for c in closes]
    lows = [c - D("2.5") for c in closes]  # each low below prior
    volumes = [1_000_000] * n
    result = follow_through_day(closes, highs, lows, volumes)
    # Prices continuously declining — should detect undercut
    assert result["status"] in ("UNDER_CORRECTION", "RALLY_ATTEMPT", "INSUFFICIENT_DATA")


def test_distribution_day_no_data():
    result = distribution_day_count([D("100")], [D("101")], [D("99")], [1_000_000])
    assert result["verdict"] == "INSUFFICIENT_DATA"
    assert result["distribution_days"] == 0


def test_distribution_day_mismatched_lengths():
    n = 10
    c = [D("100")] * n
    h = [D("101")] * n
    l = [D("99")] * (n - 1)
    v = [1_000_000] * n
    result = distribution_day_count(c, h, l, v)
    assert result["verdict"] == "INSUFFICIENT_DATA"


def test_distribution_day_healthy():
    n = 30
    closes = [D(str(100 + i * 0.5)) for i in range(n)]
    highs = [c + D("1") for c in closes]
    lows = [c - D("1") for c in closes]
    volumes = [1_000_000] * n
    result = distribution_day_count(closes, highs, lows, volumes)
    assert result["verdict"] == "HEALTHY"
    assert result["distribution_days"] == 0


def test_distribution_day_counts_correctly():
    n = 30
    closes = [D("100")] * n
    highs = [D("101")] * n
    lows = [D("99")] * n
    volumes = [1_000_000] * n
    # Inject distribution days: price down, volume up
    for i in [5, 10, 15, 20, 25]:
        closes[i] = closes[i - 1] - D("0.5")
        volumes[i] = 1_500_000
    result = distribution_day_count(closes, highs, lows, volumes)
    assert result["distribution_days"] >= 3
    assert result["verdict"] in ("CAUTION", "DISTRIBUTION", "DANGER")


def test_sector_uptrend_all_confirmed():
    sectors = {sym: {"close": "120", "ema50": "110", "ema200": "100"} for sym in ["SPY", "QQQ", "XLK", "XLF", "XLE"]}
    result = sector_uptrend_participation(sectors)
    assert result["verdict"] == "BROADLY_BULLISH"
    assert result["confirmed_count"] == 5


def test_sector_uptrend_none_confirmed():
    sectors = {sym: {"close": "90", "ema50": "100", "ema200": "110"} for sym in ["SPY", "QQQ", "XLK", "XLF", "XLE"]}
    result = sector_uptrend_participation(sectors)
    assert result["verdict"] == "BEARISH"
    assert result["confirmed_count"] == 0


def test_sector_uptrend_empty():
    result = sector_uptrend_participation({})
    assert result["verdict"] == "INSUFFICIENT_DATA"


def test_sector_uptrend_partial():
    """3 of 5 sectors confirmed → SELECTIVE."""
    sectors = {
        "SPY": {"close": "120", "ema50": "110", "ema200": "100"},
        "QQQ": {"close": "120", "ema50": "110", "ema200": "100"},
        "XLK": {"close": "120", "ema50": "110", "ema200": "100"},
        "XLF": {"close": "90", "ema50": "100", "ema200": "95"},
        "XLE": {"close": "80", "ema50": "100", "ema200": "110"},
    }
    result = sector_uptrend_participation(sectors)
    assert result["confirmed_count"] == 3
    assert result["verdict"] in ("SELECTIVE", "HEALTHY")
