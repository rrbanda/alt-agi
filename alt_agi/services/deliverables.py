"""The agent office's deliverables (spec 0003): every scheduled job's deadline against the agent run
ledger → on time / late / missed (or pending before its deadline). Deterministic and read-only.

The schedule (which jobs exist, their US/Eastern deadlines from ``agent-profiles/hermes/roles.yaml``,
their cron weekdays and the per-pot slot) is built by the caller from the role registry
(``api.briefing.office_schedule``) — this module stays below the agent tier.

Rules:
- A job is expected on NYSE trading days whose weekday its cron expression fires on. Deadlines are
  clock times (Hermes cron fires at fixed ET times, early closes included), so an early close does
  not move them.
- Its runs are the job skill's attempts of that session with trigger ``harness`` (Hermes cron) or
  ``schedule`` (alt-agi's own AGENT_SCHEDULE) — the same pair begin_run deduplicates on. Retries and
  repeated attempts are ONE deliverable: delivered = a VERIFIED attempt (a justified no-op counts),
  judged by its finish time; otherwise missed once the deadline passed (``late_in_progress`` while an
  attempt is still running past it), pending before it.
- Per-pot jobs (@coach): a pot whose session check was not clean owes a ``profile-review``; on the
  month's first session every pot created by then owes a ``profile-feedback``. Their
  deadline is the upper bound of the pot's staggered slot (start + stagger * (position + 1) +
  deadline minutes).
- Pre-open per-pot jobs (@coach, spec 0007): every pot with a recorded channel and a pre-open cadence,
  existing when its slot fires, owes one ``pot-preopen`` per trading day by the slot's absolute deadline
  (a justified no-op counts).
- A job whose roles.yaml entry carries ``first_session`` (staff-review) is owed only on the month's first
  trading day.
- Visibility: a public-scope job (``environment="public"``, @analyst's reviews) is visible to every
  reader. A principal whose token cannot read the job's account environment sees the deliverable
  (the schedule is configuration) with status ``not_visible`` and no run data; pots are listed only
  when the principal may read them (``services.pot_reviews``). A missed deliverable is reported,
  never silently absent.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from alt_agi.market_calendar import is_trading_day, previous_trading_day
from alt_agi.services.pot_reviews import pot_reviews
from alt_agi.services.profiles import advisory_profiles
from alt_agi.storage.agent_runs import AgentRunRepo
from alt_agi.storage.duckdb_database import get_duck

ET = ZoneInfo("America/New_York")
TRIGGERS = ("harness", "schedule")
STATUSES = ("on_time", "late", "late_in_progress", "missed", "pending", "not_visible")
REVIEW_SKILL, FEEDBACK_SKILL = "profile-review", "profile-feedback"
_ACTIVE = ("queued", "running")
_RUN_LIMIT = 20000
_CRON_FIELDS = 5


@dataclass(frozen=True)
class ScheduledJob:
    """One office job with a deadline: its role, the skill its runs carry and the weekdays it fires
    on (Python weekday numbers, Monday = 0)."""

    role: str
    job: str
    skill: str
    deadline: time
    weekdays: frozenset[int]
    environment: str
    # an office job's declared subject (spec 0009): only attempts whose args.subject is it count, so one
    # office skill run twice a session is two deliverables (the row's own ``subject`` stays null)
    subject: str | None = None
    # owed only on the month's first trading day (roles.yaml ``first_session``: staff-review, spec 0007)
    first_session: bool = False


@dataclass(frozen=True)
class PotSlot:
    """@coach's per-pot jobs: staggered from ``start``; ``job_name(strategy_id)`` is the Hermes job."""

    role: str
    start: time
    stagger_minutes: int
    deadline_minutes: int
    weekdays: frozenset[int]
    job_name: Callable[[str], str]


@dataclass(frozen=True)
class PreOpenSlot:
    """@coach's pre-open per-pot jobs (spec 0007): ``skill`` owed once per trading day by every pot with a
    recorded channel and a pre-open cadence, staggered from ``start``, due by the absolute ``deadline``."""

    role: str
    skill: str
    start: time
    stagger_minutes: int
    deadline: time
    weekdays: frozenset[int]
    job_name: Callable[[str], str]


@dataclass(frozen=True)
class OfficeSchedule:
    roles: tuple[str, ...]
    jobs: tuple[ScheduledJob, ...]
    pot_slot: PotSlot | None
    skill_roles: Mapping[str, str]  # skill → the role that owns it
    chat_roles: tuple[str, str] = ("pm", "coach")  # chat-action for the scheduled strategy / for a pot
    pre_open_slot: PreOpenSlot | None = None


def cron_weekdays(expression: str) -> frozenset[int]:
    """Python weekdays a 5-field cron expression's day-of-week field fires on (``*``, lists, ranges;
    cron 0 and 7 = Sunday)."""
    fields = expression.split()
    field = fields[4] if len(fields) == _CRON_FIELDS else "*"
    if field == "*":
        return frozenset(range(7))
    days: set[int] = set()
    for part in field.split(","):
        lo, _, hi = part.partition("-")
        for d in range(int(lo), int(hi or lo) + 1):
            days.add((d - 1) % 7)
    return frozenset(days)


def trading_days(on: date, count: int) -> list[date]:
    """The ``count`` NYSE trading days ending at ``on`` (or the last one before it), oldest first."""
    day = on if is_trading_day(on) else previous_trading_day(on)
    out = [day]
    while len(out) < count:
        out.append(previous_trading_day(out[-1]))
    return sorted(out)


def _at(day: date, clock: time, extra_minutes: int = 0) -> datetime:
    return datetime.combine(day, clock, tzinfo=ET) + timedelta(minutes=extra_minutes)


def _ts(raw: Any) -> datetime | None:
    if isinstance(raw, datetime):
        return raw
    try:
        return datetime.fromisoformat(str(raw)) if raw else None
    except ValueError:
        return None


def _finished(attempt: dict[str, Any], now: datetime) -> datetime:
    return _ts(attempt.get("finished_at")) or _ts(attempt.get("started_at")) or now


def judge(attempts: list[dict[str, Any]], deadline: datetime, now: datetime) -> dict[str, Any]:
    """One deliverable from all its attempts (retries never count twice): the first verified one."""
    verified = [a for a in attempts if a.get("verified")]
    done = min(verified, key=lambda a: _finished(a, now), default=None)
    last = attempts[-1] if attempts else {}
    running = any(a.get("status") in _ACTIVE for a in attempts)
    overdue = "late_in_progress" if running else "missed"  # still running past its deadline: not (yet) missed
    out = {
        "status": "pending" if now < deadline else overdue,
        "run_id": last.get("run_id"),
        "finished_at": None,
        "attempts": len(attempts),
        "last_status": last.get("status"),
        "in_progress": running,
        "outcome": None,
    }
    if done is None:
        return out
    finished = _finished(done, now)
    return out | {
        "status": "on_time" if finished <= deadline else "late",
        "run_id": done["run_id"],
        "finished_at": finished.astimezone(UTC).isoformat(),
        "outcome": done.get("outcome"),
    }


def _visible(principal: Any, environment: str) -> bool:
    allowed = getattr(principal, "environments", None)
    return allowed is None or environment == "public" or environment in allowed


def _row(what: tuple[str, str, str], day: date, deadline: datetime, subject: str | None = None) -> dict[str, Any]:
    """``what`` = (job, skill, role)."""
    job, skill, role = what
    key = f"{job}:{skill}:{day.isoformat()}" if subject else f"{job}:{day.isoformat()}"
    return {
        "deliverable_id": key,
        "role": role,
        "job": job,
        "skill": skill,
        "subject": subject,
        "session_date": day.isoformat(),
        "deadline": deadline.isoformat(),
    }


class _Runs:
    """The session attempts of the deliverable triggers, oldest first, grouped by (session, skill)."""

    def __init__(self, rows: Iterable[dict[str, Any]]) -> None:
        self._by: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for r in sorted(rows, key=lambda r: str(r.get("started_at") or "")):
            if r.get("trigger") in TRIGGERS and r.get("session_date"):
                self._by.setdefault((str(r["session_date"]), str(r.get("skill"))), []).append(r)

    def attempts(
        self, day: date, skill: str, subject: str | None = None, *, arg_subject: str | None = None
    ) -> list[dict[str, Any]]:
        """``subject``: a pot's strategy_id (per-pot jobs); ``arg_subject``: an office job's
        ``args.subject``."""
        rows = self._by.get((day.isoformat(), skill), [])
        if subject is not None:
            rows = [r for r in rows if (r.get("args") or {}).get("strategy_id") == subject]
        if arg_subject is not None:
            rows = [r for r in rows if (r.get("args") or {}).get("subject") == arg_subject]
        return rows


async def _load_runs(days: list[date]) -> _Runs:
    wanted = {d.isoformat() for d in days}
    repo = AgentRunRepo(get_duck())
    if len(days) == 1:
        rows = await repo.list(session_date=days[0].isoformat(), limit=_RUN_LIMIT)
    else:
        rows = await repo.list(limit=_RUN_LIMIT)
    return _Runs(r for r in rows if str(r.get("session_date")) in wanted)


def _shared_skills(schedule: OfficeSchedule) -> set[str]:
    """Skills owned by several subject-less jobs (the Lab's am / mid / pm slots)."""
    skills = [j.skill for j in schedule.jobs if j.subject is None]
    return {s for s in skills if skills.count(s) > 1}


def _of_job(run: dict[str, Any], job: str) -> bool:
    """The run was started by ``job``: its begin_run label, or a ``<job>-<HH:MM>`` subject (#182)."""
    label = (run.get("runtime") or {}).get("label") or (run.get("args") or {}).get("label")
    return label == job or str((run.get("args") or {}).get("subject") or "").startswith(f"{job}-")


def _job_rows(schedule: OfficeSchedule, principal: Any, days: list[date], runs: _Runs, now: datetime) -> list[dict]:
    out = []
    shared = _shared_skills(schedule)
    for day in days:
        for job in schedule.jobs:
            if day.weekday() not in job.weekdays or (job.first_session and not _first_of_month(day)):
                continue
            deadline = _at(day, job.deadline)
            row = _row((job.job, job.skill, job.role), day, deadline)
            if _visible(principal, job.environment):
                attempts = runs.attempts(day, job.skill, arg_subject=job.subject)
                if job.skill in shared and job.subject is None:
                    attempts = [r for r in attempts if _of_job(r, job.job)]
                row |= judge(attempts, deadline, now)
            else:
                row |= {"status": "not_visible", "run_id": None, "attempts": None}
            out.append(row)
    return out


def _first_of_month(day: date) -> bool:
    return previous_trading_day(day).month != day.month


@dataclass(frozen=True)
class _Pots:
    """The pots as the per-pot deliverables need them: the advisory profiles (stagger order, creation
    times) and the principal's pot-review report (only the pots it may read)."""

    order: list[str]
    # when each pot came into existence (persona_profiles.recorded_at, set once on create): never judged
    # from the query window, so a session read before its check is stored still owes the feedback. The
    # time matters, not only the date: a pot created after its own job fired that day owes nothing then.
    created: dict[str, datetime]
    report: dict[str, Any]


async def _load_pots(principal: Any, days: list[date]) -> _Pots:
    profiles = await advisory_profiles()
    created = {p.strategy_id: p.recorded_at.astimezone(ET) for p in profiles if p.recorded_at}
    report = await pot_reviews(principal, days[-1], len(days))
    return _Pots(sorted(p.strategy_id for p in profiles), created, report)


def _pre_open_rows(slot: PreOpenSlot, pots: _Pots, days: list[date], runs: _Runs, now: datetime) -> list[dict]:
    """One pre-open deliverable per pot with a recorded channel and a pre-open cadence per trading day
    (spec 0007), by the absolute deadline; a pot created after its slot fired that day owes nothing then."""
    channelled = [
        p for p in pots.report["pots"] if p.get("channel_id") and (p.get("cadence") or {}).get("pre_open") is True
    ]
    order = sorted(p["strategy_id"] for p in channelled)
    out = []
    for sid in order:
        born = pots.created.get(sid)  # unknown creation time: owed (reported, never silently absent)
        for day in days:
            if day.weekday() not in slot.weekdays:
                continue
            fires = _at(day, slot.start, slot.stagger_minutes * order.index(sid))
            if born is not None and born > fires:
                continue
            deadline = _at(day, slot.deadline)
            row = _row((slot.job_name(sid), slot.skill, slot.role), day, deadline, subject=sid)
            out.append(row | judge(runs.attempts(day, slot.skill, sid), deadline, now))
    return out


def _pot_rows(slot: PotSlot, pots: _Pots, days: list[date], runs: _Runs, now: datetime) -> list[dict]:
    order, created, report = pots.order, pots.created, pots.report
    out = []
    for pot in report["pots"]:
        sid = pot["strategy_id"]
        extra = slot.stagger_minutes * (order.index(sid) + 1 if sid in order else len(order)) + slot.deadline_minutes
        clean = {row["session_date"]: row.get("clean") for row in pot["days"]}
        born = created.get(sid)  # unknown creation date: owed (reported, never silently absent)
        for day in days:
            if day.weekday() not in slot.weekdays:
                continue
            owed = [REVIEW_SKILL] if clean.get(day.isoformat()) is False else []
            fires = _at(day, slot.start, extra - slot.deadline_minutes)  # this pot's job that day
            owed += [FEEDBACK_SKILL] if _first_of_month(day) and (born is None or born <= fires) else []
            for skill in owed:
                deadline = _at(day, slot.start, extra)
                row = _row((slot.job_name(sid), skill, slot.role), day, deadline, subject=sid)
                out.append(row | judge(runs.attempts(day, skill, sid), deadline, now))
    return out


async def deliverables(
    schedule: OfficeSchedule, principal: Any, days: list[date], now: datetime | None = None
) -> list[dict[str, Any]]:
    """Every deliverable of the given sessions (trading days only), oldest session first."""
    now = now or datetime.now(UTC)
    days = [d for d in days if is_trading_day(d)]
    if not days:
        return []
    runs = await _load_runs(days)
    rows = _job_rows(schedule, principal, days, runs, now)
    if schedule.pot_slot is not None or schedule.pre_open_slot is not None:
        pots = await _load_pots(principal, days)
        if schedule.pot_slot is not None:
            rows += _pot_rows(schedule.pot_slot, pots, days, runs, now)
        if schedule.pre_open_slot is not None:
            rows += _pre_open_rows(schedule.pre_open_slot, pots, days, runs, now)
    return sorted(rows, key=lambda r: (r["session_date"], r["deadline"], r["deliverable_id"]))


def summarize(rows: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Counts by status and the on-time rate over the judged ones (on time / late / missed)."""
    counts = dict.fromkeys(STATUSES, 0)
    for r in rows:
        counts[r["status"]] += 1
    judged = counts["on_time"] + counts["late"] + counts["late_in_progress"] + counts["missed"]
    return {**counts, "judged": judged, "on_time_rate": round(counts["on_time"] / judged, 4) if judged else None}
