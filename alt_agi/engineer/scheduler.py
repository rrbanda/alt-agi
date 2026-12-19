"""The in-image scheduler (Pi has no cron): engineer/schedule.toml, America/New_York."""

from __future__ import annotations

import time
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
HOURS_PER_DAY, MINUTES_PER_HOUR = 24, 60


class ScheduleError(ValueError):
    def __init__(self, what: object) -> None:
        super().__init__(f"engineer schedule: {what}")


class NoNextRun(ScheduleError):
    def __init__(self, job: object) -> None:
        super().__init__(f"no next run for {job}")


@dataclass(frozen=True)
class Clock:
    now: Callable[[], datetime] = lambda: datetime.now(ZoneInfo("UTC"))
    sleep: Callable[[float], None] = time.sleep


@dataclass(frozen=True)
class Job:
    task: str
    days: tuple[int, ...]  # 0 = Monday
    hour: int
    minute: int


def load(path: Path) -> tuple[ZoneInfo, list[Job]]:
    doc = tomllib.loads(path.read_text())
    tz = ZoneInfo(doc.get("timezone", "America/New_York"))
    jobs = []
    for raw in doc.get("job", []):
        hour, minute = (int(x) for x in str(raw["at"]).split(":"))
        days = tuple(DAYS.index(d.lower()[:3]) for d in raw["days"])
        if not days or not (0 <= hour < HOURS_PER_DAY and 0 <= minute < MINUTES_PER_HOUR):
            raise ScheduleError(raw)
        jobs.append(Job(str(raw["task"]), days, hour, minute))
    return tz, jobs


def next_run(job: Job, after: datetime, tz: ZoneInfo) -> datetime:
    local = after.astimezone(tz)
    for offset in range(8):
        day = (local + timedelta(days=offset)).date()
        candidate = datetime(day.year, day.month, day.day, job.hour, job.minute, tzinfo=tz)
        if candidate.weekday() in job.days and candidate > local:
            return candidate
    raise NoNextRun(job)


def loop(
    path: Path,
    run_task: Callable[[str], None],
    paused: Callable[[], bool],
    clock: Clock | None = None,
    iterations: int | None = None,
) -> None:
    """Run each job at its next time; missed runs are skipped. ``iterations`` bounds the loop (tests)."""
    clk = clock or Clock()
    tz, jobs = load(path)
    due = {job: next_run(job, clk.now(), tz) for job in jobs}
    count = 0
    while iterations is None or count < iterations:
        count += 1
        job, at = min(due.items(), key=lambda kv: kv[1])
        wait = (at - clk.now()).total_seconds()
        if wait > 0:
            clk.sleep(min(wait, 60.0))
            continue
        if not paused():
            run_task(job.task)
        due[job] = next_run(job, max(clk.now(), at), tz)
