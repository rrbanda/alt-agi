"""alt_agi.scheduler.core — the single background-job loop."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, UTC
from zoneinfo import ZoneInfo

import pytest

from alt_agi.scheduler import DailyAtET, Interval, Job, Retry, Scheduler

ET = ZoneInfo("America/New_York")


class _Clock:
    def __init__(self, start: datetime) -> None:
        self.t = start

    def now(self) -> datetime:
        return self.t


def _recorder(log: list, name: str, result=None, exc: Exception | None = None):
    async def run():
        log.append(name)
        if exc is not None:
            raise exc
        return result

    return run


async def test_group_runs_in_registration_order_and_on_start_once():
    clock = _Clock(datetime(2026, 12, 16, 21, 0, tzinfo=UTC))
    log: list[str] = []

    async def on_start():
        log.append("start")

    s = Scheduler(clock)
    trig = Interval(lambda: 60)
    s.add(Job("a", _recorder(log, "a"), trig, group="g", on_start=on_start))
    s.add(Job("b", _recorder(log, "b", exc=RuntimeError("b broke")), group="g"))
    s.add(Job("c", _recorder(log, "c"), group="g"))
    nxt = await s.tick(wait=True)
    assert log == ["start", "a", "b", "c"]  # b's failure does not skip c
    assert nxt == clock.t + timedelta(seconds=60)
    clock.t = nxt
    await s.tick(wait=True)
    assert log == ["start", "a", "b", "c", "a", "b", "c"]
    assert s.job_names == ["a", "b", "c"]


async def test_add_validates_names_and_triggers():
    s = Scheduler()
    s.add(Job("a", _recorder([], "a"), Interval(lambda: 1)))
    with pytest.raises(ValueError, match="duplicate"):
        s.add(Job("a", _recorder([], "a"), Interval(lambda: 1)))
    with pytest.raises(ValueError, match="needs a trigger"):
        s.add(Job("x", _recorder([], "x"), group="new"))


async def test_retry_overrides_trigger_and_idempotency_key_skips_done_runs():
    clock = _Clock(datetime(2026, 12, 16, 21, 0, tzinfo=UTC))
    log: list[str] = []
    results = [Retry(600), None, None]

    async def run():
        log.append(clock.t.isoformat())
        return results.pop(0)

    s = Scheduler(clock)
    s.add(Job("j", run, Interval(lambda: 5), idempotency_key=lambda now: "same-day"))
    nxt = await s.tick(wait=True)
    assert nxt == clock.t + timedelta(seconds=600)  # Retry, key not recorded
    clock.t = nxt
    nxt = await s.tick(wait=True)
    assert len(log) == 2 and nxt == clock.t + timedelta(seconds=5)  # done → key recorded
    clock.t = nxt
    await s.tick(wait=True)
    assert len(log) == 2  # same key already completed → skipped


def test_daily_at_et_skips_holidays_and_announces():
    seen: list[datetime] = []
    trig = DailyAtET(lambda: "16:30", announce=seen.append)
    # Wed 2026-12-23 17:00 ET → Thu 12-24 (early close day, still 16:30) → skip Fri holiday + weekend
    t1 = trig.first(datetime(2026, 12, 23, 22, 0, tzinfo=UTC))
    assert t1 == datetime(2026, 12, 24, 16, 30, tzinfo=ET)
    t2 = trig.next(t1)
    assert t2 == datetime(2026, 12, 28, 16, 30, tzinfo=ET)
    assert seen == [t1, t2]
    # never sooner than min_wait_seconds
    near = datetime(2026, 12, 28, 16, 29, 59, 900000, tzinfo=ET)
    assert trig.next(near) == near + timedelta(seconds=1)


async def test_real_loop_runs_one_in_flight_and_stop_cancels(caplog):
    caplog.set_level(logging.ERROR, logger="alt_agi.scheduler.core")
    started = asyncio.Event()
    release = asyncio.Event()
    runs = {"slow": 0, "fast": 0}

    async def slow():
        runs["slow"] += 1
        started.set()
        await release.wait()

    async def fast():
        runs["fast"] += 1

    s = Scheduler()
    s.add(Job("slow", slow, Interval(lambda: 0)))
    s.add(Job("fast", fast, Interval(lambda: 0.01)))
    await s.start()
    await asyncio.wait_for(started.wait(), 1)
    await asyncio.sleep(0.1)
    assert runs["slow"] == 1  # never overlaps itself
    assert runs["fast"] >= 3  # a slow job never blocks the others
    await s.stop()  # cancels the in-flight slow run
    n = runs["fast"]
    await asyncio.sleep(0.05)
    assert runs["fast"] == n
    assert not [r for r in caplog.records if "stopped" in r.getMessage()]


async def test_unhandled_job_error_is_logged_and_loop_continues(caplog):
    caplog.set_level(logging.ERROR, logger="alt_agi.scheduler.core")
    clock = _Clock(datetime(2026, 12, 16, 21, 0, tzinfo=UTC))
    s = Scheduler(clock)
    s.add(Job("boom", _recorder([], "boom", exc=ValueError("bad")), Interval(lambda: 1)))
    nxt = await s.tick(wait=True)
    assert nxt == clock.t + timedelta(seconds=1)
    assert [r.getMessage() for r in caplog.records] == ["scheduler: job boom raised"]


def test_build_scheduler_registers_the_enabled_jobs(monkeypatch):
    from alt_agi.config import settings
    from alt_agi.scheduler.jobs import build_scheduler

    agent = [
        "agent.gateway_probe",
        "agent.metrics",
        "experiments.claim_expiry",
        "agent.post_close_import",
        "agent.schedule",
    ]
    monkeypatch.setattr(settings, "PIPELINE_ENABLED", False)
    assert build_scheduler(lambda: None, file_db=False).job_names == [
        "ops.freshness_monitor",
        "profile.pre_open_checks",
        "profile.checks",
        *agent,
    ]
    monkeypatch.setattr(settings, "PIPELINE_ENABLED", True)
    monkeypatch.setattr(settings, "BACKUP_SCHEDULE_ENABLED", True)
    monkeypatch.setattr(settings, "PURGE_SCHEDULE_ENABLED", True)
    assert build_scheduler(lambda: None, file_db=True).job_names == [
        "backup",
        "purge",
        "ops.freshness_monitor",
        "profile.pre_open_checks",
        "profile.checks",
        "pipeline.poll",
        *agent,
    ]
    monkeypatch.setattr(settings, "BACKUP_SCHEDULE_ENABLED", False)
    monkeypatch.setattr(settings, "PURGE_SCHEDULE_ENABLED", False)
    assert "backup" not in build_scheduler(lambda: None, file_db=True).job_names


async def test_lifespan_owns_the_scheduler_on_app_state(monkeypatch):
    from alt_agi.main import app, lifespan
    from alt_agi.ops import freshness
    from alt_agi.runtime import get_runtime

    ticks: list[str] = []

    async def _tick(get_db):
        ticks.append("freshness")

    monkeypatch.setattr(freshness, "monitor_tick", _tick)
    async with lifespan(app):
        assert app.state.runtime is get_runtime()
        sched = get_runtime().scheduler
        assert sched is not None and "ops.freshness_monitor" in sched.job_names
        for _ in range(50):
            if ticks:
                break
            await asyncio.sleep(0.01)
    assert ticks == ["freshness"]
    assert get_runtime().scheduler is None


async def test_bad_trigger_disables_only_that_job(caplog):
    caplog.set_level(logging.ERROR, logger="alt_agi.scheduler.core")
    clock = _Clock(datetime(2026, 12, 16, 21, 0, tzinfo=UTC))
    log: list[str] = []
    s = Scheduler(clock)
    s.add(Job("bad", _recorder(log, "bad"), DailyAtET(lambda: "25:99")))
    s.add(Job("ok", _recorder(log, "ok"), Interval(lambda: 1)))
    nxt = await s.tick(wait=True)
    clock.t = nxt
    await s.tick(wait=True)
    assert log == ["ok", "ok"]
    assert s.next_runs()["bad"] is None
    assert [r.getMessage() for r in caplog.records] == ["scheduler: job bad disabled — trigger failed"]
