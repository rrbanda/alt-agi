"""End to end: pipeline publishes EventCalendar / EligibilityAssessment through the
real API (typed_output validated at write time), convenience endpoints read them
back, /v1/ops/freshness and /metrics report on them. No live network."""
from __future__ import annotations

import os
from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

os.environ.setdefault("ALT_AGI_ENVIRONMENT", "test")
os.environ.setdefault("ALT_AGI_DB_PATH", ":memory:")

from alt_agi.main import app  # noqa: E402
from alt_agi.pipeline.deterministic import DeterministicSkillRunner  # noqa: E402
from alt_agi.storage.duckdb_database import DuckDatabase, set_duck  # noqa: E402
from tests.fixtures.event_payloads import fixture_providers  # noqa: E402

SESSION = "2026-12-16"


@pytest.fixture
def client():
    db = DuckDatabase(":memory:")
    db.connect()
    set_duck(db)
    with patch("alt_agi.main.freshness_mod.run_monitor", new=_noop_monitor):
        c = TestClient(app)
        yield c
    db.close()


async def _noop_monitor(*a, **k):
    return None


def _ctx():
    return {"installation_id": "pipeline-runner-01", "environment": "public", "account_ref": "",
            "strategy_id": "ALT-ORB-01", "strategy_version": "1.1.0", "config_digest": "",
            "session_date": SESSION, "data_feed": "public", "source_type": "PUBLIC_OBSERVATION"}


def _runner(client) -> DeterministicSkillRunner:
    r = DeterministicSkillRunner(base_url="http://test", token="t", strategy_context=_ctx(), session_date=SESSION)

    def _get(path, params=None):
        params = dict(params or {})
        if path == "/v1/intelligence":
            params.setdefault("environment", "public")
        resp = client.get(path, params=params)
        resp.raise_for_status()
        return resp.json()

    def _post(path, body):
        resp = client.post(path, json=body)
        assert resp.status_code in (200, 201), resp.text
        return resp.json()

    r._get = _get
    r._post = _post
    return r


def _publish_scan(client, symbols_rows):
    now = datetime.now(timezone.utc).isoformat()
    body = {
        "intelligence_id": f"premarket-scan-{SESSION}", "producer_run_id": "t", "skill_name": "premarket-scan",
        "skill_version": "1.0.0", "model_id": "deterministic", "context": _ctx(), "input_snapshot_ids": [],
        "as_of": now, "valid_until": "2099-01-01T00:00:00+00:00", "status": "COMPLETE", "evidence": [],
        "findings": [], "metrics": {"scan_slot": "late"}, "typed_output_type": "PremktScanResult",
        "typed_output": {"session_date": SESSION, "scan_time": now, "total_scanned": len(symbols_rows),
                         "candidates": [{**r, "rank": i + 1, "static_eligible": True}
                                        for i, r in enumerate(symbols_rows)]},
        "summary": "scan",
    }
    resp = client.post("/v1/intelligence", json=body)
    assert resp.status_code in (200, 201), resp.text


ROWS = [
    {"symbol": "JBL", "close": 220.0, "avg_volume_10d": 1_500_000},
    {"symbol": "MEGL", "close": 8.0, "avg_volume_10d": 5_000_000},
    {"symbol": "MGN", "close": 20.0, "avg_volume_10d": 10_000_000},
]


def test_event_calendar_publish_read_and_idempotency(client):
    _publish_scan(client, ROWS)
    runner = _runner(client)
    first = runner.run_event_calendar(providers=fixture_providers())
    assert first.get("created") is not False and first["status"] == "COMPLETE"

    resp = client.get("/v1/market-data/event-calendar", params={"session_date": SESSION})
    assert resp.status_code == 200
    body = resp.json()
    assert body["published"] is True and body["status"] == "COMPLETE"
    cal = body["event_calendar"]
    assert cal["symbols_checked"] == ["JBL", "MEGL", "MGN"]
    assert [(e["symbol"], e["timing"], e["affects_session_open"]) for e in cal["earnings"]] == [("JBL", "BMO", True)]
    assert cal["is_trading_day"] and cal["session_close_et"] == "16:00"

    rec = client.get(f"/v1/intelligence/{body['intelligence_id']}").json()
    assert rec["context"]["source_type"] == "PUBLIC_OBSERVATION"
    assert {e["source"] for e in rec["evidence"]} >= {"federalreserve.gov calendar.json", "computed: NYSE calendar rules (alt_agi.market_calendar)"}

    again = runner.run_event_calendar(providers=fixture_providers())
    assert again["created"] is False                                   # once per session

    # late re-scan adds a symbol → refresh supersedes with the union
    _publish_scan_superseding(client, ROWS + [dict(ROWS[0], symbol="LEN")])
    refreshed = runner.run_event_calendar(refresh=True, providers=fixture_providers())
    assert refreshed.get("created") is not False
    cal2 = client.get("/v1/market-data/event-calendar", params={"session_date": SESSION}).json()["event_calendar"]
    assert "LEN" in cal2["symbols_checked"]
    assert ("LEN", "AMC", False) in [(e["symbol"], e["timing"], e["affects_session_open"]) for e in cal2["earnings"]]


def _publish_scan_superseding(client, rows):
    now = datetime.now(timezone.utc).isoformat()
    resp = client.post("/v1/intelligence", json={
        "intelligence_id": f"premarket-scan-{SESSION}-r2", "supersedes_id": f"premarket-scan-{SESSION}",
        "producer_run_id": "t", "skill_name": "premarket-scan", "skill_version": "1.0.0",
        "model_id": "deterministic", "context": _ctx(), "input_snapshot_ids": [], "as_of": now,
        "valid_until": "2099-01-01T00:00:00+00:00", "status": "COMPLETE", "evidence": [], "findings": [],
        "metrics": {"scan_slot": "late"}, "typed_output_type": "PremktScanResult",
        "typed_output": {"session_date": SESSION, "scan_time": now, "total_scanned": len(rows),
                         "candidates": [{**r, "rank": i + 1, "static_eligible": True} for i, r in enumerate(rows)]},
        "summary": "late scan",
    })
    assert resp.status_code in (200, 201), resp.text


def test_eligibility_publish_and_read(client):
    runner = _runner(client)
    assert runner.run_eligibility(providers=fixture_providers())["skipped"]     # no scan yet
    _publish_scan(client, ROWS)
    res = runner.run_eligibility(providers=fixture_providers())
    assert res["status"] == "COMPLETE"
    body = client.get("/v1/market-data/eligibility", params={"session_date": SESSION}).json()
    assert body["published"] is True
    elig = {s["symbol"]: s for s in body["eligibility"]["symbols"]}
    assert elig["MGN"]["eligible"] is False and elig["MGN"]["halt_status"] == "HALTED"
    assert elig["MEGL"]["split_within_2_sessions"] is True
    assert elig["JBL"]["eligible"] is True and elig["JBL"]["liquidity_tier"] == "TIER_2"   # 220 x 1.5M = $330M
    assert body["eligibility"]["scan_intelligence_id"] == f"premarket-scan-{SESSION}"
    assert runner.run_eligibility(providers=fixture_providers())["created"] is False


def test_invalid_event_calendar_typed_output_rejected(client):
    now = datetime.now(timezone.utc).isoformat()
    resp = client.post("/v1/intelligence", json={
        "intelligence_id": "evcal-bad", "producer_run_id": "t", "skill_name": "event-calendar",
        "skill_version": "1", "model_id": "m", "context": _ctx(), "input_snapshot_ids": [], "as_of": now,
        "valid_until": "2099-01-01T00:00:00+00:00", "status": "COMPLETE", "evidence": [], "findings": [],
        "metrics": {}, "typed_output_type": "EventCalendar",
        "typed_output": {"session_date": SESSION, "generated_at": "2026-12-16T08:00:00",  # naive
                         "is_trading_day": True, "is_early_close": False, "session_close_et": "16:00",
                         "market_events": [], "earnings": [], "symbols_checked": [],
                         "high_importance_in_session": False, "high_importance_premarket": False, "sources": []},
        "summary": "bad",
    })
    assert resp.status_code == 422
    assert "EventCalendar" in resp.text


def test_live_endpoints_and_validation(client):
    with patch("alt_agi.pipeline.event_risk.EventProviders", side_effect=lambda: fixture_providers()):
        body = client.get("/v1/market-data/event-calendar",
                          params={"session_date": "2026-12-09", "symbols": "jbl", "live": "true"}).json()
        assert body["published"] is False
        assert any(e["event_type"] == "FOMC_DECISION" for e in body["event_calendar"]["market_events"])
        elig = client.get("/v1/market-data/eligibility",
                          params={"session_date": SESSION, "symbols": "MGN", "live": "true"}).json()
        assert elig["eligibility"]["symbols"][0]["halt_status"] == "HALTED"
        assert elig["eligibility"]["symbols"][0]["liquidity_tier"] == "UNKNOWN"
    assert client.get("/v1/market-data/event-calendar", params={"session_date": "12/16/2026"}).status_code == 422
    none = client.get("/v1/market-data/eligibility", params={"session_date": "2026-12-01"}).json()
    assert none["available"] is False and none["limitations"][0].startswith("NO_SYMBOLS")


def test_freshness_endpoint_and_metrics(client):
    _publish_scan(client, ROWS)
    _runner(client).run_event_calendar(providers=fixture_providers())
    res = client.get("/v1/ops/freshness", params={"session_date": SESSION}).json()
    by = {c["check"]: c for c in res["checks"]}
    assert res["is_trading_day"] is True
    # recorded now (after 2026-12-16 09:28 ET) → late, never OK
    assert by["event_calendar"]["record_count"] == 1 and by["event_calendar"]["status"] == "LATE"
    assert by["premarket_scan"]["status"] == "LATE" and by["premarket_rescan_late"]["status"] == "LATE"
    assert by["premarket_regime"]["status"] == "MISSING"
    assert by["ranking"]["status"] == "NOT_EXPECTED"

    weekend = client.get("/v1/ops/freshness", params={"session_date": "2026-12-19"}).json()
    assert weekend["overall"] == "NOT_A_SESSION"
    assert client.get("/v1/ops/freshness", params={"session_date": "bad"}).status_code == 422

    text = client.get("/metrics").text
    for name in ("altagi_pipeline_consecutive_errors", "altagi_pipeline_enabled", "altagi_db_row_threshold",
                 "altagi_provider_requests_total"):
        assert name in text


def test_provider_outage_does_not_stack_insufficient_records(client):
    _publish_scan(client, ROWS)
    runner = _runner(client)

    def macro_down():
        return [{"available": False, "events": [], "errors": ["FED_CALENDAR_UNAVAILABLE: HTTP 503"], "sources": []}]

    halts_down = {"available": False, "halts": [], "retrieved_at": "2026-12-16T13:00:00+00:00",
                  "source_url": "x", "error": "NASDAQ_HALTS_UNAVAILABLE: HTTP 503"}
    first = runner.run_event_calendar(providers=fixture_providers(macro=macro_down))
    assert first["status"] == "INSUFFICIENT_DATA"
    second = runner.run_event_calendar(providers=fixture_providers(macro=macro_down))
    assert second["created"] is False and second["status"] == "INSUFFICIENT_DATA"
    # recovery supersedes the degraded record
    recovered = runner.run_event_calendar(providers=fixture_providers())
    assert recovered["status"] == "COMPLETE" and recovered.get("created") is not False
    hist = client.get("/v1/intelligence/history",
                      params={"typed_output_type": "EventCalendar", "environment": "public"}).json()
    assert hist["count"] == 2

    e1 = runner.run_eligibility(providers=fixture_providers(halts=lambda: halts_down))
    assert e1["status"] == "INSUFFICIENT_DATA"
    e2 = runner.run_eligibility(providers=fixture_providers(halts=lambda: halts_down))
    assert e2["created"] is False
    e3 = runner.run_eligibility(providers=fixture_providers())
    assert e3["status"] == "COMPLETE"


async def test_economic_calendar_uses_official_sources_and_keeps_fomc_shape(monkeypatch):
    """The old Fed JSON URL returned 404; the endpoint now delegates to econ_calendar."""
    from alt_agi.adapters import econ_calendar
    from alt_agi.api.market_data import economic_calendar
    from alt_agi.market_calendar import now_et

    d = now_et().date().isoformat()
    ev = {"event_type": "FOMC_DECISION", "title": "FOMC Meeting", "date": d, "time_et": "14:00",
          "scheduled_at": f"{d}T19:00:00+00:00", "importance": "HIGH", "source": "fed",
          "source_url": "u", "retrieved_at": "x"}
    cpi = {**ev, "event_type": "CPI", "time_et": "08:30", "scheduled_at": f"{d}T13:30:00+00:00"}
    monkeypatch.setattr(econ_calendar, "fetch_all_macro", lambda: [
        {"events": [ev, ev], "sources": [{"name": "fed"}], "errors": []},
        {"events": [cpi], "sources": [{"name": "bls"}], "errors": ["BLS_SKIPPED"]},
    ])
    out = await economic_calendar(days=7, _auth=None)
    assert [e["event_type"] for e in out["events"]] == ["CPI", "FOMC_DECISION"]   # deduped, time-ordered
    assert out["fomc_meetings"] == [{"date": d, "type": "FOMC_MEETING", "time_et": "14:00"}]
    assert out["limitations"] == ["BLS_SKIPPED"]
