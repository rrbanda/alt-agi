"""Pure compute steps of the split pipeline skills (alt_agi.pipeline.skills)."""
from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import patch

import pytest

from alt_agi.pipeline import deterministic
from alt_agi.pipeline.skills import eligibility, halts, premarket, ranking_features, regime


def test_facade_reexports_the_skill_functions():
    assert deterministic._classify_regime is regime.classify_regime
    assert halts.halt_lifts() is halts.halt_lifts()  # one tracker per runtime
    assert deterministic.HALT_LIFT_CONFIRM_SLOTS == halts.HALT_LIFT_CONFIRM_SLOTS


@pytest.mark.parametrize("inputs,analytics,expected", [
    ({}, {}, ("UNKNOWN", "UNKNOWN", "UNKNOWN")),
    ({"spy_above_sma_200": True, "spy_above_sma_50": True, "spy_adx_14": "25", "vix_latest_close": "30"},
     {"spy_realized_vol_annualized": "0.10"}, ("BULLISH", "TRENDING", "HIGH")),
    ({"spy_above_sma_200": True, "spy_above_sma_50": False, "spy_adx_14": "bad"},
     {"spy_realized_vol_annualized": "0.30"}, ("NEUTRAL", "UNKNOWN", "HIGH")),
    ({"spy_above_sma_200": False, "spy_adx_14": "12"},
     {"opening_gap": "-0.01", "breadth": {"ad_ratio": "0.2"}, "spy_realized_vol_annualized": "0.2"},
     ("BEARISH", "RANGING", "NORMAL")),
])
def test_classify_regime(inputs, analytics, expected):
    assert regime.classify_regime(analytics, inputs) == expected


def test_catalyst_signals_and_conflicts():
    rec = {"typed_output": {"catalysts": [
        {"symbol": "A", "status": "CONFIRMED", "catalyst_type": "EARNINGS_SURPRISE", "evidence_ids": ["e1"]},
        {"symbol": "B", "status": "CONFLICTING", "catalyst_type": "OFFERING", "catalyst_confidence": 0.5},
        {"symbol": "C", "status": "UNVERIFIED", "catalyst_type": "NONE", "evidence_ids": ["e3"]},
        {"symbol": "D", "status": "NONE_FOUND"}]}}
    boosts, types, ev = ranking_features.catalyst_signals(rec)
    assert boosts == {"A": 0.25, "B": -0.10, "C": 0.05}
    assert types == {"A": "EARNINGS_SURPRISE", "B": "OFFERING", "C": "NONE", "D": "NONE"}
    assert ev == {"A": ["e1"], "C": ["e3"]}
    assert ranking_features.conflicting_symbols(rec) == ["B"]
    assert ranking_features.catalyst_signals(None) == ({}, {}, {})
    assert ranking_features.regime_features({"typed_output": "not json"}) == ("NEUTRAL", "UNKNOWN", "NORMAL")


def test_halt_lift_tracker_keeps_only_the_current_session():
    t = halts.HaltLiftTracker()
    t.for_session("2026-12-15")["X"] = 1
    pending = t.for_session("2026-12-16")
    assert t.pending == {"2026-12-16": {}} and pending is t.pending["2026-12-16"]


def test_halt_changes_debounces_lifts_and_carry_forward():
    now = datetime(2026, 12, 16, 15, 0, tzinfo=UTC)
    prev = {"H": {"symbol": "H", "halt_status": "HALTED", "eligible": False},
            "N": {"symbol": "N", "halt_status": "NOT_HALTED", "eligible": True}}
    status = {"H": "RESUMED_TODAY", "N": "HALTED"}
    pending: dict[str, int] = {}
    with patch("alt_agi.adapters.nasdaq_public.halt_status", side_effect=lambda feed, s, at: {"status": status[s]}):
        first = halts.halt_changes(prev, [], now, pending)
        assert first.changed == {"N": ("NOT_HALTED", "HALTED")} and pending == {"H": 1}   # new halt at once
        second = halts.halt_changes(prev, [], now, pending)
        assert second.changed["H"] == ("HALTED", "RESUMED_TODAY")                          # lift confirmed
    typed = {"symbols": [{"symbol": "H", "halt_status": "RESUMED_TODAY", "eligible": True},
                         {"symbol": "N", "halt_status": "HALTED", "eligible": False}]}
    kept = halts.carry_forward_halts(typed, prev, first.changed)   # H's lift not confirmed yet
    assert kept["symbols"][0] is prev["H"] and kept["eligible_count"] == 0 and kept["ineligible_count"] == 2


def test_union_scan_rows_latest_first_one_row_per_symbol():
    late = {"intelligence_id": "s-late", "status": "COMPLETE",
            "typed_output": {"candidates": [{"symbol": "aaa", "close": 2}]}}
    early = {"intelligence_id": "s-early", "status": "COMPLETE", "as_of": "1",
             "typed_output": {"candidates": [{"symbol": "AAA", "close": 1}, {"symbol": "BBB"}]}}
    bad = {"intelligence_id": "s-bad", "status": "INSUFFICIENT_DATA", "typed_output": {"candidates": [{"symbol": "Z"}]}}
    rows = eligibility.union_scan_rows(late, [late, early, bad])
    assert [r["symbol"] for r in rows] == ["aaa", "BBB"] and rows[0]["close"] == 2


def test_scan_candidates():
    lim: list[str] = []
    assert premarket.scan_candidates({"available": False}, premarket.ScanParams(), lim) == []
    assert lim == ["TradingView scan unavailable — alt-backend will use ADV-based universe fallback"]
    rows = [{"symbol": "AAA", "close": 10.0, "gap_pct": 3.0}, {"close": 12.0}]
    with patch("alt_agi.adapters.tradingview_screener.scan_filters_look_broken", return_value=False), \
         patch("alt_agi.adapters.tradingview_screener.clean_scan_rows", return_value=(rows, {"x": 0})):
        out = premarket.scan_candidates({"available": True, "results": rows}, premarket.ScanParams(), [])
    assert [c["symbol"] for c in out] == ["AAA"] and out[0]["rank"] == 1 and out[0]["static_eligible"] is True
    with patch("alt_agi.adapters.tradingview_screener.scan_filters_look_broken", return_value=True), \
         pytest.raises(RuntimeError, match="upstream filters not applied"):
        premarket.scan_candidates({"available": True, "results": rows}, premarket.ScanParams(), [])
