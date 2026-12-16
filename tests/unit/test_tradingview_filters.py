"""TradingView scan: every filter must reach the API (Query.where() replaces, not appends),
and the gap basis must match the session phase."""
from datetime import datetime, timezone
from unittest.mock import patch

import pandas as pd
import pytest

from alt_agi.adapters.tradingview_screener import (
    _run_scan_sync,
    clean_scan_rows,
    current_session_phase,
    scan_filters_look_broken,
)


def _capture(phase, **kw):
    captured = {}

    def fake(self, **_kw):
        captured["filter"] = list(self.query.get("filter", []))
        captured["sort"] = self.query.get("sort")
        return 0, pd.DataFrame()

    with patch("tradingview_screener.Query.get_scanner_data", fake):
        result = _run_scan_sync(
            min_gap_pct=1.5, min_rvol=1.0, min_price=5.0, min_volume=300_000,
            limit=200, exchanges=["NASDAQ", "NYSE", "AMEX"], phase=phase, **kw,
        )
    return result, captured


def test_premarket_phase_filters_on_todays_premarket_move():
    result, cap = _capture("premarket")
    assert result["available"] is True and result["gap_basis"] == "premarket_change"
    fields = {f["left"] for f in cap["filter"]}
    assert fields == {
        "exchange", "type", "is_primary", "close", "average_volume_10d_calc",
        "premarket_change", "premarket_volume",
    }
    # Prior-session columns must not drive premarket selection
    assert "gap" not in fields and "relative_volume_10d_calc" not in fields
    assert cap["sort"]["sortBy"] == "premarket_change"
    close_f = next(f for f in cap["filter"] if f["left"] == "close")
    assert close_f["operation"] == "egreater" and close_f["right"] == 5.0


def test_regular_phase_filters_on_open_gap_and_rvol():
    result, cap = _capture("regular")
    fields = {f["left"] for f in cap["filter"]}
    assert fields == {
        "exchange", "type", "is_primary", "close", "average_volume_10d_calc",
        "gap", "relative_volume_10d_calc",
    }
    assert cap["sort"]["sortBy"] == "gap"


def test_premarket_rows_report_today_gap_and_hide_stale_rvol():
    df = pd.DataFrame([{
        "ticker": "NASDAQ:XENE", "name": "XENE", "close": 42.33, "open": 41.0, "gap": 0.55,
        "change": 2.0, "relative_volume_10d_calc": 0.8, "volume": 900000,
        "average_volume_10d_calc": 1184414, "market_cap_basic": 3e9, "EMA20": 40, "EMA50": 39,
        "RSI": 55, "ATR": 1.6, "premarket_close": 52.77, "premarket_change": 24.68,
        "premarket_gap": 8.9, "premarket_volume": 593717,
    }])
    with patch("tradingview_screener.Query.get_scanner_data", lambda self, **k: (1, df)):
        r = _run_scan_sync(1.5, 1.0, 5.0, 300_000, 10, ["NASDAQ"], phase="premarket")
    row = r["results"][0]
    assert row["gap_pct"] == pytest.approx(24.68)
    assert row["prior_session_gap_pct"] == pytest.approx(0.55)
    assert row["relative_volume"] is None          # prior-session RVOL must not gate today
    assert row["prior_session_relative_volume"] == pytest.approx(0.8)


@pytest.mark.parametrize("utc,expected", [
    ("2026-12-16T13:20:00+00:00", "premarket"),   # 08:20 EST
    ("2026-12-16T14:29:59+00:00", "premarket"),   # 09:29:59 EST
    ("2026-12-16T14:30:00+00:00", "regular"),     # 09:30 EST
    ("2026-07-16T13:29:00+00:00", "premarket"),   # 09:29 EDT
    ("2026-07-16T13:31:00+00:00", "regular"),     # 09:31 EDT
])
def test_session_phase_is_eastern_time_and_dst_aware(utc, expected):
    assert current_session_phase(datetime.fromisoformat(utc)) == expected


def test_clean_scan_rows_drops_only_invalid_rows():
    rows = [
        {"symbol": "OK", "close": 20.0, "gap_pct": 450.0},   # huge gap is allowed
        {"symbol": "PENNY", "close": 0.0001, "gap_pct": 9900.0},
        {"symbol": "NOGAP", "close": 30.0, "gap_pct": None},
        {"symbol": None, "close": 30.0, "gap_pct": 3.0},
    ]
    kept, dropped = clean_scan_rows(rows, min_price=5.0)
    assert [r["symbol"] for r in kept] == ["OK"]
    assert dropped == {"no_symbol": 1, "no_gap": 1, "below_min_price": 1}


def test_broken_filter_detection():
    junk = [{"close": 0.001}] * 6 + [{"close": 50.0}] * 4
    assert scan_filters_look_broken(junk, min_price=5.0) is True
    assert scan_filters_look_broken([{"close": 50.0}, {"close": 3.0}], min_price=5.0) is False
    assert scan_filters_look_broken([], min_price=5.0) is False
