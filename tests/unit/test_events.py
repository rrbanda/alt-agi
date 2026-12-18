"""Unit tests for the in-memory event bus."""
from __future__ import annotations

import asyncio
import pytest
from alt_agi import events


@pytest.fixture(autouse=True)
def clear_bus():
    """Reset event bus state between tests."""
    events.bus().subscribers.clear()
    events.bus().history.clear()
    # Reset counter for reproducibility — not possible to reset itertools.count,
    # but history_since uses relative IDs so it's fine.
    yield
    events.bus().subscribers.clear()
    events.bus().history.clear()


@pytest.mark.asyncio
async def test_publish_delivers_to_subscriber():
    """Published event is received by a subscribed queue."""
    q = events.subscribe()
    assert q is not None
    await events.publish("heartbeat", {"msg": "ping"})
    event = q.get_nowait()
    assert event["type"] == "heartbeat"
    assert event["data"]["msg"] == "ping"


@pytest.mark.asyncio
async def test_publish_filters_by_strategy():
    """Subscriber filtered to strategy A does not receive strategy B events."""
    q = events.subscribe(strategy_id="STRATEGY-A")
    await events.publish("intelligence_published", {"x": 1}, strategy_id="STRATEGY-B")
    with pytest.raises(asyncio.QueueEmpty):
        q.get_nowait()


@pytest.mark.asyncio
async def test_publish_strategy_none_reaches_all():
    """Event with strategy_id=None reaches subscribers filtered to any strategy."""
    q = events.subscribe(strategy_id="STRATEGY-A")
    await events.publish("heartbeat", {"x": 1}, strategy_id=None)
    event = q.get_nowait()
    assert event["type"] == "heartbeat"


@pytest.mark.asyncio
async def test_unsubscribe_removes_queue():
    """After unsubscribe, queue no longer receives events."""
    q = events.subscribe()
    events.unsubscribe(q)
    await events.publish("heartbeat", {"x": 1})
    with pytest.raises(asyncio.QueueEmpty):
        q.get_nowait()


@pytest.mark.asyncio
async def test_history_replay():
    """Events are stored in ring buffer and returned by history_since."""
    q = events.subscribe()
    await events.publish("intelligence_published", {"id": "test-001"}, strategy_id="S1")
    # Get the event to find its id
    event = q.get_nowait()
    event_id = event["id"]
    history = events.history_since(event_id - 1, strategy_id="S1", event_types=None)
    assert len(history) >= 1
    assert history[-1]["type"] == "intelligence_published"


@pytest.mark.asyncio
async def test_subscriber_count():
    """subscriber_count() returns accurate count."""
    assert events.subscriber_count() == 0
    q1 = events.subscribe()
    q2 = events.subscribe()
    assert events.subscriber_count() == 2
    events.unsubscribe(q1)
    assert events.subscriber_count() == 1
    events.unsubscribe(q2)
    assert events.subscriber_count() == 0


@pytest.mark.asyncio
async def test_dead_subscriber_pruned_on_publish():
    """Full queue subscriber is pruned on next publish."""
    q = events.subscribe()
    # Fill the queue to capacity (100 items)
    for i in range(100):
        try:
            q.put_nowait({"id": i, "type": "heartbeat", "ts": "", "strategy_id": None, "data": {}})
        except asyncio.QueueFull:
            break
    # Next publish should prune this subscriber (queue is full)
    await events.publish("heartbeat", {})
    # Subscriber has been pruned
    assert events.subscriber_count() == 0


@pytest.mark.asyncio
async def test_intelligence_superseded_is_a_known_event_type():
    """intelligence_superseded was missing from _EVENT_TYPES and silently dropped."""
    q = events.subscribe()
    await events.publish("intelligence_superseded", {"intelligence_id": "b", "supersedes_id": "a"})
    event = q.get_nowait()
    assert event["type"] == "intelligence_superseded"
    assert event["data"]["supersedes_id"] == "a"


@pytest.mark.asyncio
async def test_dropped_subscriber_is_flagged():
    q = events.subscribe()
    for _ in range(events._QUEUE_SIZE):
        events.publish_nowait("heartbeat", {})
    assert q.dropped is False
    events.publish_nowait("heartbeat", {})  # overflow
    assert q.dropped is True
    assert events.subscriber_count() == 0


@pytest.mark.asyncio
async def test_spawn_keeps_reference_until_done():
    gate = asyncio.Event()

    async def _work():
        await gate.wait()
        return 42

    task = events.spawn(_work())
    assert task in events.bus().background_tasks
    gate.set()
    assert await task == 42
    await asyncio.sleep(0)
    assert task not in events.bus().background_tasks


async def _open_stream(**kwargs):
    from alt_agi.api.session import session_stream
    params = {"strategy_id": "S1", "event_types": None, "last_event_id": None,
              "last_event_id_header": None, "_auth": None}
    params.update(kwargs)
    resp = await session_stream(**params)
    return resp.body_iterator


@pytest.mark.asyncio
async def test_stream_terminates_with_resync_when_dropped():
    """A dropped slow consumer used to heartbeat forever with no events."""
    it = await _open_stream()
    assert (await it.__anext__()).startswith("retry:")
    (q, _, _), = list(events.bus().subscribers)
    for _ in range(events._QUEUE_SIZE + 1):
        events.publish_nowait("heartbeat", {}, strategy_id="S1")
    assert q.dropped is True
    chunks = []
    async for chunk in it:  # drains queued events, then must end
        chunks.append(chunk)
    assert chunks[-1].startswith("event: resync")
    assert '"reason": "subscriber_too_slow"' in chunks[-1]


@pytest.mark.asyncio
async def test_stream_replays_from_last_event_id_header():
    first = events.publish_nowait("pipeline_started", {"n": 1}, strategy_id="S1")
    events.publish_nowait("pipeline_started", {"n": 2}, strategy_id="S1")
    events.publish_nowait("pipeline_started", {"n": 3}, strategy_id="S1")
    it = await _open_stream(last_event_id_header=str(first["id"]))
    replayed = [await it.__anext__(), await it.__anext__()]
    assert '"n": 2' in replayed[0] and '"n": 3' in replayed[1]
    assert (await it.__anext__()).startswith("retry:")
    await it.aclose()


def test_sse_visibility_filters_account_events_for_restricted_principals():
    """A paper-only principal must not receive LIVE_ACTUAL intelligence events."""
    from alt_agi.api.auth import Principal

    paper_only = Principal("alt-ui", frozenset({"read"}), environments=frozenset({"paper"}))
    unrestricted = Principal("dash", frozenset({"read"}))
    live_ev = {"data": {"source_type": "LIVE_ACTUAL", "environment": "live"}}
    paper_ev = {"data": {"source_type": "PAPER_ACTUAL", "environment": "paper"}}
    public_ev = {"data": {"source_type": "PUBLIC_OBSERVATION", "environment": "public"}}
    assert not paper_only.can_access_record(live_ev["data"]["source_type"], live_ev["data"]["environment"])
    assert paper_only.can_access_record(paper_ev["data"]["source_type"], paper_ev["data"]["environment"])
    assert paper_only.can_access_record(public_ev["data"]["source_type"], public_ev["data"]["environment"])
    assert unrestricted.can_access_record("LIVE_ACTUAL", "live")


def test_sse_pipeline_events_filtered_by_token_environments():
    from alt_agi.api.auth import Principal
    from alt_agi.api.session import sse_event_visible

    paper_only = Principal("alt-ui", frozenset({"read"}), environments=frozenset({"paper"}))
    unrestricted = Principal("dash", frozenset({"read"}))
    live_pipe = {"type": "pipeline_started",
                 "data": {"snapshot_id": "s", "environment": "live", "source_type": "LIVE_ACTUAL"}}
    paper_pipe = {"type": "pipeline_complete",
                  "data": {"snapshot_id": "s", "environment": "paper", "source_type": "PAPER_ACTUAL"}}
    env_only = {"type": "pipeline_error", "data": {"snapshot_id": "s", "environment": "live"}}
    hb = {"type": "heartbeat", "data": {}}
    assert not sse_event_visible(paper_only, live_pipe)
    assert not sse_event_visible(paper_only, env_only)
    assert sse_event_visible(paper_only, paper_pipe) and sse_event_visible(paper_only, hb)
    assert all(sse_event_visible(unrestricted, e) for e in (live_pipe, paper_pipe, env_only, hb))


@pytest.mark.asyncio
async def test_pipeline_events_carry_snapshot_environment(monkeypatch):
    from unittest.mock import patch

    import alt_agi.pipeline.runner as runner_mod
    from alt_agi import events as event_bus
    from alt_agi.config import settings
    from alt_agi.pipeline.deterministic import DeterministicSkillRunner

    monkeypatch.setattr(settings, "AGENT_URL", "")
    monkeypatch.setattr(settings, "PIPELINE_NEMOTRON_URL", "")
    runner_mod.shutdown_executor()
    snap = {"snapshot_id": "snap-live-1", "content_digest": "abcdef0123456789",
            "context": {"strategy_id": "ALT-ORB-LIVE", "environment": "live", "source_type": "LIVE_ACTUAL"},
            "payload": {"candidates": [{"symbol": "NVDA", "baseline_rank": 1}]}}
    published: list[tuple[str, dict]] = []
    real = event_bus.publish_nowait

    def spy(event_type, data, strategy_id=None):
        published.append((event_type, data))
        return real(event_type, data, strategy_id)
    monkeypatch.setattr(runner_mod.event_bus, "publish_nowait", spy)
    with patch.object(DeterministicSkillRunner, "run_market_regime", lambda self: {"created": True}), \
         patch.object(DeterministicSkillRunner, "run_catalyst_research", lambda self, s: {"created": True}), \
         patch.object(DeterministicSkillRunner, "run_opportunity_ranking",
                      lambda self, *a, **k: {"created": True, "typed_output": {"completeness": "COMPLETE"}}):
        await runner_mod._run_pipeline_for_snapshot(snap, "http://unused", "t", "2026-12-16")
    runner_mod.shutdown_executor()
    pipe = [(t, d) for t, d in published if t.startswith("pipeline_")]
    assert {t for t, _ in pipe} >= {"pipeline_started", "pipeline_step_started",
                                     "pipeline_step_complete", "pipeline_complete"}
    assert all(d["environment"] == "live" and d["source_type"] == "LIVE_ACTUAL" for _, d in pipe)


@pytest.mark.parametrize("etype", ["agent_run_started", "agent_run_finished", "agent_run_skipped"])
def test_agent_run_events_are_known_event_types(etype, caplog):
    """The agent tier publishes these; they were logged 'Unknown event type' and dropped."""
    q = events.subscribe()
    assert events.publish_nowait(etype, {"run_id": "agr_1", "skill": "session-debrief",
                                         "environment": "paper"}) is not None
    assert q.get_nowait()["type"] == etype
    assert "Unknown event type" not in caplog.text


def test_every_event_the_agent_tier_publishes_is_registered():
    import re
    from pathlib import Path
    import alt_agi.agent_tier.service as service
    published = {
        e
        for path in Path(service.__file__).parent.glob("*.py")
        for e in re.findall(r'_publish\("([a-z_]+)"', path.read_text())
    }
    assert published and published <= events._EVENT_TYPES
