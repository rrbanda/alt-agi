"""Recorded public payloads (tests/fixtures/payloads/event_risk) → fake EventProviders.

Payloads were fetched from the live sources on 2026-12-16 and trimmed; the BLS
iCal is constructed in the same shape (the build host gets HTTP 403 from BLS).
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from alt_agi.adapters import econ_calendar as ec
from alt_agi.adapters import nasdaq_public as nq
from alt_agi.pipeline.event_risk import EventProviders

PAYLOADS = Path(__file__).parent / "payloads" / "event_risk"
RETRIEVED = datetime(2026, 12, 16, 13, 0, tzinfo=timezone.utc)   # 08:00 ET


def text(name: str) -> str:
    return (PAYLOADS / name).read_text(encoding="utf-8-sig")


def load_json(name: str) -> Any:
    return json.loads(text(name))


def _src(name: str, url: str, ok: bool = True, error: str | None = None) -> dict:
    return {"name": name, "url": url, "available": ok, "retrieved_at": RETRIEVED.isoformat(), "error": error}


def macro_results() -> list[dict[str, Any]]:
    fed = ec.merge_fed_events(
        ec.parse_fed_calendar_json(load_json("fed_calendar.json"), RETRIEVED),
        ec.parse_fomc_meetings_html(text("fed_fomccalendars_excerpt.htm"), RETRIEVED),
    )
    bls = ec.ics_events(text("bls_schedule_constructed.ics"), ec.classify_bls, "bls.gov release schedule",
                        ec.BLS_ICS_URL, RETRIEVED)
    bea = ec.ics_events(text("bea_schedule.ics"), ec.classify_bea, "bea.gov release schedule",
                        ec.BEA_ICS_URL, RETRIEVED)
    census = ec.parse_census_calendar(text("census_calendar_excerpt.html"), RETRIEVED)
    return [
        {"available": True, "events": fed, "errors": [],
         "sources": [_src("federalreserve.gov calendar.json", ec.FED_JSON_URL),
                     _src("federalreserve.gov FOMC calendar", ec.FED_HTML_URL)]},
        {"available": True, "events": bls, "errors": [], "sources": [_src("bls.gov release schedule", ec.BLS_ICS_URL)]},
        {"available": True, "events": bea, "errors": [], "sources": [_src("bea.gov release schedule", ec.BEA_ICS_URL)]},
        {"available": True, "events": census, "errors": [],
         "sources": [_src("census.gov economic indicator calendar", ec.CENSUS_URL)]},
    ]


def earnings_for(by_date: dict[str, dict]) -> Any:
    """by_date: {date: parsed by_symbol}; dates not listed → empty but available."""
    def _f(day: str) -> dict:
        return {"date": day, "available": True, "by_symbol": by_date.get(day, {}),
                "retrieved_at": RETRIEVED.isoformat(), "source_url": f"{nq.EARNINGS_URL}?date={day}", "error": None}
    return _f


def fixture_providers(**overrides: Any) -> EventProviders:
    earnings = nq.parse_earnings(load_json("nasdaq_earnings_2026-12-16.json"))
    base = dict(
        macro=macro_results,
        earnings=earnings_for({"2026-12-16": earnings}),
        yf_timing=lambda s, d: {"available": True, "reports_on_day": False, "timing": None,
                                "retrieved_at": RETRIEVED.isoformat()},
        halts=lambda: {"available": True, "halts": nq.parse_halts(text("nasdaqtrader_tradehalts.xml")),
                       "retrieved_at": RETRIEVED.isoformat(), "source_url": nq.HALTS_URL, "error": None},
        splits=lambda: {"available": True, "splits": nq.parse_splits(load_json("nasdaq_splits.json")),
                        "retrieved_at": RETRIEVED.isoformat(), "source_url": nq.SPLITS_URL, "error": None},
        actions=lambda s: {"available": True, "actions": [], "retrieved_at": RETRIEVED.isoformat()},
        per_symbol_budget_seconds=5.0,
    )
    base.update(overrides)
    return EventProviders(**base)
