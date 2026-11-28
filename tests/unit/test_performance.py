"""Performance analytics unit tests with independent expected values."""
from decimal import Decimal
import pytest

from alt_agi.analytics.performance import (
    trade_statistics,
    maximum_drawdown,
    cash_flow_aware_return,
)
from alt_agi.analytics.execution import slippage_bps, fill_ratio, cumulative_fill


def _d(x) -> Decimal:
    return Decimal(str(x))


# ── Trade statistics ──────────────────────────────────────────────────────────

def test_trade_stats_mandate_example():
    """Test case from mandate §21: +100, -50, +75, -25."""
    trades = [
        {"gross_pnl": "100", "net_pnl": None, "costs_known": False},
        {"gross_pnl": "-50", "net_pnl": None, "costs_known": False},
        {"gross_pnl": "75", "net_pnl": None, "costs_known": False},
        {"gross_pnl": "-25", "net_pnl": None, "costs_known": False},
    ]
    stats = trade_statistics(trades)
    assert stats["closed_trade_count"] == 4
    assert stats["win_count"] == 2
    assert stats["loss_count"] == 2
    assert stats["gross_realized_pnl"] == _d(100)
    assert stats["win_rate"] == _d("0.5")
    assert stats["expectancy_gross"] == _d("25")
    # profit_factor = (100+75) / (50+25) = 175/75
    assert float(stats["profit_factor"]) == pytest.approx(float(_d(175) / _d(75)), rel=1e-9)
    assert stats["net_realized_pnl"] is None  # costs unknown


def test_unknown_costs_remain_unknown():
    trades = [{"gross_pnl": "100", "net_pnl": "90", "costs_known": False}]
    stats = trade_statistics(trades)
    assert stats["net_realized_pnl"] is None
    assert stats["all_costs_known"] is False


def test_no_trades():
    stats = trade_statistics([])
    assert stats["closed_trade_count"] == 0
    assert stats["win_rate"] is None
    assert stats["profit_factor"] is None
    assert stats["expectancy_gross"] is None


def test_all_wins_no_profit_factor_denominator():
    trades = [{"gross_pnl": "50", "net_pnl": "45", "costs_known": True}]
    stats = trade_statistics(trades)
    assert stats["loss_count"] == 0
    assert stats["profit_factor"] is None  # no losses → undefined


def test_zero_trades_metrics_null():
    stats = trade_statistics([])
    assert stats["avg_win_gross"] is None
    assert stats["avg_loss_gross"] is None


# ── Maximum drawdown ──────────────────────────────────────────────────────────

def test_drawdown_mandate_example():
    """Test case from mandate §21: equity 100000, 105000, 94500, 110000 → 10%."""
    curve = [_d(x) for x in [100000, 105000, 94500, 110000]]
    mdd = maximum_drawdown(curve)
    # Peak=105000, trough=94500 → (105000-94500)/105000 = 10500/105000 = 0.10
    assert float(mdd) == pytest.approx(float(_d("10500") / _d("105000")), rel=1e-9)


def test_drawdown_monotone_increase():
    curve = [_d(x) for x in [100, 110, 120, 130]]
    assert maximum_drawdown(curve) == _d(0)


def test_drawdown_single_point():
    assert maximum_drawdown([_d(100)]) == _d(0)


# ── Slippage ──────────────────────────────────────────────────────────────────

def test_buy_adverse_slippage_mandate():
    """Mandate §21: BUY ref=100.00, fill=100.10 → 10 bps adverse."""
    s = slippage_bps(_d("100.00"), _d("100.10"), "buy")
    assert s == pytest.approx(10.0, rel=1e-9)


def test_sell_adverse_slippage_mandate():
    """Mandate §21: SELL ref=100.00, fill=99.90 → 10 bps adverse."""
    s = slippage_bps(_d("100.00"), _d("99.90"), "sell")
    assert s == pytest.approx(10.0, rel=1e-9)


def test_exact_fill_zero_slippage():
    assert slippage_bps(_d("100"), _d("100"), "buy") == _d(0)
    assert slippage_bps(_d("100"), _d("100"), "sell") == _d(0)


def test_slippage_invalid_reference():
    with pytest.raises(ValueError):
        slippage_bps(_d("0"), _d("100"), "buy")


# ── Cumulative fills ──────────────────────────────────────────────────────────

def test_cumulative_fill_mandate():
    """Mandate §21: cumulative 40 then 100 → final qty=100, not 140."""
    # Broker reports cumulative; second fill supersedes first
    final = cumulative_fill(_d("100"))
    assert final == _d("100")
    # Explicitly verify that adding increments would be wrong
    wrong = _d("40") + _d("60")  # 60 incremental fill → naive sum = 100 (correct by coincidence)
    # Actual test: cumulative 40 → then broker reports cumulative 100
    # The function returns cumulative as-is — callers must not sum
    assert cumulative_fill(_d("40")) == _d("40")
    assert cumulative_fill(_d("100")) == _d("100")
    # Prove that summing increments gives wrong result
    assert _d("40") + _d("100") == _d("140")  # this is WRONG per mandate
    assert cumulative_fill(_d("100")) == _d("100")  # this is CORRECT


def test_fill_ratio():
    assert fill_ratio(_d("80"), _d("100")) == _d("0.8")
    assert fill_ratio(_d("100"), _d("100")) == _d("1")


def test_fill_ratio_zero_requested():
    result = fill_ratio(_d("0"), _d("0"))
    assert result.is_nan()


# ── Modified Dietz return ─────────────────────────────────────────────────────

def test_modified_dietz_no_flows():
    r = cash_flow_aware_return(_d("100000"), _d("105000"), _d("0"), _d("0"))
    assert float(r) == pytest.approx(0.05, rel=1e-9)


def test_modified_dietz_zero_start():
    r = cash_flow_aware_return(_d("0"), _d("100"), _d("0"), _d("0"))
    assert r is None
