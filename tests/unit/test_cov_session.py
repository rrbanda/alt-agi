"""Behaviour pinning for alt_agi.api.session (/today, /history, SSE generator).

Repositories / database are faked; the SSE generator is driven directly through
StreamingResponse.body_iterator with events published on the real in-memory bus.
"""
from __future__ import annotations

import asyncio
import json
import types

import pytest
from alt_agi.contracts.errors import EnvironmentForbidden

from alt_agi import events as event_bus
from alt_agi.api import session as session_mod
from alt_agi.api.auth import Principal

PAPER_ONLY = Principal(name="ui", scopes=frozenset({"read"}), environments=frozenset({"paper"}))

_REC = {
    "intelligence_id": "opportunity-ranking-x", "status": "COMPLETE", "model_id": "deterministic",
    "as_of": "a", "valid_until": "v", "recorded_at": "r", "summary": "s",
    "typed_output_type": "CandidateRanking", "typed_output": {"score": "0.123456789"},
    "supersedes_id": None, "metrics": {"m": "1.234567891"}, "evidence": [{"evidence_id": "e1"}],
    "limitations": ["L1"],
}
_SNAP = {"snapshot_id": "snap-1", "content_digest": "d", "observed_at": "o", "quality": "COMPLETE",
         "payload": {"candidates": [{"symbol": f"S{i}"} for i in range(7)] + ["junk"]}}


class _DB:
    async def table_stats(self):
        return {"tables": {"intelligence": 3, "snapshots": 2}, "file_size_mb": 1.5}


def _fakes(monkeypatch, *, with_records=True):
    class Intel:
        def __init__(self, db):
            pass

        async def list(self, **kw):
            if with_records and kw["skill_name"] in ("opportunity-ranking", "market-regime"):
                status = "COMPLETE" if kw["skill_name"] == "opportunity-ranking" else "INSUFFICIENT_DATA"
                return [{**_REC, "status": status, "intelligence_id": kw["skill_name"]}]
            return []

    class Snap:
        def __init__(self, db):
            pass

        async def list(self, **kw):
            return [_SNAP] if with_records else []

    monkeypatch.setattr(session_mod, "IntelligenceRepo", Intel)
    monkeypatch.setattr(session_mod, "SnapshotRepo", Snap)
    monkeypatch.setattr(session_mod, "get_duck", lambda: _DB())


def test_round_decimals():
    assert session_mod._round_decimals({"a": ["0.123456789", "1.5", "abc", 3]}) == {"a": ["0.1235", "1.5", "abc", 3]}
    assert session_mod._round_decimals("12345678901") == "12345678901"   # no '.' → untouched


async def test_today_with_records_evidence_and_alerts_failure(monkeypatch):
    _fakes(monkeypatch)
    from alt_agi.ops import alerts as alerts_mod

    async def boom(*a, **k):
        raise RuntimeError("alerts down")

    monkeypatch.setattr(alerts_mod, "summary", boom)
    body = await session_mod.session_today(strategy_id="ALT-ORB-01", environment="paper",
                                           include_evidence=True, include_metrics=True, _auth=None)
    assert body["alerts"] == {"error": "unavailable"}
    rank = body["skills"]["opportunity-ranking"]
    assert rank["typed_output"] == {"score": "0.1235"} and rank["metrics"] == {"m": "1.2346"}
    assert rank["evidence"] == [{"evidence_id": "e1"}] and rank["limitations"] == ["L1"]
    assert body["readiness"]["ranking_ready"] is True
    assert body["readiness"]["complete_skills"] == ["opportunity-ranking"]
    assert body["readiness"]["skills_total"] == len(session_mod._SKILL_ORDER)
    assert body["candidates"]["candidate_count"] == 8
    assert body["candidates"]["top_symbols"] == ["S0", "S1", "S2", "S3", "S4"]
    assert body["db"] == {"intelligence_records": 3, "snapshot_records": 2, "file_size_mb": 1.5}


async def test_today_environment_forbidden():
    with pytest.raises(EnvironmentForbidden) as exc:
        await session_mod.session_today(strategy_id="X", environment="live", include_evidence=False,
                                        include_metrics=True, _auth=PAPER_ONLY)
    assert exc.value.status_code == 403


async def test_history_with_records(monkeypatch):
    _fakes(monkeypatch)
    body = await session_mod.session_history(session_date="2026-12-15", strategy_id="ALT-ORB-01",
                                             environment="paper", include_evidence=True,
                                             include_metrics=True, _auth=None)
    assert set(body) == {"session_date", "strategy_id", "environment", "as_of", "readiness", "candidates", "skills"}
    assert body["session_date"] == "2026-12-15"
    rank = body["skills"]["opportunity-ranking"]
    assert rank["has_record"] and rank["evidence"] and rank["limitations"] == ["L1"]
    assert rank["metrics"] == {"m": "1.2346"}
    assert body["skills"]["market-regime"]["status"] == "INSUFFICIENT_DATA"
    assert body["skills"]["portfolio-analysis"] == {"has_record": False, "status": None}
    assert body["readiness"]["ranking_ready"] is True
    assert "market-regime" not in body["readiness"]["missing_skills"]
    assert body["candidates"]["available"] and body["candidates"]["snapshot_id"] == "snap-1"


async def test_history_without_records_or_metrics(monkeypatch):
    _fakes(monkeypatch, with_records=False)
    body = await session_mod.session_history(session_date="2026-12-15", strategy_id="ALT-ORB-01",
                                             environment="paper", include_evidence=False,
                                             include_metrics=False, _auth=None)
    assert body["candidates"] == {"available": False}
    assert body["readiness"]["ranking_ready"] is False
    assert body["readiness"]["missing_skills"] == session_mod._SKILL_ORDER


async def test_history_environment_forbidden():
    with pytest.raises(EnvironmentForbidden) as exc:
        await session_mod.session_history(session_date="2026-12-15", strategy_id="X", environment="live",
                                          include_evidence=False, include_metrics=True, _auth=PAPER_ONLY)
    assert exc.value.status_code == 403


# ── sse_event_visible ───────────────────────────────────────────────────────

def test_sse_event_visibility_rules():
    vis = session_mod.sse_event_visible
    assert vis(PAPER_ONLY, {"data": "not-a-dict"}) is True
    assert vis(PAPER_ONLY, {"data": {"source_type": "PUBLIC_OBSERVATION"}}) is True
    assert vis(PAPER_ONLY, {"data": {"source_type": "LIVE_ACTUAL", "environment": "live"}}) is False
    assert vis(PAPER_ONLY, {"data": {"environment": "live"}}) is False
    assert vis(PAPER_ONLY, {"data": {"environment": "paper"}}) is True
    assert vis(PAPER_ONLY, {"data": {}}) is True
    assert vis(None, {"data": {"source_type": "LIVE_ACTUAL"}}) is True


# ── SSE generator ───────────────────────────────────────────────────────────

async def _stream(**kw):
    args = {"strategy_id": "ALT-ORB-01", "event_types": None, "last_event_id": None,
            "last_event_id_header": None, "_auth": PAPER_ONLY}
    args.update(kw)
    resp = await session_mod.session_stream(**args)
    assert resp.media_type == "text/event-stream"
    assert resp.headers["cache-control"] == "no-cache" and resp.headers["x-accel-buffering"] == "no"
    return resp.body_iterator


async def test_stream_replays_from_header_skips_invisible_and_dedups():
    e1 = event_bus.publish_nowait("intelligence_published", {"environment": "paper"}, "ALT-ORB-01")
    event_bus.publish_nowait("intelligence_published", {"source_type": "LIVE_ACTUAL", "environment": "live"},
                             "ALT-ORB-01")
    e3 = event_bus.publish_nowait("pipeline_complete", {}, "ALT-ORB-01")
    it = await _stream(last_event_id_header=f" {e1['id'] - 1} ")
    first = await it.__anext__()
    assert first.startswith(f"id: {e1['id']}\nevent: intelligence_published\n")
    third = await it.__anext__()                      # the live event is filtered out
    assert third.startswith(f"id: {e3['id']}\nevent: pipeline_complete\n")
    assert await it.__anext__() == "retry: 3000\n\n"
    # live delivery: an invisible event is skipped, a visible one delivered
    event_bus.publish_nowait("intelligence_published", {"environment": "live"}, "ALT-ORB-01")
    e5 = event_bus.publish_nowait("pipeline_error", {"error": "x"}, "ALT-ORB-01")
    live = await asyncio.wait_for(it.__anext__(), 2)
    assert live.startswith(f"id: {e5['id']}\nevent: pipeline_error\n")
    assert json.loads(live.split("data: ", 1)[1])["data"] == {"error": "x"}
    await it.aclose()
    assert event_bus.subscriber_count() == 0


async def test_stream_bad_resume_header_is_ignored():
    event_bus.publish_nowait("pipeline_complete", {}, "ALT-ORB-01")
    it = await _stream(last_event_id_header="not-a-number")
    assert await it.__anext__() == "retry: 3000\n\n"     # no replay
    await it.aclose()


async def test_stream_connection_limit(monkeypatch):
    monkeypatch.setattr(event_bus, "subscribe", lambda **kw: None)
    it = await _stream()
    msg = await it.__anext__()
    assert msg.startswith("event: error\n") and "Connection limit reached" in msg
    with pytest.raises(StopAsyncIteration):
        await it.__anext__()


async def test_stream_dropped_subscriber_gets_resync():
    it = await _stream(event_types="pipeline_complete")
    assert await it.__anext__() == "retry: 3000\n\n"
    (q, _sid, etypes), = list(event_bus.bus().subscribers)
    assert etypes == frozenset({"pipeline_complete"})
    q.dropped = True
    msg = await asyncio.wait_for(it.__anext__(), 2)
    assert msg.startswith("event: resync\n")
    assert json.loads(msg.split("data: ", 1)[1]) == {"reason": "subscriber_too_slow", "last_event_id": 0}


async def test_stream_skips_already_replayed_events_and_heartbeats(monkeypatch):
    fake_asyncio = types.SimpleNamespace(**{k: getattr(asyncio, k) for k in dir(asyncio) if not k.startswith("__")})
    real_wait = asyncio.wait_for

    async def short_wait(aw, timeout):
        return await real_wait(aw, 0.05)

    fake_asyncio.wait_for = short_wait
    monkeypatch.setattr(session_mod, "asyncio", fake_asyncio)
    it = await _stream(last_event_id=10**9)              # everything <= this counts as already sent
    assert await it.__anext__() == "retry: 3000\n\n"
    event_bus.publish_nowait("pipeline_complete", {}, "ALT-ORB-01")
    hb = await asyncio.wait_for(it.__anext__(), 2)      # old event skipped → heartbeat
    assert hb.startswith("event: heartbeat\n")
    payload = json.loads(hb.split("data: ", 1)[1])
    assert payload["type"] == "heartbeat" and payload["subscribers"] == 1
    await it.aclose()
