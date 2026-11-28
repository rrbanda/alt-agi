"""Unit tests for the in-memory event bus."""
from __future__ import annotations

import asyncio
import pytest
from alt_agi import events


@pytest.fixture(autouse=True)
def clear_bus():
    """Reset event bus state between tests."""
    events._subscribers.clear()
    events._EVENT_HISTORY.clear()
    # Reset counter for reproducibility — not possible to reset itertools.count,
    # but history_since uses relative IDs so it's fine.
    yield
    events._subscribers.clear()
    events._EVENT_HISTORY.clear()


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
