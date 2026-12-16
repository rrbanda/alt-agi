"""Unit tests for execution analytics — market impact model and existing functions."""
from decimal import Decimal

import pytest

from alt_agi.analytics.execution import market_impact_estimate_bps, slippage_bps, fill_ratio


# ── market_impact_estimate_bps ────────────────────────────────────────────────

class TestMarketImpactEstimate:
    def test_zero_participation_returns_zero(self):
        result = market_impact_estimate_bps(0.0, 0.02)
        assert result == Decimal("0")

    def test_typical_orb_entry(self):
        # 0.5% ADV participation, 2% daily vol, k=0.5
        # expected: 0.5 * 0.02 * sqrt(0.005) * 10000 = 0.5 * 0.02 * 0.07071 * 10000 ≈ 7.07 bps
        result = market_impact_estimate_bps(0.005, 0.02, k=0.5)
        assert isinstance(result, Decimal)
        assert 6.0 < float(result) < 9.0

    def test_higher_participation_increases_impact(self):
        low = market_impact_estimate_bps(0.001, 0.02)
        high = market_impact_estimate_bps(0.01, 0.02)
        assert high > low

    def test_higher_volatility_increases_impact(self):
        low_vol = market_impact_estimate_bps(0.005, 0.01)
        high_vol = market_impact_estimate_bps(0.005, 0.03)
        assert high_vol > low_vol

    def test_custom_k_scales_linearly(self):
        base = market_impact_estimate_bps(0.005, 0.02, k=0.5)
        doubled = market_impact_estimate_bps(0.005, 0.02, k=1.0)
        assert abs(float(doubled) - 2 * float(base)) < 0.01

    def test_negative_participation_raises(self):
        with pytest.raises(ValueError, match="non-negative"):
            market_impact_estimate_bps(-0.001, 0.02)

    def test_zero_volatility_raises(self):
        with pytest.raises(ValueError, match="positive"):
            market_impact_estimate_bps(0.005, 0.0)

    def test_negative_volatility_raises(self):
        with pytest.raises(ValueError, match="positive"):
            market_impact_estimate_bps(0.005, -0.01)

    def test_thin_stock_high_participation(self):
        # 2% ADV on a thin stock — should be substantial impact
        result = market_impact_estimate_bps(0.02, 0.025)
        assert float(result) > 15.0  # meaningful cost signal

    def test_result_is_decimal(self):
        result = market_impact_estimate_bps(0.001, 0.015)
        assert isinstance(result, Decimal)


# ── _predicted_return_pct ─────────────────────────────────────────────────────

class TestPredictedReturnPct:
    def setup_method(self):
        from alt_agi.pipeline.deterministic import _predicted_return_pct
        self.f = _predicted_return_pct

    def test_returns_none_when_atr_missing(self):
        assert self.f(None, 100.0, "BULLISH", "TRENDING", 0.0) is None

    def test_returns_none_when_or_open_zero(self):
        assert self.f(2.0, 0.0, "BULLISH", "TRENDING", 0.0) is None

    def test_bullish_trending_higher_than_bearish_ranging(self):
        bull = self.f(2.0, 100.0, "BULLISH", "TRENDING", 0.0)
        bear = self.f(2.0, 100.0, "BEARISH", "RANGING", 0.0)
        assert bull is not None and bear is not None
        assert bull > bear

    def test_catalyst_boost_increases_predicted_return(self):
        no_cat = self.f(2.0, 100.0, "BULLISH", "TRENDING", 0.0)
        with_cat = self.f(2.0, 100.0, "BULLISH", "TRENDING", 0.25)
        assert with_cat > no_cat

    def test_catalyst_boost_capped(self):
        # Even extreme catalyst boost should not produce infinite values
        result = self.f(2.0, 100.0, "BULLISH", "TRENDING", 10.0)
        assert result is not None
        assert result < 100.0  # sanity cap

    def test_atr_pct_scales_with_stock_price(self):
        # Same ATR, different stock price → different expected return pct
        cheap = self.f(2.0, 20.0, "NEUTRAL", "RANGING", 0.0)   # 10% ATR
        expensive = self.f(2.0, 200.0, "NEUTRAL", "RANGING", 0.0)  # 1% ATR
        assert cheap is not None and expensive is not None
        assert cheap > expensive


# ── _risk_estimate_pct ────────────────────────────────────────────────────────

class TestRiskEstimatePct:
    def setup_method(self):
        from alt_agi.pipeline.deterministic import _risk_estimate_pct
        self.f = _risk_estimate_pct

    def test_returns_none_when_or_open_zero(self):
        assert self.f(2.0, 0.0, 95.0, "NORMAL") is None

    def test_uses_or_low_when_available(self):
        # or_open=100, or_low=98 → stop distance 2%
        result = self.f(1.0, 100.0, 98.0, "NORMAL")
        assert result is not None
        assert abs(result - 2.0) < 0.01

    def test_falls_back_to_atr_when_no_or_low(self):
        result = self.f(2.0, 100.0, None, "NORMAL")
        assert result is not None
        assert result > 0

    def test_high_volatility_gives_wider_stop(self):
        high = self.f(2.0, 100.0, None, "HIGH")
        low = self.f(2.0, 100.0, None, "LOW")
        assert high > low

    def test_or_low_takes_priority_over_atr(self):
        # or_low = 97 → 3% stop regardless of ATR
        result_atr = self.f(5.0, 100.0, None, "NORMAL")     # ATR-based
        result_low = self.f(5.0, 100.0, 97.0, "NORMAL")    # OR-low based: 3%
        # ATR fallback gives 5% * 0.35 = 1.75%, OR-low gives 3%
        assert result_low is not None
        assert abs(result_low - 3.0) < 0.01


# ── _tail_scenarios ───────────────────────────────────────────────────────────

class TestTailScenarios:
    def setup_method(self):
        from alt_agi.pipeline.deterministic import _tail_scenarios
        self.f = _tail_scenarios

    def test_low_vix_no_scenarios(self):
        scenarios = self.f(15.0, 0.12)
        assert len(scenarios) == 0

    def test_high_vix_triggers_elevated_tail_risk(self):
        scenarios = self.f(35.0, 0.12)
        types = [s["scenario"] for s in scenarios]
        assert "elevated_tail_risk" in types

    def test_moderate_vix_triggers_moderate_risk(self):
        scenarios = self.f(22.0, 0.10)
        types = [s["scenario"] for s in scenarios]
        assert "moderate_tail_risk" in types

    def test_high_realized_vol_triggers_vol_spike(self):
        scenarios = self.f(15.0, 0.35)
        types = [s["scenario"] for s in scenarios]
        assert "vol_spike_continuation" in types

    def test_both_conditions_produce_multiple_scenarios(self):
        scenarios = self.f(32.0, 0.35)
        assert len(scenarios) >= 2

    def test_prob_estimate_bounded(self):
        for vix in [25, 35, 45, 60]:
            scenarios = self.f(float(vix), 0.40)
            for s in scenarios:
                assert 0.0 < s["prob_estimate"] <= 1.0

    def test_none_inputs_return_empty(self):
        assert self.f(None, None) == []

    def test_scenario_has_required_fields(self):
        scenarios = self.f(35.0, 0.35)
        for s in scenarios:
            assert "scenario" in s
            assert "trigger" in s
            assert "prob_estimate" in s
            assert "description" in s


# ── per-order rows (ExecutionAnalysis.orders) ─────────────────────────────────

def test_per_order_metrics_values_and_missing_data():
    from alt_agi.analytics.execution import execution_quality_stats, per_order_metrics

    rows = per_order_metrics([
        {"order_id": "s1", "symbol": "AAPL", "side": "sell", "status": "canceled",
         "requested_qty": "0", "filled_qty": "0", "reference_price": "200", "fill_price": "199"},
        {"order_id": "s2", "symbol": "MSFT", "side": "sell", "status": "filled",
         "requested_qty": "10", "filled_qty": "10", "reference_price": "400", "fill_price": "399.6",
         "submitted_at": "2026-12-16T14:45:00", "filled_at": "2026-12-16T14:45:03"},  # naive
        {"order_id": "s3", "symbol": "META", "side": "buy", "status": "accepted",
         "requested_qty": "5", "filled_qty": "0"},
    ])
    a, m, x = rows
    assert a["outcome"] == "CANCELLED" and a["fill_ratio"] is None and a["slippage_bps"] is None
    assert m["outcome"] == "FILLED" and m["slippage_bps"] == Decimal("10")   # sell below ref = adverse
    assert m["latency_seconds"] is None                                      # naive timestamps rejected
    assert x["outcome"] == "OPEN" and x["fill_ratio"] == Decimal("0")
    stats = execution_quality_stats(rows)
    assert stats == {"max_adverse_slippage_bps": Decimal("10"),
                     "mean_latency_seconds": None, "max_latency_seconds": None}
