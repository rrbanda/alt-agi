"""Wider agent read surface: get_market_data intraday / event-calendar / eligibility and the
get_ops_status tool (recorded as evidence, compact, public unless an alert is env-tagged)."""

from __future__ import annotations

from typing import Any

import pytest

from alt_agi.agent_tier.read_views import ops_status_view, trim_intraday
from alt_agi.services import market_data as md_svc
from tests.integration.test_agent_tier import (  # noqa: F401 — fixtures
    HERMES_TOK,
    _activate,
    auth_on,
    client,
    db,
    mcp_session,
)

BARS = [
    {"t": "2026-12-17T09:30:00-05:00", "o": "704.909973", "h": "706.98", "l": "704.85", "c": "706.71", "v": 10},
    {"t": "2026-12-18T09:30:00-05:00", "o": "700.1", "h": "701.2", "l": "699.9", "c": "700.5", "v": 20},
    {"t": "2026-12-18T09:35:00-05:00", "o": "700.5", "h": "702.0", "l": "700.4", "c": "701.9", "v": 30},
]


def test_trim_intraday_keeps_one_et_session_as_columns():
    out = trim_intraday({"available": True, "symbol": "SPY", "bars": BARS}, "2026-12-18")
    assert out["bar_count"] == 2 and out["times_et"] == ["09:30", "09:35"]
    assert out["closes"] == ["700.5", "701.9"] and out["volumes"] == [20, 30]
    assert out["sessions_available"] == ["2026-12-17", "2026-12-18"] and "bars" not in out
    latest = trim_intraday({"bars": BARS}, None)
    assert latest["session_date"] == "2026-12-18"
    missing = trim_intraday({"bars": BARS}, "2026-12-01")
    assert missing["bar_count"] == 0 and "NO_BARS_FOR_SESSION" in missing["limitations"][-1]


def test_ops_status_view_is_compact_and_firing_only():
    out = ops_status_view(
        {"enabled": True, "last_run_result": "ok", "config": {"secret": "x"}, "recent_runs": list(range(9))},
        {"session_date": "2026-12-18", "overall": "OK", "checks": [], "rankings": [1, 2]},
        {"alerts": [{"alertname": "A", "status": "firing"}, {"alertname": "B", "status": "resolved"}]},
    )
    assert "config" not in out["pipeline"] and out["pipeline"]["recent_runs"] == [4, 5, 6, 7, 8]
    assert "rankings" not in out["freshness"]
    assert [a["alertname"] for a in out["alerts_firing"]] == ["A"]


@pytest.fixture
def fake_intraday(monkeypatch):
    async def _intraday(symbol, interval, days):
        return {"available": True, "symbol": symbol, "interval": interval, "bars": BARS, "data_errors": []}

    monkeypatch.setattr(md_svc, "intraday_bars", _intraday)


async def test_intraday_tool_defaults_to_the_run_session_and_is_public_evidence(db, fake_intraday):
    run_id = await _activate(skill="pipeline-audit")  # session 2026-12-15 → override below
    async with mcp_session(HERMES_TOK) as sess:
        res = await sess.call_tool(
            "get_market_data", {"kind": "intraday", "symbols": ["SPY"], "session_date": "2026-12-18"}
        )
        assert not res.is_error, res.content
        data = res.structured_content
        assert data["bar_count"] == 2 and data["evidence_id"].startswith("ev_")
        bad = await sess.call_tool("get_market_data", {"kind": "intraday", "symbols": ["SPY", "QQQ"]})
        assert bad.is_error and "exactly one symbol" in bad.content[0].text
    from alt_agi.agent_tier.evidence import run_exposure

    assert (await run_exposure(run_id)).read_non_public is False


async def test_event_calendar_and_eligibility_kinds_reach_their_endpoints(db, monkeypatch):
    calls: list[tuple[str, dict[str, Any]]] = []
    from alt_agi.mcp_server import research_tools

    async def _call(ctx, method, path, *, params=None, body=None):
        calls.append((path, params or {}))
        return {"available": True, "session_date": (params or {}).get("session_date")}

    monkeypatch.setattr(research_tools, "_call", _call)
    await _activate(skill="pipeline-audit")
    async with mcp_session(HERMES_TOK) as sess:
        for kind in ("event-calendar", "eligibility"):
            res = await sess.call_tool("get_market_data", {"kind": kind})
            assert not res.is_error, res.content
    assert [c[0] for c in calls] == ["/v1/market-data/event-calendar", "/v1/market-data/eligibility"]
    assert all(c[1]["session_date"] == "2026-12-15" for c in calls)  # the run's session by default


async def test_get_ops_status_is_recorded_and_public_without_env_alerts(db, client):
    run_id = await _activate(skill="pipeline-audit")
    async with mcp_session(HERMES_TOK) as sess:
        res = await sess.call_tool("get_ops_status", {})
        assert not res.is_error, res.content
        data = res.structured_content
        assert set(data) >= {"pipeline", "freshness", "alerts_firing", "evidence_id"}
        assert data["freshness"]["session_date"] == "2026-12-15"
    from alt_agi.agent_tier.evidence import run_exposure

    assert (await run_exposure(run_id)).read_non_public is False


def test_ops_status_with_a_paper_alert_is_not_public():
    from alt_agi.agent_tier.evidence.exposure import entry_is_public

    entry = {
        "tool": "get_ops_status",
        "payload_kept": True,
        "payload": {"alerts_firing": [{"alertname": "ORBWorkerDown", "environment": "paper"}]},
    }
    assert entry_is_public(entry, {}) is False
    entry["payload"]["alerts_firing"][0]["environment"] = None
    assert entry_is_public(entry, {}) is True
