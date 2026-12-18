"""Characterization: the pipeline poll's scheduling decisions over full ET trading days.

Frozen-clock replay of the production poll cadence (one ``_poll_and_run`` every
PIPELINE_POLL_INTERVAL_SECONDS = 30 s) from 07:00 to 16:30 ET with every skill faked.
The recorded timeline — which job fired at which ET instant — pins today's behaviour
(premarket windows, early/late slots, the 120 s regime retry spacing, the 5-min halt
re-check slots up to the early-close-aware close, the 09:35–10:00 import window, the
chain window closing at the session close, holidays, and a process restart mid-day) so
that moving the runtime state / loop into the scheduler cannot change it.
"""

from __future__ import annotations

import asyncio
import threading
from datetime import datetime, timedelta, UTC
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest

import alt_agi.pipeline.runner as runner_mod

ET = ZoneInfo("America/New_York")
POLL = timedelta(seconds=30)


class _Clock:
    current: datetime = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)


class _FrozenDT(datetime):
    @classmethod
    def now(cls, tz=None):  # type: ignore[override]
        cur = _Clock.current
        return cur.astimezone(tz) if tz is not None else cur.replace(tzinfo=None)


class _World:
    """Fake skill runner + REST store shared by every DeterministicSkillRunner instance."""

    def __init__(self) -> None:
        self.events: list[tuple[str, str]] = []
        self.lock = threading.Lock()
        self.scan: dict[str, Any] | None = None
        self.regime_ok_from: datetime | None = None

    def log(self, name: str) -> None:
        with self.lock:
            self.events.append((name, _Clock.current.astimezone(ET).strftime("%H:%M:%S")))


def _make_runner(world: _World):
    class FakeRunner:
        def __init__(self, **kw: Any) -> None:
            self.kw = kw

        def run_premarket_scan(self, refresh: bool = False) -> dict[str, Any]:
            world.log("scan:late" if refresh else "scan:early")
            world.scan = {
                "status": "COMPLETE",
                "metrics": {"scan_slot": "late" if refresh else "early", "min_price": 5.0},
                "typed_output": {"candidates": [{"symbol": "AAA", "close": 20.0}]},
            }
            return {"created": True, "intelligence_id": "scan"}

        def run_market_regime(self) -> dict[str, Any]:
            world.log("regime")
            ok = world.regime_ok_from is None or _Clock.current >= world.regime_ok_from
            return {"created": True, "status": "COMPLETE" if ok else "INSUFFICIENT_DATA"}

        def run_event_calendar(self, refresh: bool = False) -> dict[str, Any]:
            world.log("calendar:late" if refresh else "calendar:early")
            return {"created": True, "status": "COMPLETE"}

        def run_eligibility(self) -> dict[str, Any]:
            world.log("eligibility")
            return {"created": False, "status": "COMPLETE"}

        def run_eligibility_halt_refresh(self) -> dict[str, Any]:
            world.log("halt_refresh")
            return {"created": False}

        def cancel(self) -> None:
            pass

    return FakeRunner


@pytest.fixture
def world(monkeypatch):
    w = _World()
    monkeypatch.setattr(runner_mod, "datetime", _FrozenDT)
    monkeypatch.setattr(
        runner_mod, "session_date_et", lambda now=None: _Clock.current.astimezone(ET).date().isoformat()
    )
    epoch = datetime(2026, 1, 1, tzinfo=UTC)
    monkeypatch.setattr(runner_mod, "time", SimpleNamespace(monotonic=lambda: (_Clock.current - epoch).total_seconds()))
    monkeypatch.setattr(runner_mod, "DeterministicSkillRunner", _make_runner(w))
    monkeypatch.setattr(runner_mod.settings, "BACKEND_BASE_URL", "http://backend:8000")

    async def _api_get(base, headers, path, params, timeout):
        if path == "/v1/snapshots":
            w.log("chain:list")
            return 200, {"items": []}
        if path == "/v1/intelligence" and params.get("typed_output_type") == "PremktScanResult":
            return 200, {"items": [w.scan] if w.scan else []}
        return 200, {"items": []}

    monkeypatch.setattr(runner_mod, "api_get", _api_get)

    async def _import(today: str) -> int:
        w.log("auto_import")
        return 1

    monkeypatch.setattr(runner_mod.backend_import, "import_session_candidates", _import)

    spawned: list[asyncio.Task] = []

    def _spawn(coro):
        task = asyncio.ensure_future(coro)
        spawned.append(task)
        return task

    monkeypatch.setattr("alt_agi.events.spawn", _spawn)
    w.spawned = spawned  # type: ignore[attr-defined]
    return w


async def _replay(world: _World, day: str, start: str = "07:00", end: str = "16:30", *, restart_at: str | None = None):
    from tests.conftest import reset_module_runtime_state

    y, m, d = (int(x) for x in day.split("-"))
    hh, mm = (int(x) for x in start.split(":"))
    t = datetime(y, m, d, hh, mm, tzinfo=ET)
    eh, em = (int(x) for x in end.split(":"))
    stop = datetime(y, m, d, eh, em, tzinfo=ET)
    restart = None
    if restart_at:
        rh, rm = (int(x) for x in restart_at.split(":"))
        restart = datetime(y, m, d, rh, rm, tzinfo=ET)
    while t <= stop:
        _Clock.current = t.astimezone(UTC)
        if restart is not None and t >= restart:
            reset_module_runtime_state()  # process restart: all in-memory runtime state lost
            world.log("RESTART")
            restart = None
        await runner_mod._poll_and_run()
        while world.spawned:  # type: ignore[attr-defined]
            await world.spawned.pop(0)  # type: ignore[attr-defined]
        t += POLL


def _summary(events: list[tuple[str, str]]) -> dict[str, tuple[str, str, int]]:
    out: dict[str, list[str]] = {}
    for name, at in events:
        out.setdefault(name, []).append(at)
    return {k: (v[0], v[-1], len(v)) for k, v in sorted(out.items())}


def _times(events: list[tuple[str, str]], name: str) -> list[str]:
    return [at for n, at in events if n == name]


async def test_regular_session_timeline(world):
    world.regime_ok_from = datetime(2026, 12, 16, 8, 4, tzinfo=ET)  # Yahoo flaky until 08:04
    await _replay(world, "2026-12-16")
    ev = world.events
    assert _summary(ev) == {
        "auto_import": ("09:35:00", "09:35:00", 1),
        "calendar:early": ("08:00:00", "08:00:00", 1),
        "calendar:late": ("09:15:00", "09:15:00", 1),
        "chain:list": ("07:00:00", "15:59:30", 1080),
        "eligibility": ("09:15:00", "09:28:00", 27),
        "halt_refresh": ("09:30:00", "15:55:00", 78),
        "regime": ("08:00:00", "08:04:00", 3),
        "scan:early": ("08:00:00", "08:00:00", 1),
        "scan:late": ("09:15:00", "09:15:00", 1),
    }
    # INSUFFICIENT_DATA regime retried no sooner than every 120 s until COMPLETE
    assert _times(ev, "regime") == ["08:00:00", "08:02:00", "08:04:00"]
    # same-poll ordering: import → scan → regime → calendar → eligibility (+ halt check) → chain
    first_poll = [n for n, at in ev if at == "08:00:00"]
    assert first_poll == ["scan:early", "regime", "calendar:early", "chain:list"]
    late = [n for n, at in ev if at == "09:15:00"]
    assert late == ["scan:late", "calendar:late", "eligibility", "chain:list"]
    at_935 = [n for n, at in ev if at == "09:35:00"]
    # the halt re-check is spawned in the background: it never delays the chain poll
    assert at_935 == ["auto_import", "chain:list", "halt_refresh"]


async def test_event_calendar_waits_for_scan_until_0845(world, monkeypatch):
    calls = {"n": 0}

    def _broken_scan(self, refresh=False):
        calls["n"] += 1
        raise RuntimeError("tradingview down")

    monkeypatch.setattr(runner_mod.DeterministicSkillRunner, "run_premarket_scan", _broken_scan)
    await _replay(world, "2026-12-16", "07:59", "09:20")
    assert _times(world.events, "calendar:early") == ["08:45:00"]
    assert _times(world.events, "calendar:late") == ["09:15:00"]
    assert calls["n"] == 161  # a failed scan is retried every poll 08:00–09:20


async def test_early_close_day_timeline(world):
    # Friday after Thanksgiving: NYSE closes 13:00 ET
    await _replay(world, "2026-11-27")
    assert _summary(world.events) == {
        "auto_import": ("09:35:00", "09:35:00", 1),
        "calendar:early": ("08:00:00", "08:00:00", 1),
        "calendar:late": ("09:15:00", "09:15:00", 1),
        "chain:list": ("07:00:00", "12:59:30", 720),
        "eligibility": ("09:15:00", "09:28:00", 27),
        "halt_refresh": ("09:30:00", "12:55:00", 42),
        "regime": ("08:00:00", "08:00:00", 1),
        "scan:early": ("08:00:00", "08:00:00", 1),
        "scan:late": ("09:15:00", "09:15:00", 1),
    }


@pytest.mark.parametrize("day", ["2026-12-25", "2026-12-19"])  # Christmas (holiday), Saturday
async def test_non_trading_day_does_nothing(world, day):
    await _replay(world, day)
    assert world.events == []


async def test_restart_mid_day(world):
    await _replay(world, "2026-12-16", "07:59", "10:05", restart_at="09:20")
    ev = world.events
    after = ev[ev.index(("RESTART", "09:20:00")) + 1 :]
    # The scan is derived from the store (late record exists → not re-run); the regime,
    # event-calendar de-dup state is in memory, so they run again once after the restart.
    assert _summary(after) == {
        "auto_import": ("09:35:00", "09:35:00", 1),
        "calendar:late": ("09:20:00", "09:20:00", 1),
        "chain:list": ("09:20:00", "10:05:00", 91),
        "eligibility": ("09:20:00", "09:28:00", 17),
        "halt_refresh": ("09:30:00", "10:05:00", 8),
        "regime": ("09:20:00", "09:20:00", 1),
    }


async def test_auto_import_retries_until_something_imported(world, monkeypatch):
    n = {"calls": 0}

    async def _import(today):
        n["calls"] += 1
        world.log("auto_import")
        return 0 if n["calls"] < 3 else 2

    monkeypatch.setattr(runner_mod.backend_import, "import_session_candidates", _import)
    await _replay(world, "2026-12-16", "09:34", "10:10")
    assert _times(world.events, "auto_import") == ["09:35:00", "09:35:30", "09:36:00"]
