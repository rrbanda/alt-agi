"""Polymarket macro odds in the EventCalendar — log-only, fixed slugs, recorded fixture,
no live network."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest

from alt_agi.adapters import polymarket as pm
from alt_agi.adapters.public_http import FetchResult
from alt_agi.contracts.core import EventCalendar
from alt_agi.pipeline.event_risk import build_event_calendar
from tests.fixtures.event_payloads import fixture_providers

FIXTURE = Path(__file__).parent.parent / "fixtures" / "payloads" / "event_risk" / "polymarket_markets_constructed.json"
RAW = FIXTURE.read_text()
RETRIEVED = datetime(2026, 12, 16, 12, 5, tzinfo=timezone.utc)
NOW = datetime(2026, 12, 16, 13, 30, tzinfo=timezone.utc)

CONFIG = [
    {"event_type": "FOMC_DECISION", "date": "2026-12-16", "slug": "fed-decision-in-december-no-change"},
    {"event_type": "FOMC_DECISION", "date": "2026-12-16", "slug": "fed-decision-in-december-25-bps-cut"},
    {"event_type": "CPI", "date": "2026-12-16", "slug": "november-cpi-yoy-above-2pt9"},
    {"event_type": "CPI", "date": "2027-01-13", "slug": "december-cpi-yoy-above-3"},
]


def _fixture_fetcher(calls: list[str]):
    def fetcher(slug: str) -> FetchResult:
        calls.append(slug)
        # the gamma API filters by slug; emulate that over the recorded answer
        rows = [m for m in json.loads(RAW) if m["slug"] == slug]
        return FetchResult(True, f"{pm.GAMMA_MARKETS_URL}?slug={slug}", RETRIEVED, 200, json.dumps(rows))
    return fetcher


def test_parse_config_accepts_only_fixed_supported_markets():
    entries, problems = pm.parse_config(json.dumps(CONFIG + [
        {"event_type": "NFP", "date": "2026-12-16", "slug": "x"},
        {"event_type": "CPI", "date": "16/12/2026", "slug": "x"},
        {"event_type": "CPI", "date": "2026-12-16", "slug": "Bad Slug; drop"},
        "nope",
    ]))
    assert [e["slug"] for e in entries] == [c["slug"] for c in CONFIG]
    assert len(problems) == 4 and all(p.startswith("POLYMARKET_CONFIG_INVALID") for p in problems)
    assert pm.parse_config("") == ([], [])
    assert pm.parse_config("{not json")[1]


def test_odds_validated_and_malformed_markets_dropped():
    calls: list[str] = []
    res = pm.odds_for_session("2026-12-16", pm.parse_config(json.dumps(CONFIG))[0], _fixture_fetcher(calls))
    # only today's configured slugs are queried — never a search, never other dates
    assert calls == [c["slug"] for c in CONFIG[:3]]
    assert [o["market_slug"] for o in res["odds"]] == ["fed-decision-in-december-no-change"]
    odds = res["odds"][0]
    assert odds["outcomes"] == [{"name": "Yes", "price": 0.875}, {"name": "No", "price": 0.125}]
    assert odds["retrieved_at"] == RETRIEVED.isoformat() and odds["log_only"] is True
    assert odds["market_id"] == "612345" and odds["volume"] == pytest.approx(1834567.25)
    # price outside [0,1] and a length mismatch are dropped as typed invalid data errors
    kinds = {(e["kind"], "25-bps" in e["message"] or "cpi" in e["message"]) for e in res["data_errors"]}
    assert kinds == {("invalid", True)} and len(res["data_errors"]) == 2
    assert any("outside [0, 1]" in e["message"] for e in res["data_errors"])
    assert any("different length" in e["message"] for e in res["data_errors"])
    assert [s["available"] for s in res["sources"]] == [True, False, False]


def test_provider_failure_is_a_typed_error_not_missing_odds():
    def down(slug):
        return FetchResult(False, pm.GAMMA_MARKETS_URL, RETRIEVED, 429, error="HTTP 429", error_kind="rate_limited")
    res = pm.odds_for_session("2026-12-16", CONFIG[:1], down)
    assert res["odds"] == [] and res["data_errors"][0]["kind"] == "rate_limited"
    assert "NOT a fact about the market" in res["limitations"][0]


@pytest.mark.parametrize("payload", ["<html>", json.dumps({"error": "x"}), json.dumps([{"slug": "other"}])])
def test_non_market_answers_are_dropped(payload):
    def fetcher(slug):
        return FetchResult(True, pm.GAMMA_MARKETS_URL, RETRIEVED, 200, payload)
    res = pm.odds_for_session("2026-12-16", CONFIG[:1], fetcher)
    assert res["odds"] == [] and res["data_errors"][0]["kind"] == "invalid"


def test_event_calendar_records_odds_but_no_decision_uses_them():
    def odds(day):
        return pm.odds_for_session(day, CONFIG, _fixture_fetcher([]))
    with_odds, lims, _ = build_event_calendar("2026-12-16", ["NVDA"], NOW, fixture_providers(odds=odds))
    without, _, _ = build_event_calendar("2026-12-16", ["NVDA"], NOW,
                                         fixture_providers(odds=lambda d: {"odds": [], "sources": []}))
    cal = EventCalendar.model_validate(with_odds)
    assert [o.market_slug for o in cal.event_odds] == ["fed-decision-in-december-no-change"]
    assert cal.event_odds[0].retrieved_at == RETRIEVED and cal.event_odds[0].log_only is True
    assert any(s.name.startswith("polymarket FOMC_DECISION") and "log-only" in s.name for s in cal.sources)
    assert any("polymarket invalid" in lim for lim in lims)
    # log-only: every decision-relevant field is identical with and without odds
    strip = ("event_odds", "sources")
    assert {k: v for k, v in with_odds.items() if k not in strip} == \
           {k: v for k, v in without.items() if k not in strip}


def test_disabled_by_default_makes_no_request(monkeypatch):
    from alt_agi.config import settings
    from alt_agi.pipeline import event_risk
    monkeypatch.setattr(settings, "POLYMARKET_MARKETS", "")

    def no_network(*a, **k):
        raise AssertionError("no request expected when POLYMARKET_MARKETS is empty")
    monkeypatch.setattr(httpx, "get", no_network)
    assert event_risk._default_odds("2026-12-16") == {"odds": [], "sources": [], "limitations": [],
                                                       "data_errors": []}


def test_configured_markets_fetch_through_public_http(monkeypatch):
    """The default fetcher queries the gamma API by fixed slug (mocked transport)."""
    from alt_agi.adapters import public_http
    from alt_agi.config import settings
    from alt_agi.pipeline import event_risk
    monkeypatch.setattr(settings, "POLYMARKET_MARKETS", json.dumps(CONFIG[:1]))
    seen = []

    def fake_get(url, params=None, **kw):
        seen.append((url, params))
        rows = [m for m in json.loads(RAW) if m["slug"] == params["slug"]]
        return httpx.Response(200, text=json.dumps(rows))
    monkeypatch.setattr(public_http.httpx, "get", fake_get)
    out = event_risk._default_odds("2026-12-16")
    assert seen == [(pm.GAMMA_MARKETS_URL, {"slug": "fed-decision-in-december-no-change"})]
    assert out["odds"][0]["outcomes"][0] == {"name": "Yes", "price": 0.875}
