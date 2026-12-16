"""EventCalendar — calendar rules, source parsers (recorded payloads), builder."""
from __future__ import annotations

from datetime import date, datetime, timezone

import httpx
import pytest

from alt_agi.adapters import econ_calendar as ec
from alt_agi.adapters import nasdaq_public as nq
from alt_agi.adapters.public_http import TTLCache
from alt_agi.contracts.core import EventCalendar
from alt_agi.market_calendar import (
    is_early_close, monthly_opex_date, nyse_early_closes, session_close_et,
)
from alt_agi.pipeline.event_risk import build_event_calendar
from tests.fixtures.event_payloads import (
    RETRIEVED, earnings_for, fixture_providers, load_json, text,
)

NOW = datetime(2026, 12, 16, 13, 30, tzinfo=timezone.utc)


# ── market_calendar additions ───────────────────────────────────────────────

@pytest.mark.parametrize("year,expected", [
    (2024, {date(2024, 7, 3), date(2024, 11, 29), date(2024, 12, 24)}),
    (2025, {date(2025, 7, 3), date(2025, 11, 28), date(2025, 12, 24)}),
    # 2026: July 3 is the observed Independence Day holiday → no July early close
    (2026, {date(2026, 11, 27), date(2026, 12, 24)}),
    # 2027: July 3 is a Saturday, Dec 24 is the observed Christmas holiday
    (2027, {date(2027, 11, 26)}),
])
def test_nyse_early_closes(year, expected):
    assert set(nyse_early_closes(year)) == expected


def test_session_close_times():
    assert session_close_et("2026-12-24").strftime("%H:%M") == "13:00"
    assert session_close_et("2026-12-23").strftime("%H:%M") == "16:00"
    assert session_close_et("2026-12-25") is None       # Christmas
    assert not is_early_close("2026-07-03")


def test_monthly_opex_rolls_back_from_good_friday():
    assert monthly_opex_date(2025, 4) == date(2025, 4, 17)   # Apr 18 2025 = Good Friday
    assert monthly_opex_date(2026, 12) == date(2026, 12, 18)
    assert monthly_opex_date(2027, 1) == date(2027, 1, 15)


# ── parsers on recorded payloads ─────────────────────────────────────────────

def test_fed_calendar_json_fomc_events():
    evs = ec.parse_fed_calendar_json(load_json("fed_calendar.json"), RETRIEVED)
    by = {(e["event_type"], e["date"]): e for e in evs}
    dec = by[("FOMC_DECISION", "2026-12-09")]
    assert dec["time_et"] == "14:00" and dec["importance"] == "HIGH"
    assert dec["scheduled_at"] == "2026-12-09T19:00:00+00:00"
    assert "December 8 - 9" in dec["title"]
    assert by[("FOMC_PRESS_CONFERENCE", "2026-12-09")]["time_et"] == "14:30"
    minutes = by[("FOMC_MINUTES", "2026-12-30")]
    assert minutes["importance"] == "MEDIUM" and "December 8-9" in minutes["title"]
    assert all(e["source_url"] == ec.FED_JSON_URL and e["retrieved_at"] == RETRIEVED.isoformat() for e in evs)
    # Speeches are not FOMC events
    assert not any("Speech" in e["title"] for e in evs)


def test_fomc_html_covers_next_year():
    evs = ec.parse_fomc_meetings_html(text("fed_fomccalendars_excerpt.htm"), RETRIEVED)
    dates_2027 = sorted(e["date"] for e in evs if e["date"].startswith("2027"))
    assert len(dates_2027) == 8
    assert dates_2027[:2] == ["2027-01-27", "2027-03-17"]
    sep = next(e for e in evs if e["date"] == "2027-03-17")
    assert "(SEP)" in sep["title"] and sep["time_et"] == "14:00"
    assert len([e for e in evs if e["date"].startswith("2026")]) == 8


def test_merge_fed_prefers_json_and_fills_from_html():
    js = ec.parse_fed_calendar_json(load_json("fed_calendar.json"), RETRIEVED)
    ht = ec.parse_fomc_meetings_html(text("fed_fomccalendars_excerpt.htm"), RETRIEVED)
    merged = ec.merge_fed_events(js, ht)
    decisions = [e for e in merged if e["event_type"] == "FOMC_DECISION" and e["date"] == "2026-12-09"]
    assert len(decisions) == 1 and decisions[0]["source_url"] == ec.FED_JSON_URL
    assert any(e["date"] == "2027-01-27" and e["source_url"] == ec.FED_HTML_URL for e in merged)


def test_bls_ics_classification_and_unfolding():
    evs = ec.ics_events(text("bls_schedule_constructed.ics"), ec.classify_bls, "bls", ec.BLS_ICS_URL, RETRIEVED)
    by = {e["event_type"]: e for e in evs}
    assert set(by) == {"CPI", "EMPLOYMENT_SITUATION", "PPI"}     # JOLTS / Real Earnings ignored
    assert by["CPI"]["date"] == "2027-01-13" and by["CPI"]["time_et"] == "08:30"
    assert by["CPI"]["title"] == "Consumer Price Index for December 2026"   # folded line rejoined
    assert by["CPI"]["importance"] == "HIGH" and by["EMPLOYMENT_SITUATION"]["importance"] == "HIGH"
    assert by["PPI"]["importance"] == "MEDIUM"
    assert by["CPI"]["scheduled_at"] == "2027-01-13T13:30:00+00:00"


def test_bea_ics_gdp_and_pce():
    evs = ec.ics_events(text("bea_schedule.ics"), ec.classify_bea, "bea", ec.BEA_ICS_URL, RETRIEVED)
    got = {(e["event_type"], e["date"], e["time_et"]) for e in evs}
    assert ("GDP", "2026-11-25", "08:30") in got
    assert ("PCE", "2026-11-25", "08:30") in got
    assert ("GDP", "2026-12-23", "08:30") in got           # third estimate, folded summary
    assert not any("by State" in e["title"] or "by County" in e["title"] for e in evs)
    assert not any("Trade in Goods" in e["title"] for e in evs)


def test_census_retail_sales():
    evs = ec.parse_census_calendar(text("census_calendar_excerpt.html"), RETRIEVED)
    assert [e["date"] for e in evs] == ["2027-01-15", "2027-02-17", "2027-03-16", "2027-04-16"]
    assert {e["event_type"] for e in evs} == {"RETAIL_SALES"} and evs[0]["time_et"] == "08:30"


def test_nasdaq_earnings_timing_mapping():
    by = nq.parse_earnings(load_json("nasdaq_earnings_2026-12-16.json"))
    assert by["JBL"]["timing"] == "BMO" and by["LEN"]["timing"] == "AMC"
    assert by["JBL"]["eps_forecast"] == "$3.54" and by["JBL"]["fiscal_quarter"] == "Nov/2026"
    assert sum(1 for v in by.values() if v["timing"] == "UNKNOWN") == 12


def test_fetch_failure_is_reported_not_raised(monkeypatch):
    def boom(*a, **k):
        raise httpx.ConnectTimeout("timed out")
    monkeypatch.setattr("alt_agi.adapters.public_http.httpx.get", boom)
    monkeypatch.setattr(ec, "_CACHE", TTLCache(ttl=60))
    res = ec.fetch_bea()
    assert res["available"] is False and res["events"] == []
    assert res["errors"][0].startswith("BEA_SCHEDULE_UNAVAILABLE: ConnectTimeout")


def test_bls_skipped_without_contact_user_agent(monkeypatch):
    from alt_agi.config import settings
    monkeypatch.setattr(settings, "BLS_USER_AGENT", "")
    monkeypatch.setattr(settings, "SEC_EDGAR_USER_AGENT", "")
    called = []
    monkeypatch.setattr("alt_agi.adapters.public_http.httpx.get", lambda *a, **k: called.append(1))
    res = ec.fetch_bls()
    assert not called and res["available"] is False and res["errors"][0].startswith("BLS_SKIPPED")


def test_ttl_cache_uses_short_ttl_for_failures():
    cache = TTLCache(ttl=1000, fail_ttl=0)
    calls = []
    cache.get_or_load("k", lambda: calls.append(1) or {"available": False})
    cache.get_or_load("k", lambda: calls.append(1) or {"available": True})
    cache.get_or_load("k", lambda: calls.append(1) or {"available": True})
    assert len(calls) == 2   # failure re-fetched, success cached


# ── builder ──────────────────────────────────────────────────────────────────

def test_fomc_day_calendar():
    typed, lim, ok = build_event_calendar("2026-12-09", [], NOW, fixture_providers())
    EventCalendar.model_validate(typed)
    assert ok
    kinds = [(e["event_type"], e["time_et"], e["during_regular_session"]) for e in typed["market_events"]]
    assert ("FOMC_DECISION", "14:00", True) in kinds
    assert ("FOMC_PRESS_CONFERENCE", "14:30", True) in kinds
    assert typed["high_importance_in_session"] is True and typed["high_importance_premarket"] is False
    assert typed["session_close_et"] == "16:00"
    assert any(x.startswith("NO_SCAN_SYMBOLS") for x in lim)


def test_quarterly_expiration_and_rebalance():
    typed, _, _ = build_event_calendar("2026-12-18", [], NOW, fixture_providers())
    by = {e["event_type"]: e for e in typed["market_events"]}
    assert by["QUARTERLY_OPEX"]["importance"] == "HIGH" and by["QUARTERLY_OPEX"]["time_et"] == "16:00"
    assert by["INDEX_REBALANCE"]["during_regular_session"] is False      # effective at the close
    assert "MONTHLY_OPEX" not in by
    assert by["QUARTERLY_OPEX"]["source"].startswith("computed")


def test_early_close_day_and_premarket_macro():
    typed, _, _ = build_event_calendar("2026-12-23", [], NOW, fixture_providers())
    assert any(e["event_type"] == "GDP" and e["time_et"] == "08:30" for e in typed["market_events"])
    typed, _, _ = build_event_calendar("2026-12-24", [], NOW, fixture_providers())
    assert typed["is_early_close"] and typed["session_close_et"] == "13:00"
    assert [e["event_type"] for e in typed["market_events"]] == ["EARLY_CLOSE"]
    # CPI 08:30 is HIGH and premarket, not in session
    typed, _, _ = build_event_calendar("2027-01-13", [], NOW, fixture_providers())
    assert typed["high_importance_premarket"] and not typed["high_importance_in_session"]


def test_scan_symbol_earnings_timing():
    prev = nq.parse_earnings({"data": {"rows": [
        {"symbol": "MU", "time": "time-after-hours"}, {"symbol": "FDX", "time": "time-pre-market"}]}})
    today = nq.parse_earnings(load_json("nasdaq_earnings_2026-12-16.json"))
    providers = fixture_providers(earnings=earnings_for({"2026-12-16": today, "2026-12-15": prev}))
    typed, lim, _ = build_event_calendar("2026-12-16", ["jbl", "LEN", "MU", "FDX", "NVDA"], NOW, providers)
    EventCalendar.model_validate(typed)
    got = {(e["symbol"], e["report_date"], e["timing"], e["affects_session_open"]) for e in typed["earnings"]}
    assert got == {
        ("JBL", "2026-12-16", "BMO", True),
        ("LEN", "2026-12-16", "AMC", False),     # reports after the worker is flat
        ("MU", "2026-12-15", "AMC", True),       # last night's report drives today's gap
    }
    assert typed["symbols_checked"] == ["FDX", "JBL", "LEN", "MU", "NVDA"]
    assert all(e["source"] == "nasdaq earnings calendar" and e["retrieved_at"] for e in typed["earnings"])


def test_nasdaq_down_falls_back_to_yfinance_with_limitations():
    def nasdaq_down(day):
        return {"date": day, "available": False, "by_symbol": {}, "retrieved_at": RETRIEVED.isoformat(),
                "source_url": "x", "error": "NASDAQ_EARNINGS_UNAVAILABLE: HTTP 503"}

    def yf(sym, day):
        if sym == "NVDA" and day == "2026-12-16":
            return {"available": True, "reports_on_day": True, "timing": "BMO", "retrieved_at": RETRIEVED.isoformat()}
        if sym == "BAD":
            return {"available": False, "error": "boom", "retrieved_at": RETRIEVED.isoformat()}
        return {"available": True, "reports_on_day": False, "timing": None, "retrieved_at": RETRIEVED.isoformat()}

    typed, lim, _ = build_event_calendar("2026-12-16", ["NVDA", "AAPL", "BAD"], NOW,
                                         fixture_providers(earnings=nasdaq_down, yf_timing=yf))
    assert [(e["symbol"], e["timing"], e["source"]) for e in typed["earnings"]] == [("NVDA", "BMO", "yfinance")]
    assert "NASDAQ_EARNINGS_UNAVAILABLE: HTTP 503" in lim
    assert "EARNINGS_TIMING_INCOMPLETE: 1 symbols unknown" in lim


def test_all_macro_sources_down_never_raises():
    def down():
        return [{"available": False, "events": [], "errors": ["FED_CALENDAR_UNAVAILABLE: HTTP 500"],
                 "sources": [{"name": "fed", "url": ec.FED_JSON_URL, "available": False,
                              "retrieved_at": RETRIEVED.isoformat(), "error": "HTTP 500"}]}]
    typed, lim, ok = build_event_calendar("2026-12-18", [], NOW, fixture_providers(macro=down))
    assert ok is False and "FED_CALENDAR_UNAVAILABLE: HTTP 500" in lim
    # computed events still present
    assert {e["event_type"] for e in typed["market_events"]} == {"QUARTERLY_OPEX", "INDEX_REBALANCE"}
    assert any(s["name"] == "fed" and s["available"] is False for s in typed["sources"])


def test_non_trading_day_calendar():
    typed, _, _ = build_event_calendar("2026-12-19", ["NVDA"], NOW, fixture_providers())
    assert typed["is_trading_day"] is False and typed["session_close_et"] is None
    assert typed["earnings"] == [] and typed["market_events"] == []


def test_coverage_gap_is_a_limitation():
    _, lim, _ = build_event_calendar("2026-12-16", [], NOW, fixture_providers())
    assert any(x.startswith("SCHEDULE_NOT_COVERING_DATE: census.gov") for x in lim)
