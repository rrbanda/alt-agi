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
