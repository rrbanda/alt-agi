"""In-memory async event bus for Server-Sent Events.

Design:
- Each SSE client gets its own asyncio.Queue (bounded, 100 events max).
- Events are published to all matching subscribers.
- Slow subscribers (full queues) are pruned on publish and flagged ``dropped`` so
  their stream terminates with a ``resync`` event instead of heartbeating forever;
  the client reconnects with Last-Event-ID and replays from the ring buffer.
- Last 50 events are kept in a ring buffer for reconnect replay (Last-Event-ID).
- ``publish_nowait`` is synchronous (no fire-and-forget task to lose); ``spawn``
  keeps strong references to genuine background tasks until they finish.
- No external broker needed — single-process DuckDB model matches single-process event bus.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, UTC
from typing import Any

from alt_agi.runtime import get_runtime

logger = logging.getLogger(__name__)


class SubscriberQueue(asyncio.Queue):
    """Per-subscriber queue. ``dropped`` is set when the bus evicts it as too slow."""

    def __init__(self, maxsize: int = 0) -> None:
        super().__init__(maxsize=maxsize)
        self.dropped = False


@dataclass
class EventBusState:
    """Subscribers, replay ring buffer, event ids and background tasks of this process
    (on ``alt_agi.runtime.AppRuntime``)."""

    history: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=50))
    counter: Iterator[int] = field(default_factory=lambda: itertools.count(1))
    subscribers: set[tuple[asyncio.Queue, str | None, frozenset[str] | None]] = field(default_factory=set)
    background_tasks: set[asyncio.Task] = field(default_factory=set)


def bus() -> EventBusState:
    """This process's event-bus state."""
    return get_runtime().slot(EventBusState)


_MAX_SUBSCRIBERS = 100
_QUEUE_SIZE = 100

_EVENT_TYPES = frozenset(
    {
        "intelligence_published",
        "intelligence_superseded",
        "pipeline_started",
        "pipeline_step_started",
        "pipeline_step_complete",
        "pipeline_complete",
        "pipeline_error",
        "generation_started",
        "generation_complete",
        "agent_run_started",
        "agent_run_finished",
        "agent_run_skipped",
        "ops_alert",
        "heartbeat",
    }
)


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _make_event(
    event_type: str,
    data: dict[str, Any],
    strategy_id: str | None = None,
) -> dict[str, Any]:
    st = bus()
    event_id = next(st.counter)
    event = {
        "id": event_id,
        "type": event_type,
        "strategy_id": strategy_id,
        "ts": _now_iso(),
        "data": data,
    }
    st.history.append(event)
    return event


def _matches(
    event: dict[str, Any],
    filter_strategy_id: str | None,
    filter_event_types: frozenset[str] | None,
) -> bool:
    if filter_strategy_id and event.get("strategy_id") not in (filter_strategy_id, None):
        return False
    if filter_event_types and event["type"] not in filter_event_types:
        return False
    return True


def publish_nowait(
    event_type: str,
    data: dict[str, Any],
    strategy_id: str | None = None,
) -> dict[str, Any] | None:
    """Publish an event to all matching subscribers synchronously.

    Delivery is a non-blocking ``put_nowait`` per subscriber, so there is no
    need to wrap this in a task. Returns the event, or None if the type is unknown.
    """
    if event_type not in _EVENT_TYPES:
        logger.warning("Unknown event type: %s", event_type)
        return None

    event = _make_event(event_type, data, strategy_id)
    dead: set = set()
    subscribers = bus().subscribers

    for sub in list(subscribers):
        q, fsid, fetypes = sub
        if not _matches(event, fsid, fetypes):
            continue
        try:
            q.put_nowait(event)
        except asyncio.QueueFull:
            dead.add(sub)
            if isinstance(q, SubscriberQueue):
                q.dropped = True
            logger.warning("SSE subscriber queue full — dropping slow subscriber")

    subscribers.difference_update(dead)
    return event


async def publish(
    event_type: str,
    data: dict[str, Any],
    strategy_id: str | None = None,
) -> None:
    """Async wrapper around :func:`publish_nowait` (kept for existing callers)."""
    publish_nowait(event_type, data, strategy_id)


def spawn(coro: Any) -> asyncio.Task:
    """Create a background task and hold a strong reference until it completes."""
    task = asyncio.get_running_loop().create_task(coro)
    tasks = bus().background_tasks
    tasks.add(task)

    def _done(t: asyncio.Task) -> None:
        tasks.discard(t)
        if not t.cancelled() and t.exception() is not None:
            logger.warning("background task failed: %s", t.exception())

    task.add_done_callback(_done)
    return task


def subscribe(
    strategy_id: str | None = None,
    event_types: list[str] | None = None,
) -> asyncio.Queue | None:
    """Register a new SSE subscriber. Returns None if at connection limit."""
    subscribers = bus().subscribers
    if len(subscribers) >= _MAX_SUBSCRIBERS:
        logger.warning("SSE subscriber limit (%d) reached", _MAX_SUBSCRIBERS)
        return None
    q = SubscriberQueue(maxsize=_QUEUE_SIZE)
    etypes = frozenset(event_types) if event_types else None
    subscribers.add((q, strategy_id, etypes))
    return q


def unsubscribe(q: asyncio.Queue) -> None:
    """Remove a subscriber."""
    subscribers = bus().subscribers
    to_remove = {sub for sub in subscribers if sub[0] is q}
    subscribers.difference_update(to_remove)


def history_since(
    last_event_id: int | None,
    strategy_id: str | None,
    event_types: frozenset | None,
) -> list[dict]:
    """Return buffered events since last_event_id for reconnect replay."""
    if last_event_id is None:
        return []
    return [e for e in bus().history if e["id"] > last_event_id and _matches(e, strategy_id, event_types)]


def subscriber_count() -> int:
    return len(bus().subscribers)


def history_size() -> int:
    return len(bus().history)
