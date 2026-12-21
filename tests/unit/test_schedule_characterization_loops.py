"""Characterization: cadence, ordering, error isolation and cancellation of every
background job (pipeline poll, agent tier, backup, purge, freshness monitor).

Each job runs on a virtual clock: time advances only while the job waits. Only the
``_drive_*`` harness functions know how a job is started; the expectations pin today's
production behaviour (sleep lengths, next-run instants across holidays / early-close
days, retry/backoff, log events) so the scheduler refactor cannot change them.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, UTC
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest

ET = ZoneInfo("America/New_York")


class Stop(BaseException):
    """Raised by a fake to end the drive (stands in for lifespan cancellation)."""


class Sim:
    def __init__(self, start: datetime) -> None:
        self.now = start.astimezone(UTC)
        self.events: list[tuple] = []

    def et(self) -> str:
        return self.now.astimezone(ET).strftime("%Y-%m-%d %H:%M:%S.%f")[:-4]

    async def sleep(self, seconds: float) -> None:
        self.events.append(("sleep", round(float(seconds), 3)))
        self.now += timedelta(seconds=float(seconds))
        await asyncio.sleep(0)


def _logs(caplog, *names: str) -> list[tuple[str, str, str]]:
    return [(r.name, r.levelname, r.getMessage()) for r in caplog.records if r.name in names]


# ── harness (the only part that knows how jobs are started) ──────────────────


class _SimClock:
    def __init__(self, sim: Sim) -> None:
        self.sim = sim

    def now(self) -> datetime:
        return self.sim.now


async def _drive(sim: Sim, jobs) -> None:
    """Run jobs on the production scheduler with a virtual clock: dispatch what is due,
    wait for it, then "sleep" (advance the clock) to the earliest next run."""
    from alt_agi.scheduler import Scheduler

    sched = Scheduler(clock=_SimClock(sim))
    for job in jobs:
        sched.add(job)
    try:
        while True:
            nxt = await sched.tick(wait=True)
            await sim.sleep((nxt - sim.now).total_seconds())
    except (asyncio.CancelledError, Stop):
        pass


async def _drive_pipeline_loop(sim: Sim, monkeypatch) -> None:
    from alt_agi.scheduler.jobs import pipeline_job

    await _drive(sim, [pipeline_job()])


async def _drive_agent_loop(sim: Sim, monkeypatch) -> None:
    from alt_agi.scheduler.jobs import agent_jobs

    await _drive(sim, agent_jobs())


async def _drive_backup_loop(sim: Sim, monkeypatch, at_et: str = "16:30") -> None:
    from alt_agi.config import settings
    from alt_agi.scheduler.jobs import backup_job

    from alt_agi.storage import backup

    monkeypatch.setattr(settings, "BACKUP_SCHEDULE_TIME_ET", at_et)
    # the regular cadence; the start-up catch-up is pinned in test_backup_catch_up.py
    monkeypatch.setattr(backup, "missed_backup_slot", lambda *_a: False)
    await _drive(sim, [backup_job(lambda: "db")])


async def _drive_purge_loop(sim: Sim, monkeypatch, at_et: str = "16:45") -> None:
    from alt_agi.config import settings
    from alt_agi.scheduler.jobs import purge_job

    monkeypatch.setattr(settings, "PURGE_SCHEDULE_TIME_ET", at_et)
    await _drive(sim, [purge_job(lambda: "db")])


async def _drive_freshness_loop(sim: Sim, monkeypatch) -> None:
    from alt_agi.scheduler.jobs import freshness_job

    await _drive(sim, [freshness_job(lambda: "db")])


# ── pipeline poll loop ───────────────────────────────────────────────────────


async def test_pipeline_loop_cadence_errors_and_cancel_during_poll(monkeypatch, caplog):
    import alt_agi.pipeline.runner as runner_mod

    caplog.set_level(logging.DEBUG, logger="alt_agi.pipeline.runner")
    sim = Sim(datetime(2026, 12, 16, 8, 0, tzinfo=ET))
    n = {"polls": 0}

    async def _poll(*, manual: bool = False):
        n["polls"] += 1
        sim.events.append(("poll", sim.et()))
        if n["polls"] == 2:
            raise RuntimeError("poll exploded")
        if n["polls"] == 4:
            raise asyncio.CancelledError

    monkeypatch.setattr(runner_mod, "_poll_and_run", _poll)
    await _drive_pipeline_loop(sim, monkeypatch)
    assert sim.events == [
        ("poll", "2026-12-16 08:00:00.00"),
        ("sleep", 30.0),
        ("poll", "2026-12-16 08:00:30.00"),
        ("sleep", 30.0),
        ("poll", "2026-12-16 08:01:00.00"),
        ("sleep", 30.0),
        ("poll", "2026-12-16 08:01:30.00"),
    ]
    st = runner_mod.get_status()
    assert st["enabled"] is False and st["last_error"] == "poll exploded" and st["total_errors"] == 1
    logs = _logs(caplog, "alt_agi.pipeline.runner")
    assert logs == [
        ("alt_agi.pipeline.runner", "INFO", "pipeline: runner started poll_interval=30s max_runtime=90s"),
        ("alt_agi.pipeline.runner", "ERROR", "pipeline: unhandled error in poll loop: poll exploded"),
        ("alt_agi.pipeline.runner", "INFO", "pipeline: runner cancelled — shutting down cleanly"),
    ]


async def test_pipeline_loop_cancel_while_idle_keeps_enabled(monkeypatch, caplog):
    """Cancellation between polls (the common case) logs nothing and leaves enabled=True."""
    import alt_agi.pipeline.runner as runner_mod

    caplog.set_level(logging.INFO, logger="alt_agi.pipeline.runner")
    sim = Sim(datetime(2026, 12, 16, 8, 0, tzinfo=ET))

    async def _poll(*, manual: bool = False):
        sim.events.append(("poll", sim.et()))

    async def _sleep(seconds):
        sim.events.append(("sleep", seconds))
        raise Stop

    monkeypatch.setattr(runner_mod, "_poll_and_run", _poll)
    monkeypatch.setattr(sim, "sleep", _sleep)
    await _drive_pipeline_loop(sim, monkeypatch)
    assert sim.events == [("poll", "2026-12-16 08:00:00.00"), ("sleep", 30)]
    assert runner_mod.get_status()["enabled"] is True
    assert [m for _, _, m in _logs(caplog, "alt_agi.pipeline.runner")] == [
        "pipeline: runner started poll_interval=30s max_runtime=90s"
    ]


# ── agent tier loop ──────────────────────────────────────────────────────────


@pytest.fixture
def agent_steps(monkeypatch):
    from alt_agi.agent_tier import gateway, post_close_import, service
    from alt_agi.agent_tier import value
    from alt_agi.storage import experiment_loop

    sim = Sim(datetime(2026, 12, 16, 16, 0, tzinfo=ET))
    behaviour: dict[str, Any] = {"raise": set(), "run_id": None}

    def _step(name):
        sim.events.append((name, sim.et()))
        if name in behaviour["raise"]:
            raise RuntimeError(f"{name} boom")

    async def stop_orphans():
        _step("orphans")
        return 0

    async def probe(**kw):
        _step("probe")
        return {"up": True}

    async def refresh_metrics():
        _step("metrics")

    class _Loop:
        def __init__(self, db):
            pass

        async def expire_claims(self, max_attempts):
            _step("claims")

    async def maybe_import():
        _step("import")

    async def maybe_start_scheduled(now_et=None):
        _step("schedule")
        return behaviour["run_id"]

    monkeypatch.setattr(service, "stop_orphans", stop_orphans)
    monkeypatch.setattr(gateway, "probe", probe)
    monkeypatch.setattr(value, "refresh_metrics", refresh_metrics)
    monkeypatch.setattr(experiment_loop, "ExperimentLoopRepo", _Loop)
    monkeypatch.setattr(service, "get_duck", lambda: None)
    monkeypatch.setattr(post_close_import, "maybe_import", maybe_import)
    monkeypatch.setattr(service, "maybe_start_scheduled", maybe_start_scheduled)
    return sim, behaviour


async def test_agent_loop_order_and_interval(agent_steps, monkeypatch, caplog):
    sim, behaviour = agent_steps
    behaviour["run_id"] = "agr_x"
    caplog.set_level(logging.INFO, logger="alt_agi.agent_tier.service")
    real_sleep = sim.sleep
    sleeps = {"n": 0}

    async def _sleep(seconds):
        await real_sleep(seconds)
        sleeps["n"] += 1
        if sleeps["n"] >= 2:
            raise Stop

    monkeypatch.setattr(sim, "sleep", _sleep)
    await _drive_agent_loop(sim, monkeypatch)
    assert sim.events == [
        ("orphans", "2026-12-16 16:00:00.00"),
        ("probe", "2026-12-16 16:00:00.00"),
        ("metrics", "2026-12-16 16:00:00.00"),
        ("claims", "2026-12-16 16:00:00.00"),
        ("import", "2026-12-16 16:00:00.00"),
        ("schedule", "2026-12-16 16:00:00.00"),
        ("sleep", 60.0),
        ("probe", "2026-12-16 16:01:00.00"),
        ("metrics", "2026-12-16 16:01:00.00"),
        ("claims", "2026-12-16 16:01:00.00"),
        ("import", "2026-12-16 16:01:00.00"),
        ("schedule", "2026-12-16 16:01:00.00"),
        ("sleep", 60.0),
    ]
    assert _logs(caplog, "alt_agi.agent_tier.service") == [
        ("alt_agi.agent_tier.service", "INFO", "agent_tier: scheduled run started run=agr_x"),
        ("alt_agi.agent_tier.service", "INFO", "agent_tier: scheduled run started run=agr_x"),
    ]


async def test_agent_loop_isolates_every_step_failure(agent_steps, monkeypatch, caplog):
    sim, behaviour = agent_steps
    behaviour["raise"] = {"orphans", "probe", "metrics", "claims", "import", "schedule"}
    caplog.set_level(logging.INFO, logger="alt_agi.agent_tier.service")

    async def _sleep(seconds):
        sim.events.append(("sleep", seconds))
        raise Stop

    monkeypatch.setattr(sim, "sleep", _sleep)
    await _drive_agent_loop(sim, monkeypatch)
    assert [e[0] for e in sim.events] == ["orphans", "probe", "metrics", "claims", "import", "schedule", "sleep"]
    assert [(lvl, msg) for _, lvl, msg in _logs(caplog, "alt_agi.agent_tier.service")] == [
        ("WARNING", "agent_tier: orphan sweep failed"),
        ("WARNING", "agent_tier: gateway probe error"),
        ("WARNING", "agent_tier: metrics refresh failed"),
        ("WARNING", "agent_tier: experiment claim expiry failed"),
        ("ERROR", "agent_tier: scheduler error"),
    ]
    # the post-close import is a services/ job now (same message, its own logger)
    assert [(lvl, msg) for _, lvl, msg in _logs(caplog, "alt_agi.services.post_close_import")] == [
        ("ERROR", "agent_tier: post-close import error"),
    ]
    loggers = ("alt_agi.agent_tier.service", "alt_agi.services.post_close_import")
    assert all(r.exc_info for r in caplog.records if r.name in loggers)


# ── backup schedule ──────────────────────────────────────────────────────────


@pytest.fixture
def backup_calls(monkeypatch):
    from alt_agi.storage import backup

    calls: dict[str, Any] = {"n": 0, "fail": set(), "stop_after": 4}

    def install(sim: Sim):
        async def _create(db, backup_dir, retention):
            calls["n"] += 1
            sim.events.append(("backup", sim.et()))
            if calls["n"] in calls["fail"]:
                raise RuntimeError("disk full")
            if calls["n"] >= calls["stop_after"]:
                raise Stop

        monkeypatch.setattr(backup, "create_backup", _create)

    calls["install"] = install
    return calls


async def test_backup_schedule_across_holiday_early_close_and_weekend(backup_calls, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="alt_agi.storage.backup")
    # Wed 2026-11-25 after the backup time → Thu Thanksgiving (holiday) skipped →
    # Fri 11-27 (13:00 early close, backup still 16:30) → weekend skipped → Mon, Tue.
    sim = Sim(datetime(2026, 11, 25, 17, 0, tzinfo=ET))
    backup_calls["install"](sim)
    backup_calls["fail"] = {2}
    await _drive_backup_loop(sim, monkeypatch)
    assert sim.events == [
        ("sleep", 171000.0),
        ("backup", "2026-11-27 16:30:00.00"),
        ("sleep", 259200.0),
        ("backup", "2026-11-30 16:30:00.00"),
        ("sleep", 86400.0),
        ("backup", "2026-12-01 16:30:00.00"),
        ("sleep", 86400.0),
        ("backup", "2026-12-02 16:30:00.00"),
    ]
    assert [(lvl, msg) for _, lvl, msg in _logs(caplog, "alt_agi.storage.backup")] == [
        ("INFO", "backup: next scheduled backup at 2026-11-27T21:30:00+00:00"),
        ("INFO", "backup: next scheduled backup at 2026-11-30T21:30:00+00:00"),
        ("ERROR", "backup: scheduled backup failed: disk full"),
        ("INFO", "backup: next scheduled backup at 2026-12-01T21:30:00+00:00"),
        ("INFO", "backup: next scheduled backup at 2026-12-02T21:30:00+00:00"),
    ]


async def test_backup_schedule_minimum_one_second_wait(backup_calls, monkeypatch):
    sim = Sim(datetime(2026, 12, 16, 16, 29, 59, 500000, tzinfo=ET))
    backup_calls["install"](sim)
    backup_calls["stop_after"] = 2
    await _drive_backup_loop(sim, monkeypatch)
    assert sim.events == [
        ("sleep", 1.0),  # 0.5 s to the target, but never less than 1 s
        ("backup", "2026-12-16 16:30:00.50"),
        ("sleep", 86399.5),  # same-day target already passed → next trading day
        ("backup", "2026-12-17 16:30:00.00"),
    ]


async def test_backup_schedule_restart_after_backup_time_waits_for_next_day(backup_calls, monkeypatch):
    sim = Sim(datetime(2026, 12, 16, 18, 0, tzinfo=ET))  # restarted after today's 16:30
    backup_calls["install"](sim)
    backup_calls["stop_after"] = 1
    await _drive_backup_loop(sim, monkeypatch)
    assert sim.events == [("sleep", 81000.0), ("backup", "2026-12-17 16:30:00.00")]


# ── purge schedule ───────────────────────────────────────────────────────────


async def test_purge_schedule_retries_while_skipped_then_next_day(monkeypatch, caplog):
    from alt_agi.ops import purge

    caplog.set_level(logging.INFO, logger="alt_agi.ops.purge")
    sim = Sim(datetime(2026, 12, 23, 16, 0, tzinfo=ET))  # Wed; Thu 12-24 early close; Fri holiday
    outcomes = [{"skipped": "no_backup_today"}, {"skipped": "no_backup_today"}, {"total_deleted": 3}]
    outcomes += [RuntimeError("purge broke")]
    outcomes += [{"skipped": "no_backup_today"}] * (purge.MAX_RETRIES + 1)
    n = {"i": 0}

    async def _scheduled(db):
        sim.events.append(("purge", sim.et()))
        if n["i"] >= len(outcomes):
            raise Stop
        out = outcomes[n["i"]]
        n["i"] += 1
        if isinstance(out, Exception):
            raise out
        return out

    monkeypatch.setattr(purge, "scheduled_purge", _scheduled)
    await _drive_purge_loop(sim, monkeypatch)
    assert sim.events == [
        ("sleep", 2700.0),
        ("purge", "2026-12-23 16:45:00.00"),
        ("sleep", 600.0),
        ("purge", "2026-12-23 16:55:00.00"),
        ("sleep", 600.0),
        ("purge", "2026-12-23 17:05:00.00"),  # success → next trading day
        ("sleep", 85200.0),
        ("purge", "2026-12-24 16:45:00.00"),  # exception → no retry, next trading day
        ("sleep", 345600.0),  # Fri 12-25 holiday + weekend
        ("purge", "2026-12-28 16:45:00.00"),
        ("sleep", 600.0),
        ("purge", "2026-12-28 16:55:00.00"),
        ("sleep", 600.0),
        ("purge", "2026-12-28 17:05:00.00"),
        ("sleep", 600.0),
        ("purge", "2026-12-28 17:15:00.00"),
        ("sleep", 600.0),
        ("purge", "2026-12-28 17:25:00.00"),
        ("sleep", 600.0),
        ("purge", "2026-12-28 17:35:00.00"),
        ("sleep", 600.0),
        ("purge", "2026-12-28 17:45:00.00"),  # 7th attempt (MAX_RETRIES=6) → give up
        ("sleep", 82800.0),
        ("purge", "2026-12-29 16:45:00.00"),
    ]
    msgs = [(lvl, msg) for _, lvl, msg in _logs(caplog, "alt_agi.ops.purge")]
    assert msgs[0] == ("INFO", "purge: next scheduled purge at 2026-12-23T21:45:00+00:00")
    assert ("ERROR", "purge: scheduled purge failed: purge broke") in msgs
    assert [m for lvl, m in msgs if m.startswith("purge: next")] == [
        "purge: next scheduled purge at 2026-12-23T21:45:00+00:00",
        "purge: next scheduled purge at 2026-12-24T21:45:00+00:00",
        "purge: next scheduled purge at 2026-12-28T21:45:00+00:00",
        "purge: next scheduled purge at 2026-12-29T21:45:00+00:00",
    ]


# ── freshness monitor ────────────────────────────────────────────────────────


async def test_freshness_monitor_cadence_and_error_isolation(monkeypatch, caplog):
    from alt_agi.ops import alerts, freshness

    caplog.set_level(logging.INFO, logger="alt_agi.ops.freshness")
    sim = Sim(datetime(2026, 12, 16, 9, 0, tzinfo=ET))
    n = {"i": 0}

    async def _compute(db):
        n["i"] += 1
        sim.events.append(("freshness", sim.et()))
        if n["i"] == 2:
            raise RuntimeError("db locked")

    async def _gauges(db):
        sim.events.append(("db_gauges", sim.et()))

    async def _alerts(db):
        sim.events.append(("alerts", sim.et()))

    monkeypatch.setattr(freshness, "compute_freshness", _compute)
    monkeypatch.setattr(freshness, "refresh_db_gauges", _gauges)
    monkeypatch.setattr(alerts, "refresh", _alerts)

    sleeps = {"n": 0}

    async def _sleep(seconds):
        await Sim.sleep(sim, seconds)
        sleeps["n"] += 1
        if sleeps["n"] >= 4:
            raise asyncio.CancelledError

    monkeypatch.setattr(sim, "sleep", _sleep)
    await _drive_freshness_loop(sim, monkeypatch)
    assert sim.events == [
        ("freshness", "2026-12-16 09:00:00.00"),
        ("db_gauges", "2026-12-16 09:00:00.00"),
        ("alerts", "2026-12-16 09:00:00.00"),
        ("sleep", 60.0),
        ("freshness", "2026-12-16 09:01:00.00"),
        ("sleep", 60.0),
        ("freshness", "2026-12-16 09:02:00.00"),
        ("db_gauges", "2026-12-16 09:02:00.00"),
        ("alerts", "2026-12-16 09:02:00.00"),
        ("sleep", 60.0),
        ("freshness", "2026-12-16 09:03:00.00"),
        ("db_gauges", "2026-12-16 09:03:00.00"),
        ("alerts", "2026-12-16 09:03:00.00"),
        ("sleep", 60.0),
    ]
    assert _logs(caplog, "alt_agi.ops.freshness") == [
        ("alt_agi.ops.freshness", "WARNING", "ops: freshness monitor iteration failed: db locked"),
    ]


# ── post-close import (agent tier job) — ET timeline incl. early close ────────


class _WaitingBackend:
    """Backend whose session never reaches SESSION_COMPLETE (attempts are waits)."""

    def __init__(self, session_date: str) -> None:
        self.session_date = session_date

    async def capabilities(self):
        return {"is_production_deployment": True}

    async def current_session(self):
        return {"payload": {"session_date": self.session_date, "phase": "TRADING"}}


@pytest.mark.parametrize(
    ("day", "first", "last", "attempts"),
    [
        ("2026-12-16", "16:10:00", "16:44:30", 24),  # due close+10m, gives up at close+45m
        ("2026-11-27", "13:10:00", "13:44:30", 24),  # early close 13:00 → same offsets
        ("2026-12-25", None, None, 0),  # holiday: never due
    ],
)
async def test_post_close_import_timeline(monkeypatch, day, first, last, attempts):
    from alt_agi.services import post_close_import as pci

    monkeypatch.setattr(pci.settings, "BACKEND_BASE_URL", "http://backend:8000")
    y, m, d = (int(x) for x in day.split("-"))
    t = datetime(y, m, d, 12, 0, tzinfo=ET)
    epoch = datetime(2026, 1, 1, tzinfo=UTC)
    monkeypatch.setattr(pci, "time", SimpleNamespace(monotonic=lambda: (t - epoch).total_seconds()))
    seen: list[str] = []
    backend = _WaitingBackend(day)

    async def _cap():
        seen.append(t.strftime("%H:%M:%S"))
        return {"is_production_deployment": True}

    backend.capabilities = _cap  # type: ignore[method-assign]
    while t <= datetime(y, m, d, 20, 0, tzinfo=ET):
        await pci.maybe_import(t, adapter=backend)
        t += timedelta(seconds=30)
    if attempts == 0:
        assert seen == []
        return
    assert (seen[0], seen[-1], len(seen)) == (first, last, attempts)
    # waits are spaced ≥ RETRY_SECONDS (90 s) apart — on a 30 s poll that is every 3rd poll
    assert seen[:3] == [
        first,
        *[(datetime.strptime(first, "%H:%M:%S") + timedelta(seconds=90 * i)).strftime("%H:%M:%S") for i in (1, 2)],
    ]
    status = pci.inputs_status(day, datetime(y, m, d, 20, 0, tzinfo=ET))
    assert status["status"] == "incomplete" and status["attempts"] == 0 and status["waits"] == attempts
