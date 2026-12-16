"""EligibilityAssessment — halts feed, split calendar, yfinance actions, builder."""
from __future__ import annotations

from datetime import date, datetime, timezone

import pandas as pd
import pytest

from alt_agi.adapters import nasdaq_public as nq
from alt_agi.adapters.yahoo_events import actions_from_frame, timing_from_timestamp
from alt_agi.contracts.core import EligibilityAssessment
from alt_agi.market_calendar import ET
from alt_agi.pipeline.event_risk import build_eligibility, liquidity_tier, trading_day_offset
from tests.fixtures.event_payloads import RETRIEVED, fixture_providers, load_json, text

NOW = datetime(2026, 12, 16, 15, 40, tzinfo=timezone.utc)    # 10:40 ET
HALTS = nq.parse_halts(text("nasdaqtrader_tradehalts.xml"))


def test_parse_halts_fields():
    assert len(HALTS) == 35
    mb = HALTS[0]
    assert mb["symbol"] == "MB" and mb["reason_code"] == "LUDP" and mb["market"] == "NASDAQ"
    assert mb["halted_at"] == "2026-12-16T10:28:24-05:00"
    assert mb["resumption_trade_at"] == "2026-12-16T10:38:24-05:00"
    mgn = next(h for h in HALTS if h["symbol"] == "MGN")
    assert mgn["resumption_trade_at"] is None and mgn["reason_code"] == "H10"


@pytest.mark.parametrize("symbol,now,status", [
    ("MGN", NOW, "HALTED"),                                            # no resumption published
    ("MB", NOW, "RESUMED_TODAY"),                                      # repeated LULD pauses today
    ("NTAQ", NOW, "RESUMED_TODAY"),                                    # halted yesterday, resumed 08:00 today
    ("CSAI", datetime(2026, 12, 16, 10, 50, tzinfo=ET), "HALTED"),     # resumes 11:00 ET
    ("CSAI", datetime(2026, 12, 16, 11, 5, tzinfo=ET), "RESUMED_TODAY"),
    ("NVDA", NOW, "NOT_HALTED"),
    ("NTAQ", datetime(2026, 12, 18, 9, 0, tzinfo=ET), "NOT_HALTED"),   # old, resumed halt
])
def test_halt_status(symbol, now, status):
    assert nq.halt_status(HALTS, symbol, now)["status"] == status


def test_halt_status_counts_todays_halts():
    st = nq.halt_status(HALTS, "MB", NOW)
    assert st["halts_today"] == 6 and st["reason_code"] == "LUDP"


def test_parse_splits_ratios():
    sp = {s["symbol"]: s for s in nq.parse_splits(load_json("nasdaq_splits.json"))}
    assert sp["IRE"] == {"symbol": "IRE", "ex_date": "2026-12-22", "ratio": "1 : 30", "reverse": True}
    assert sp["GLTR"]["reverse"] is False         # 10 : 1 forward split
    assert sp["QNME"]["reverse"] is True          # "1:50" without spaces
    assert sp["FBYDP"]["reverse"] is None         # "2%" stock dividend


@pytest.mark.parametrize("other,expected", [
    (date(2026, 12, 16), 0),
    (date(2026, 12, 17), 1),
    (date(2026, 12, 21), 3),     # Thu, Fri, Mon
    (date(2026, 12, 14), -2),
    (date(2026, 12, 26), 7),     # Saturday after Christmas → counts as next trading day (12/28)
    (date(2026, 12, 28), 7),     # 17,18,21,22,23,24,28 — skips Christmas Day
])
def test_trading_day_offset(other, expected):
    assert trading_day_offset(date(2026, 12, 16), other) == expected


@pytest.mark.parametrize("price,vol,tier", [
    (100.0, 6_000_000, "TIER_1"),
    (50.0, 3_000_000, "TIER_2"),
    (10.0, 2_500_000, "TIER_3"),
    (4.0, 1_000_000, "ILLIQUID"),
    (None, 1_000_000, "UNKNOWN"),
    (10.0, 0, "UNKNOWN"),
])
def test_liquidity_tier(price, vol, tier):
    assert liquidity_tier(price, vol)[0] == tier


def test_actions_from_yfinance_frame():
    idx = pd.DatetimeIndex(["2026-11-03", "2026-12-15", "2026-12-16"]).tz_localize("America/New_York")
    df = pd.DataFrame({"Close": [1, 2, 3], "Dividends": [0.25, 0.0, 0.0],
                       "Stock Splits": [0.0, 10.0, 1 / 30]}, index=idx)
    acts = actions_from_frame(df)
    assert acts == [
        {"action_type": "DIVIDEND", "ex_date": "2026-11-03", "ratio": None, "value": 0.25},
        {"action_type": "SPLIT", "ex_date": "2026-12-15", "ratio": "10:1", "value": 10.0},
        {"action_type": "REVERSE_SPLIT", "ex_date": "2026-12-16", "ratio": "1:30", "value": pytest.approx(1 / 30)},
    ]


@pytest.mark.parametrize("hhmm,timing", [((7, 0), "BMO"), ((16, 5), "AMC"), ((12, 0), "DURING_MARKET"),
                                         ((0, 0), "UNKNOWN")])
def test_yfinance_timing(hhmm, timing):
    assert timing_from_timestamp(datetime(2026, 12, 16, *hhmm, tzinfo=ET)) == timing


SCAN_ROWS = [
    {"symbol": "NVDA", "close": 180.0, "avg_volume_10d": 200_000_000},
    {"symbol": "MEGL", "close": 8.0, "avg_volume_10d": 5_000_000},        # 1:100 reverse split 12/17
    {"symbol": "QNME", "close": 12.0, "avg_volume_10d": 5_000_000},       # 1:50 reverse split 12/21 (+3)
    {"symbol": "MGN", "close": 20.0, "avg_volume_10d": 10_000_000},       # halted
    {"symbol": "MB", "close": 3.1, "avg_volume_10d": 2_000_000},          # resumed, sub-$5, illiquid
    {"symbol": "ACME", "close": None, "avg_volume_10d": None},            # no liquidity data
    {"symbol": "XYZ", "close": 50.0, "avg_volume_10d": 4_000_000},        # yfinance split yesterday
]


def _actions(sym):
    if sym == "XYZ":
        return {"available": True, "retrieved_at": RETRIEVED.isoformat(),
                "actions": [{"action_type": "SPLIT", "ex_date": "2026-12-15", "ratio": "2:1", "value": 2.0}]}
    if sym == "NVDA":
        return {"available": True, "retrieved_at": RETRIEVED.isoformat(),
                "actions": [{"action_type": "DIVIDEND", "ex_date": "2026-12-16", "ratio": None, "value": 0.01}]}
    if sym == "ACME":
        return {"available": False, "error": "TIMEOUT", "retrieved_at": RETRIEVED.isoformat()}
    return {"available": True, "actions": [], "retrieved_at": RETRIEVED.isoformat()}


def test_build_eligibility_reasons():
    typed, lim, halts_ok = build_eligibility("2026-12-16", SCAN_ROWS, NOW,
                                             fixture_providers(actions=_actions), scan_intelligence_id="scan-1")
    EligibilityAssessment.model_validate(typed)
    assert halts_ok
    by = {s["symbol"]: s for s in typed["symbols"]}

    assert by["NVDA"]["eligible"] and by["NVDA"]["liquidity_tier"] == "TIER_1"
    assert by["NVDA"]["reasons"] == ["EX_DIVIDEND_TODAY"]
    assert by["NVDA"]["avg_dollar_volume"] == 36_000_000_000.0

    assert not by["MEGL"]["eligible"] and by["MEGL"]["split_within_2_sessions"]
    ca = by["MEGL"]["corporate_actions"][0]
    assert (ca["action_type"], ca["ex_date"], ca["sessions_from_session_date"], ca["source"]) == \
        ("REVERSE_SPLIT", "2026-12-17", 1, "nasdaq split calendar")

    assert by["QNME"]["eligible"] and not by["QNME"]["split_within_2_sessions"]
    assert by["QNME"]["corporate_actions"][0]["sessions_from_session_date"] == 3

    assert not by["MGN"]["eligible"] and by["MGN"]["halt_status"] == "HALTED"
    assert by["MGN"]["halt_reason_code"] == "H10" and "HALTED" in by["MGN"]["reasons"]

    assert set(by["MB"]["reasons"]) == {"RESUMED_TODAY_AFTER_HALT", "ILLIQUID", "PRICE_BELOW_MIN"}
    assert not by["MB"]["eligible"]

    assert by["ACME"]["eligible"] and not by["ACME"]["data_complete"]
    assert set(by["ACME"]["reasons"]) == {"CORPORATE_ACTIONS_UNKNOWN", "LIQUIDITY_UNKNOWN"}

    assert not by["XYZ"]["eligible"] and by["XYZ"]["corporate_actions"][0]["sessions_from_session_date"] == -1

    assert typed["eligible_count"] == 3 and typed["ineligible_count"] == 4
    assert typed["scan_intelligence_id"] == "scan-1"
    assert "CORPORATE_ACTIONS_INCOMPLETE: 1 symbols failed" in lim


def test_halts_feed_down_marks_unknown_not_ineligible():
    down = {"available": False, "halts": [], "retrieved_at": RETRIEVED.isoformat(),
            "source_url": nq.HALTS_URL, "error": "NASDAQ_HALTS_UNAVAILABLE: HTTP 503"}
    typed, lim, halts_ok = build_eligibility("2026-12-16", SCAN_ROWS[:1], NOW,
                                             fixture_providers(halts=lambda: down))
    assert halts_ok is False and "NASDAQ_HALTS_UNAVAILABLE: HTTP 503" in lim
    s = typed["symbols"][0]
    assert s["halt_status"] == "UNKNOWN" and "HALT_STATUS_UNKNOWN" in s["reasons"] and s["eligible"]
    assert typed["sources"][0]["available"] is False
