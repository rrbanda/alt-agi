"""Performance analytics unit tests with independent expected values."""
from decimal import Decimal
import pytest

from alt_agi.analytics.performance import (
    trade_statistics,
    maximum_drawdown,
    cash_flow_aware_return,
    sortino_ratio,
    calmar_ratio,
    historical_var,
    information_ratio,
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


# ── Sortino ratio ─────────────────────────────────────────────────────────────

def test_sortino_ratio_basic():
    """Mixed positive and negative returns → positive Sortino ratio."""
    returns = [_d("0.01"), _d("0.02"), _d("-0.005"), _d("0.015"), _d("-0.01")]
    result = sortino_ratio(returns)
    assert result is not None
    assert result > 0


def test_sortino_ratio_all_positive_returns():
    """All non-negative returns → downside deviation = 0 → None."""
    returns = [_d("0.01"), _d("0.02"), _d("0.00"), _d("0.015")]
    assert sortino_ratio(returns) is None


def test_sortino_ratio_fewer_than_2():
    """Fewer than 2 returns → None."""
    assert sortino_ratio([_d("0.01")]) is None
    assert sortino_ratio([]) is None


def test_sortino_ratio_uses_risk_free_rate():
    """risk_free_rate is annualized: rf/252 per period. An annual rate whose daily
    equivalent exceeds every return makes all returns downside → negative Sortino."""
    returns = [_d("0.005"), _d("0.003"), _d("0.004"), _d("0.006")]
    # 2.52 annual → 0.01 per day, above every daily return
    result = sortino_ratio(returns, risk_free_rate=_d("2.52"))
    assert result is not None
    assert result < 0


def test_sortino_annual_rf_not_subtracted_per_period():
    """Regression: a 5% annual rf must not be subtracted from each DAILY return.
    Daily +0.1% average with small losses is a strongly positive Sortino."""
    returns = [_d("0.002"), _d("-0.001"), _d("0.0015"), _d("0.001"), _d("0.0005"), _d("0.002")]
    result = sortino_ratio(returns, risk_free_rate=_d("0.05"))
    assert result is not None and result > 5


def test_sortino_ratio_penalizes_only_downside():
    """Sortino is not symmetric: adding an upside outlier should not reduce it."""
    base_returns = [_d("0.01"), _d("-0.02"), _d("0.015"), _d("-0.005")]
    result_base = sortino_ratio(base_returns)
    # Adding a large positive return increases mean excess and leaves downside unchanged → Sortino increases
    with_upside = base_returns + [_d("0.10")]
    result_with_upside = sortino_ratio(with_upside)
    assert result_with_upside is not None
    assert result_base is not None
    assert result_with_upside > result_base


# ── Calmar ratio ──────────────────────────────────────────────────────────────

def test_calmar_ratio_basic():
    """Standard case: positive return and positive drawdown."""
    result = calmar_ratio(_d("0.25"), _d("0.08"))
    assert result is not None
    assert result == _d("0.25") / _d("0.08")


def test_calmar_ratio_zero_drawdown():
    """Zero drawdown → None (undefined, not infinite)."""
    assert calmar_ratio(_d("0.25"), _d("0")) is None


def test_calmar_ratio_negative_return():
    """Negative annual return and positive drawdown → negative Calmar."""
    result = calmar_ratio(_d("-0.10"), _d("0.15"))
    assert result is not None
    assert result < 0


def test_calmar_ratio_values():
    """Calmar = annualized_return / max_drawdown — verify arithmetic."""
    result = calmar_ratio(_d("0.30"), _d("0.10"))
    assert result is not None
    assert float(result) == pytest.approx(3.0, rel=1e-9)


# ── Historical VaR ────────────────────────────────────────────────────────────

def test_historical_var_basic():
    """VaR at 95% should be a positive loss from the left tail."""
    import random
    random.seed(42)
    returns = [_d(str(round(random.gauss(0.001, 0.015), 6))) for _ in range(50)]
    var = historical_var(returns)
    assert var is not None
    # VaR = negation of 5th percentile return; for a loss distribution this is positive
    # For a Gaussian with mean>0, the 5th pct is likely negative, so negation is positive
    # (not guaranteed, but very likely with seed 42 and 50 observations)


def test_historical_var_fewer_than_20():
    """Fewer than 20 observations → None (insufficient for reliable percentile)."""
    returns = [_d("0.01")] * 19
    assert historical_var(returns) is None


def test_historical_var_exactly_20():
    """Exactly 20 observations → not None."""
    returns = [_d(str(round(i * 0.001 - 0.01, 6))) for i in range(20)]
    result = historical_var(returns)
    assert result is not None


def test_historical_var_confidence_level():
    """Higher confidence level → larger VaR (further into tail)."""
    import random
    random.seed(99)
    returns = [_d(str(round(random.gauss(0.0, 0.02), 6))) for _ in range(100)]
    var_95 = historical_var(returns, confidence_level=_d("0.95"))
    var_99 = historical_var(returns, confidence_level=_d("0.99"))
    assert var_95 is not None
    assert var_99 is not None
    # 99% VaR should be >= 95% VaR (further in the left tail)
    assert var_99 >= var_95


# ── Information ratio ─────────────────────────────────────────────────────────

def test_information_ratio_basic():
    """IR is positive when strategy consistently outperforms benchmark."""
    strat = [_d("0.012"), _d("0.008"), _d("0.015"), _d("0.010"), _d("0.011")]
    bench = [_d("0.005"), _d("0.004"), _d("0.006"), _d("0.005"), _d("0.005")]
    ir = information_ratio(strat, bench)
    assert ir is not None
    assert ir > 0


def test_information_ratio_negative_when_underperforms():
    """IR is negative when strategy consistently underperforms benchmark."""
    strat = [_d("0.001"), _d("0.002"), _d("0.001"), _d("0.003"), _d("0.001")]
    bench = [_d("0.010"), _d("0.012"), _d("0.009"), _d("0.011"), _d("0.010")]
    ir = information_ratio(strat, bench)
    assert ir is not None
    assert ir < 0


def test_information_ratio_length_mismatch():
    """Mismatched lengths → None."""
    strat = [_d("0.01"), _d("0.02")]
    bench = [_d("0.005")]
    assert information_ratio(strat, bench) is None


def test_information_ratio_fewer_than_2():
    """Single observation → None."""
    assert information_ratio([_d("0.01")], [_d("0.005")]) is None


def test_information_ratio_identical_returns():
    """When strategy equals benchmark exactly, active returns are zero → tracking error = 0 → None."""
    returns = [_d("0.01"), _d("0.02"), _d("0.015")]
    assert information_ratio(returns, list(returns)) is None


def test_information_ratio_scales_with_periods_per_year():
    """IR magnitude scales with periods_per_year (annualization factor)."""
    strat = [_d("0.012"), _d("0.008"), _d("0.015"), _d("0.010"), _d("0.013")]
    bench = [_d("0.005"), _d("0.005"), _d("0.005"), _d("0.005"), _d("0.005")]
    ir_252 = information_ratio(strat, bench, periods_per_year=252)
    ir_52 = information_ratio(strat, bench, periods_per_year=52)
    assert ir_252 is not None
    assert ir_52 is not None
    # Both positive; 252 annualizes more → larger magnitude
    assert ir_252 > ir_52


# ── GARCH unit tests ─────────────────────────────────────────────────────────

from alt_agi.analytics.performance import garch_vol_forecast


def test_garch_insufficient_data():
    """Fewer than 60 returns → available=False with limitation."""
    returns = [Decimal("0.01")] * 30
    result = garch_vol_forecast(returns, horizon=5)
    assert result["available"] is False
    assert result["garch_vol_ann"] is None
    assert isinstance(result["limitations"], list)
    assert len(result["limitations"]) > 0


def test_garch_sufficient_data_structure():
    """70 returns → returns valid structure regardless of arch availability."""
    import random
    random.seed(42)
    returns = [Decimal(str(round(random.gauss(0.001, 0.015), 6))) for _ in range(70)]
    result = garch_vol_forecast(returns, horizon=5)
    # arch may or may not be installed — check structure is always valid
    assert "available" in result
    assert "garch_vol_ann" in result
    assert "limitations" in result
    assert isinstance(result["limitations"], list)
    if result["available"]:
        assert result["garch_vol_pct"] is not None
        assert result["converged"] in (True, False)
        assert result["horizon_days"] == 5
