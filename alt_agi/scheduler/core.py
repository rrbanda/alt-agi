"""One asyncio scheduler for every background job.

A job is a coroutine function plus a trigger. The scheduler runs a single loop that
sleeps until the earliest due job, dispatches it as a task (at most one run in flight
per job, so a slow job never overlaps itself and never blocks the others) and computes
the job's next run when the run completes:

* :class:`Interval` — first run at start, then ``seconds()`` after each run *completes*
  (the cadence of the former ``while True: work(); sleep(n)`` loops).
* :class:`DailyAtET` — ``HH:MM`` US/Eastern on the next NYSE trading day, never sooner
  than ``min_wait_seconds`` from now (the cadence of the former backup / purge loops).
* A run may return :class:`Retry` to be re-run after a fixed delay instead of at its
  trigger's next instant (bounded retry/backoff stays in the job).

Jobs that share a ``group`` run sequentially, in registration order, in one dispatch
on the group's trigger (the first job's) — e.g. the agent tier's gateway probe →
metrics → claim expiry → post-close import → schedule, whose order matters.
``on_start`` hooks run once, inside the group's first dispatch, before its first job.

An optional ``idempotency_key(now)`` makes a job skip a dispatch whose key already
completed successfully (in memory, on the scheduler: the key of the last successful
run per job). Jobs guard and log their own errors (each keeps its log events); the
scheduler additionally logs anything that escapes, so one failing job never stops the
loop. ``tick(wait=True)`` is the deterministic single step used by tests (virtual
clock); ``start()``/``stop()`` run the real loop for the app lifespan.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, UTC
from typing import Any, Protocol

from alt_agi.market_calendar import next_trading_day_at
import contextlib

logger = logging.getLogger(__name__)


class Clock(Protocol):
    def now(self) -> datetime: ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


@dataclass(frozen=True)
class Retry:
    """Returned by a job run: run again ``after_seconds`` from now (not at the next trigger)."""

    after_seconds: float


class Trigger(Protocol):
    def first(self, now: datetime) -> datetime: ...

    def next(self, now: datetime) -> datetime: ...


@dataclass(frozen=True)
class Interval:
    """Run at start, then ``seconds()`` after each completed run (read at completion)."""

    seconds: Callable[[], float]

    def first(self, now: datetime) -> datetime:
        return now

    def next(self, now: datetime) -> datetime:
        return now + timedelta(seconds=float(self.seconds()))


@dataclass(frozen=True)
class DailyAtET:
    """``at_et()`` (HH:MM, US/Eastern) on the next NYSE trading day; ``announce(target)``
    is called with each computed target (the job's "next run at" log line)."""

    at_et: Callable[[], str]
    announce: Callable[[datetime], None] | None = None
    min_wait_seconds: float = 1.0

    def first(self, now: datetime) -> datetime:
        return self.next(now)

    def next(self, now: datetime) -> datetime:
        target = next_trading_day_at(now, self.at_et())
        if self.announce is not None:
            self.announce(target)
        return max(target, now + timedelta(seconds=self.min_wait_seconds))


@dataclass(frozen=True)
class CatchUpDailyAtET(DailyAtET):
    """``DailyAtET`` that, at scheduler start, runs once soon (``catch_up_after_seconds``) when
    ``missed(now)`` says the most recent slot passed without its work done — a restart across the slot
    (deploys) would otherwise wait for the next trading day."""

    missed: Callable[[datetime], bool] = lambda _now: False
    catch_up_after_seconds: float = 120.0

    def first(self, now: datetime) -> datetime:
        if self.missed(now):
            return now + timedelta(seconds=self.catch_up_after_seconds)
        return self.next(now)


@dataclass
class Job:
    name: str
    run: Callable[[], Awaitable[Any]]
    trigger: Trigger | None = None  # required for the first job of a group
    group: str | None = None
    idempotency_key: Callable[[datetime], str] | None = None
    on_start: Callable[[], Awaitable[None]] | None = None


@dataclass
class _Unit:
    name: str
    trigger: Trigger
    jobs: list[Job] = field(default_factory=list)
    next_at: datetime | None = None
    task: asyncio.Task | None = None
    started: bool = False
    disabled: bool = False
    last_keys: dict[str, str] = field(default_factory=dict)


class SchedulerConfigError(ValueError):
    def __init__(self, job: str, problem: str) -> None:
        super().__init__(f"job {job!r}: {problem}")


def _log_unit_failure(task: asyncio.Task) -> None:
    if not task.cancelled() and task.exception() is not None:
        logger.error("scheduler: %s stopped: %r", task.get_name(), task.exception())


class Scheduler:
    def __init__(self, clock: Clock | None = None) -> None:
        self.clock: Clock = clock or SystemClock()
        self._units: dict[str, _Unit] = {}
        self._wake: asyncio.Event | None = None
        self._loop_task: asyncio.Task | None = None

    # ── registration ────────────────────────────────────────────────────────
    def add(self, job: Job) -> None:
        unit_name = job.group or job.name
        if any(j.name == job.name for u in self._units.values() for j in u.jobs):
            raise SchedulerConfigError(job.name, "duplicate scheduler job")
        unit = self._units.get(unit_name)
        if unit is None:
            if job.trigger is None:
                raise SchedulerConfigError(job.name, f"starts group {unit_name!r} and needs a trigger")
            unit = self._units[unit_name] = _Unit(unit_name, job.trigger)
        unit.jobs.append(job)

    @property
    def job_names(self) -> list[str]:
        return [j.name for u in self._units.values() for j in u.jobs]

    def next_runs(self) -> dict[str, datetime | None]:
        return {u.name: u.next_at for u in self._units.values()}

    # ── execution ───────────────────────────────────────────────────────────
    def _schedule_first(self, now: datetime) -> None:
        for unit in self._units.values():
            if unit.next_at is None and unit.task is None and not unit.started and not unit.disabled:
                try:
                    unit.next_at = unit.trigger.first(now)
                except Exception:  # e.g. a malformed HH:MM — only this job stops, as before
                    unit.disabled = True
                    logger.error("scheduler: job %s disabled — trigger failed", unit.name, exc_info=True)

    def _dispatch(self, now: datetime) -> list[asyncio.Task]:
        started = []
        for unit in self._units.values():
            if unit.task is None and unit.next_at is not None and unit.next_at <= now:
                unit.next_at = None
                unit.task = asyncio.get_running_loop().create_task(self._run_unit(unit), name=f"job:{unit.name}")
                unit.task.add_done_callback(_log_unit_failure)
                started.append(unit.task)
        return started

    def _earliest(self) -> datetime | None:
        due = [u.next_at for u in self._units.values() if u.task is None and u.next_at is not None]
        return min(due) if due else None

    async def _run_unit(self, unit: _Unit) -> None:
        retry: Retry | None = None
        try:
            if not unit.started:
                unit.started = True
                for job in unit.jobs:
                    if job.on_start is not None:
                        await job.on_start()
            for job in unit.jobs:
                result = await self._run_job(unit, job)
                if isinstance(result, Retry):
                    retry = result
            now = self.clock.now()
            unit.next_at = now + timedelta(seconds=retry.after_seconds) if retry else unit.trigger.next(now)
        finally:
            unit.task = None
            if self._wake is not None:
                self._wake.set()

    async def _run_job(self, unit: _Unit, job: Job) -> Any:
        key = job.idempotency_key(self.clock.now()) if job.idempotency_key is not None else None
        if key is not None and unit.last_keys.get(job.name) == key:
            return None
        try:
            result = await job.run()
        except Exception:  # jobs log their own failures; this is the last-resort guard
            logger.error("scheduler: job %s raised", job.name, exc_info=True)
            return None
        if key is not None and not isinstance(result, Retry):
            unit.last_keys[job.name] = key
        return result

    async def tick(self, *, wait: bool = False) -> datetime | None:
        """One scheduling step at ``clock.now()``: dispatch every due job; with ``wait``
        await those runs (exceptions propagate). Returns the earliest next run."""
        now = self.clock.now()
        self._schedule_first(now)
        tasks = self._dispatch(now)
        if wait:
            for task in tasks:
                await task
        return self._earliest()

    async def _loop(self) -> None:
        assert self._wake is not None
        while True:
            self._wake.clear()
            nxt = await self.tick()
            delay = None if nxt is None else max((nxt - self.clock.now()).total_seconds(), 0.0)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), timeout=delay)

    async def start(self) -> None:
        if self._loop_task is not None:
            return
        self._wake = asyncio.Event()
        self._loop_task = asyncio.get_running_loop().create_task(self._loop(), name="scheduler")

    async def stop(self) -> None:
        """Cancel the loop and every in-flight job run, and wait for them to finish."""
        tasks = [t for t in [self._loop_task, *(u.task for u in self._units.values())] if t is not None]
        self._loop_task = None
        for task in tasks:
            task.cancel()
        for task in tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.warning("scheduler: task %s failed during shutdown", task.get_name(), exc_info=True)


__all__ = ["Clock", "DailyAtET", "Interval", "Job", "Retry", "Scheduler", "SystemClock", "Trigger"]
