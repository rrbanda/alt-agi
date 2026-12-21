"""The production job table — every background job alt-agi runs, in one place.

* ``backup`` — BACKUP_SCHEDULE_TIME_ET on NYSE trading days, plus a catch-up ~2 min after start when the
  last slot has no completed backup (a restart across the slot) (BACKUP_SCHEDULE_ENABLED,
  file DB only).
* ``purge`` — PURGE_SCHEDULE_TIME_ET on trading days; retried every 600 s (at most 6
  times) while today's backup is missing (PURGE_SCHEDULE_ENABLED, file DB only).
* ``ops.freshness_monitor`` — every 60 s (always).
* ``pipeline.poll`` — every PIPELINE_POLL_INTERVAL_SECONDS (PIPELINE_ENABLED).
* ``profile.checks`` — 16:05 ET on NYSE trading days: each advisory profile's ProfileCheck
  (its rules vs its book, ideas and public facts). Never the opening-range poll.
* ``profile.pre_open_checks`` — 08:45 ET on NYSE trading days: the pre-open ProfileCheck of every
  advisory profile whose template cadence has one (the intraday templates). Removing it returns
  those pots to the 16:05 check only.
* group ``agent`` — every AGENT_POLL_INTERVAL_SECONDS, always, in this order:
  ``agent.gateway_probe``, ``agent.metrics``, ``experiments.claim_expiry``,
  ``agent.post_close_import`` (due close + 10 min, early-close aware; no-op without
  BACKEND_BASE_URL), ``agent.schedule`` (AGENT_SCHEDULE slots at/after 16:00 ET; no-op
  without AGENT_URL). The orphan sweep runs once before the first round.

Interval jobs run at start and then the interval after each run completes. The
pipeline poll's premarket sub-steps (scan, regime, event calendar, eligibility, halt
re-check, 09:35 import, CANDIDATES chain) keep their own ET windows and per-session
de-dup state inside ``pipeline.runner._poll_and_run``.

Job bodies live in their owning modules and are looked up at call time (so tests can
patch them); this module only wires names, triggers and order.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

from alt_agi.config import settings
from alt_agi.market_calendar import session_date_et
from alt_agi.scheduler.core import CatchUpDailyAtET, DailyAtET, Interval, Job, Retry, Scheduler


def _et_date_key(now: datetime) -> str:
    return session_date_et(now)


def backup_job(get_db: Callable[[], Any]) -> Job:
    from alt_agi.storage import backup  # noqa: PLC0415

    async def run() -> None:
        await backup.scheduled_backup(get_db, settings.BACKUP_DIR, settings.BACKUP_RETENTION_COUNT)

    return Job(
        "backup",
        run,
        CatchUpDailyAtET(
            lambda: settings.BACKUP_SCHEDULE_TIME_ET,
            announce=backup.announce_next_backup,
            missed=lambda now: backup.missed_backup_slot(now, settings.BACKUP_DIR, settings.BACKUP_SCHEDULE_TIME_ET),
        ),
        idempotency_key=_et_date_key,
    )


def purge_job(get_db: Callable[[], Any]) -> Job:
    from alt_agi.ops import purge  # noqa: PLC0415

    job = purge.PurgeJob(get_db)

    async def run() -> Retry | None:
        retry_after = await job.run()
        return Retry(retry_after) if retry_after is not None else None

    return Job(
        "purge",
        run,
        DailyAtET(lambda: settings.PURGE_SCHEDULE_TIME_ET, announce=purge.announce_next_purge),
        idempotency_key=_et_date_key,
    )


def freshness_job(get_db: Callable[[], Any]) -> Job:
    from alt_agi.ops import freshness  # noqa: PLC0415

    async def run() -> None:
        await freshness.monitor_tick(get_db)

    return Job("ops.freshness_monitor", run, Interval(lambda: freshness.MONITOR_INTERVAL_SECONDS))


def profile_checks_job() -> Job:
    from alt_agi.services.profile_checks import publish_due_checks  # noqa: PLC0415

    async def run() -> None:
        await publish_due_checks()

    return Job("profile.checks", run, DailyAtET(lambda: "16:05"), idempotency_key=_et_date_key)


def profile_pre_open_job() -> Job:
    from alt_agi.services.profile_checks import publish_pre_open_checks  # noqa: PLC0415

    async def run() -> None:
        await publish_pre_open_checks()

    return Job("profile.pre_open_checks", run, DailyAtET(lambda: "08:45"), idempotency_key=_et_date_key)


def pipeline_job() -> Job:
    from alt_agi.pipeline import runner  # noqa: PLC0415

    async def on_start() -> None:
        runner.on_poll_start()

    async def run() -> None:
        await runner.poll_job()

    return Job("pipeline.poll", run, Interval(lambda: settings.PIPELINE_POLL_INTERVAL_SECONDS), on_start=on_start)


def agent_jobs() -> list[Job]:
    from alt_agi.agent_tier import service  # noqa: PLC0415
    from alt_agi.services import post_close_import  # noqa: PLC0415

    def call(name: str) -> Callable[[], Any]:
        async def run() -> None:
            await getattr(service, name)()

        return run

    async def on_start() -> None:
        await service.startup_sweep()

    async def post_close_import_run() -> None:  # a backend data import (services/), not agent work
        await post_close_import.run_job()

    trigger = Interval(lambda: settings.AGENT_POLL_INTERVAL_SECONDS)
    return [
        Job("agent.gateway_probe", call("gateway_probe_job"), trigger, group="agent", on_start=on_start),
        Job("agent.metrics", call("metrics_job"), group="agent"),
        Job("experiments.claim_expiry", call("experiment_claim_expiry_job"), group="agent"),
        Job("agent.post_close_import", post_close_import_run, group="agent"),
        Job("agent.schedule", call("schedule_job"), group="agent"),
    ]


def build_scheduler(get_db: Callable[[], Any], *, file_db: bool) -> Scheduler:
    """The app's scheduler with every enabled job registered (lifespan starts it)."""
    sched = Scheduler()
    if settings.BACKUP_SCHEDULE_ENABLED and file_db:
        sched.add(backup_job(get_db))
    if settings.PURGE_SCHEDULE_ENABLED and file_db:
        sched.add(purge_job(get_db))
    # Freshness / DB-size gauges for Prometheus (cheap DuckDB reads once a minute).
    sched.add(freshness_job(get_db))
    sched.add(profile_pre_open_job())
    sched.add(profile_checks_job())
    if settings.PIPELINE_ENABLED:
        sched.add(pipeline_job())
    for job in agent_jobs():
        sched.add(job)
    return sched


__all__ = ["agent_jobs", "backup_job", "build_scheduler", "freshness_job", "pipeline_job", "purge_job"]
