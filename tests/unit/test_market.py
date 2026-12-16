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


def test_ftd_uptrend_without_correction():
    """A steady uptrend has no correction → NO_CORRECTION, not a rally attempt."""
    c, h, l, v = _make_bars(30)
    result = follow_through_day(c, h, l, v)
    assert result["status"] == "NO_CORRECTION"
    assert result["recent_low_index"] is None


def _series(closes, vols=None):
    c = [D(str(x)) for x in closes]
    h = [x + D("0.5") for x in c]
    lo = [x - D("0.5") for x in c]
    v = vols or [1_000_000] * len(c)
    return c, h, lo, v


def test_ftd_under_correction_when_still_making_lows():
    """Decline > 5% with the low on the last bar → UNDER_CORRECTION."""
    closes = [100, 101, 102, 101, 99, 97, 95, 94, 93, 92, 91, 90]
    result = follow_through_day(*_series(closes))
    assert result["status"] == "UNDER_CORRECTION"
    assert result["rally_day"] == 0
    assert result["recent_low_index"] == len(closes) - 1


def test_ftd_confirmed_on_day_4_with_volume():
    """Correction low, Day 1 = first up close, FTD on Day 4: +2% on higher volume."""
    closes = [100, 101, 102, 100, 97, 95, 93, 92,   # correction, low at idx 7
              92.5,                                  # Day 1 (first up close)
              92.8, 92.6,                            # Day 2, 3 (hold the low)
              94.5]                                  # Day 4: +2.05%
    vols = [1_000_000] * 11 + [1_400_000]
    result = follow_through_day(*_series(closes, vols))
    assert result["status"] == "FTD_CONFIRMED"
    assert result["ftd_date_index"] == 11
    assert result["rally_day"] == 4
    assert result["recent_low_index"] == 7
    assert result["price_change_pct"] == "2.05"


def test_ftd_rally_attempt_resets_on_undercut():
    """Undercutting the correction low resets the rally count."""
    closes = [100, 101, 102, 100, 97, 95, 93, 92,
              92.5, 92.8,          # Day 1, 2
              91.0,                # undercut → reset
              91.4, 91.6]          # new Day 1, 2
    result = follow_through_day(*_series(closes))
    assert result["status"] == "RALLY_ATTEMPT"
    assert result["rally_day"] == 2
    assert result["recent_low_index"] == 10


def test_ftd_too_early_day_does_not_count():
    """A big up day on Day 2 is not an FTD (needs Day >= 4)."""
    closes = [100, 101, 102, 100, 97, 95, 93, 92, 92.5, 95.0]
    vols = [1_000_000] * 9 + [2_000_000]
    result = follow_through_day(*_series(closes, vols))
    assert result["status"] == "RALLY_ATTEMPT"
    assert result["rally_day"] == 2


def test_ftd_fails_when_close_below_correction_low():
    closes = [100, 101, 102, 100, 97, 95, 93, 92, 92.5, 92.8, 92.6, 94.5, 91.0]
    vols = [1_000_000] * 11 + [1_400_000, 1_000_000]
    result = follow_through_day(*_series(closes, vols))
    assert result["status"] in ("UNDER_CORRECTION", "RALLY_ATTEMPT")
    assert result["ftd_date_index"] is None


def test_distribution_day_expires_after_5pct_rally():
    """IBD: a distribution day drops off once the index closes >=5% above it."""
    # idx1: down 1% on higher volume (distribution), then rally > 5%
    closes = [D("100"), D("99"), D("101"), D("103"), D("104.5")]
    highs = [x + D("1") for x in closes]
    lows = [x - D("1") for x in closes]
    vols = [1_000_000, 1_500_000, 1_000_000, 1_000_000, 1_000_000]
    assert distribution_day_count(closes, highs, lows, vols)["distribution_days"] == 0
    closes2 = closes[:4]  # only +4% since → still counts
    assert distribution_day_count(closes2, highs[:4], lows[:4], vols[:4])["distribution_days"] == 1


def test_five_distribution_days_is_distribution_verdict():
    closes, vols = [D("100")], [1_000_000]
    for i in range(5):   # five -0.5% days on rising volume, separated by flat days
        closes.append(closes[-1] * D("0.995")); vols.append(vols[-1] + 100_000)
        closes.append(closes[-1]); vols.append(vols[-1] - 50_000)
    highs = [x + D("1") for x in closes]
    lows = [x - D("1") for x in closes]
    res = distribution_day_count(closes, highs, lows, vols)
    assert res["distribution_days"] == 5
    assert res["verdict"] == "DISTRIBUTION"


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
