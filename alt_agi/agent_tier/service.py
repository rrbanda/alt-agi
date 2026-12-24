"""Agent-tier run orchestration — post-close schedule (AGENT_SCHEDULE) and on-demand skill runs.

The agent tier is OFF the order path. Nothing here runs between the open and the
close on behalf of the ORB decision chain; deterministic records stay the decision of
record and agent output is advisory (AdvisoryAnalysis / experiments).

Provenance flow
---------------
1. ``start_run`` mints an alt-agi run id (``agr_<hex>``) and inserts an ``agent_runs``
   row (status ``queued``) *before* the gateway is called.
2. The run becomes the process-wide *active run* (one at a time — a second request
   gets ``AgentBusy``). The in-process MCP server stamps ``producer_run_id = active
   run id`` on every write tool call, so the agent can neither omit nor forge it; the
   REST layer additionally rejects agent-principal writes whose producer_run_id is not
   an active run (api/provenance.py).
3. The harness submits the run (``session_id`` = alt-agi run id, a fresh conversation)
   and follows the SSE stream to a terminal event under a wall-clock budget.
4. Verification — what ``verified=true`` means (``_verify``), all of:
   a. the stream (or, after a drop, the status poll) ended ``completed`` and
      ``GET /v1/runs/{id}`` on the gateway confirms ``completed``;
   b. the reviewed skill text was delivered with the run (run instructions, sha256 recorded);
   c. the run published at least one record of the kind its skill is expected to
      produce (agent_tier/skill_outputs.py — e.g. session-debrief → AdvisoryAnalysis
      SESSION_DEBRIEF), OR it ended with a legitimate no-op (``report_no_op``: the
      skill's relevant list reads for the run's date returned zero rows, re-checked
      here) and published nothing; ``outcome`` = ``published`` | ``no_op``;
   d. every record the run produced passes the REST checks again against the run's
      evidence ledger (agent_tier/evidence/): claims cite this run's evidence ids,
      evidence[] matches the ledger, numbers in summaries / statements appear in the
      cited evidence, ExecutionAnalysis numbers equal the cited analytics output, and
      skill / session_date / strategy / environment match the run.
   ``verified`` does NOT mean the analysis is right — only that it is attributable,
   grounded and of the expected kind. Whether it is useful is measured by human
   review of findings (agent_tier/value.py).
   Anything else is stored with ``verified=false`` and an explanatory ``error``.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from alt_agi.adapters import agent_harness
from alt_agi.agent_tier import catalog
from alt_agi.agent_tier.catalog import (
    AGENT_SKILLS,
    COPILOT_SKILL,
    OPERATOR_COPILOT_SKILL,
    PROFILE_COPILOT_SKILL,
    AgentBusy,
    AgentGatewayBusy,
    AgentTierDisabled,
    InvalidRunArgs,
    NoOpRefused,
    UnknownSkill,
    agent_principal_environments,
    load_skill_text,
    normalize_args,
)
from alt_agi.agent_tier.schedule import (
    MISSED_REASON,
    SCHEDULE_MAX_ATTEMPTS,
    SCHEDULE_RETRY_BACKOFF_SECONDS,
    SCHEDULE_RETRY_CUTOFF,
    ScheduleEntry,
    parse_schedule,
    scheduled_args,
)
from alt_agi.agent_tier.execution import (
    _account_tokens,
    _execute,
    _publish,
    gateway_stray_run,
    stop_orphans,
)
from alt_agi.agent_tier.state import ActiveRun, AgentTierState
from alt_agi.agent_tier.usage import usage_state
from alt_agi.agent_tier.verification import (
    _produced_intelligence,
    _runnable_experiments,
    _verify,
    no_op_problems,
    record_no_op,
)
from alt_agi.services import agent_runs as _agent_runs
from alt_agi.services import post_close_import
from alt_agi.services.agent_runs import COPILOT_SKILLS, COPILOT_TRIGGER, agent_tier_state
from alt_agi.config import settings
from alt_agi.market_calendar import is_trading_day, previous_trading_day
from alt_agi.storage.agent_runs import AgentRunRepo
from alt_agi.storage.duckdb_database import get_duck
import contextlib

# Re-exported: callers and tests use ``service.<name>`` for the run catalogue,
# schedule parsing and verification that live in the sibling modules.
__all__ = [
    "AGENT_SKILLS",
    "COPILOT_SKILL",
    "MISSED_REASON",
    "OPERATOR_COPILOT_SKILL",
    "PROFILE_COPILOT_SKILL",
    "SCHEDULE_MAX_ATTEMPTS",
    "SCHEDULE_RETRY_BACKOFF_SECONDS",
    "SCHEDULE_RETRY_CUTOFF",
    "AgentBusy",
    "AgentGatewayBusy",
    "AgentTierDisabled",
    "InvalidRunArgs",
    "NoOpRefused",
    "ScheduleEntry",
    "UnknownSkill",
    "_account_tokens",
    "_execute",
    "_produced_intelligence",
    "_publish",
    "_runnable_experiments",
    "_verify",
    "agent_harness",
    "agent_principal_environments",
    "gateway_stray_run",
    "load_skill_text",
    "no_op_problems",
    "normalize_args",
    "parse_schedule",
    "record_no_op",
    "scheduled_args",
    "stop_orphans",
]


logger = logging.getLogger(__name__)

_ET = ZoneInfo("America/New_York")


_CHAT_ONLY = "skill 'chat-action' is begun only from chat (begin_run by a chat principal)"
_OFFICE_ONLY = "skill {skill!r} is an office skill, begun only by @chief (begin_run by a chief principal)"


def state() -> AgentTierState:
    """This process's agent-tier runtime state (active run, lock, tasks, deferrals)."""
    return agent_tier_state()


def ledger_run_for(principal: str | None) -> ActiveRun | None:
    """The active run whose evidence ledger ``principal``'s reads are recorded in, or None.

    Only run principals record evidence, and only into their own active run: a chief principal
    into the office run it began (spec 0009); an agent principal (ALT_AGI_AGENT_PRINCIPALS) into
    its slot's run — the first agent principal to read during a main-slot run binds it. Reads by
    any other principal (holmesgpt, the run reader, dashboards, researchers, another chief, a
    second agent identity) are never recorded and so can never be cited.
    """
    st = state()
    from alt_agi.services.provenance import is_agent_principal  # noqa: PLC0415

    if _agent_runs.is_chief_principal(principal):
        return _agent_runs.office_run_of(principal)
    if not is_agent_principal(principal):
        return None
    if _agent_runs.is_chat_principal(principal):
        return st.chat  # the chat slot's run is begun by a chat principal: its reads only
    run = st.active
    if run is None:
        return None
    if st.ledger_owner is None or st.ledger_owner[0] != run.run_id:
        st.ledger_owner = (run.run_id, str(principal))
    return run if st.ledger_owner[1] == principal else None


def current_run(principal: str | None = None) -> ActiveRun | None:
    """The run ``principal``'s agent writes are attributed to (services.agent_runs.current_run)."""
    return _agent_runs.current_run(principal)


def _repo() -> AgentRunRepo:
    return AgentRunRepo(get_duck())


def new_run_id() -> str:
    return f"agr_{uuid.uuid4().hex}"


def _refuse_unstartable(skill: str, trigger: str) -> None:
    """Skills alt-agi never starts itself (office skills: @chief's begin_run; chat-action: chat),
    unknown skills and copilot skills outside the copilot trigger (and vice versa)."""
    if skill in catalog.office_skills():
        raise InvalidRunArgs(_OFFICE_ONLY.format(skill=skill))
    if skill not in AGENT_SKILLS:
        raise UnknownSkill(f"unknown agent skill {skill!r}; allowed: {sorted(AGENT_SKILLS)}")
    if skill in _agent_runs.CHAT_SKILLS:
        raise InvalidRunArgs(_CHAT_ONLY)
    if (skill in COPILOT_SKILLS) != (trigger == COPILOT_TRIGGER):
        raise InvalidRunArgs(
            f"skill {skill!r} runs only through POST /v1/copilot/requests"
            if skill in COPILOT_SKILLS
            else f"trigger {COPILOT_TRIGGER!r} is reserved for the copilot skills {sorted(COPILOT_SKILLS)}"
        )


async def start_run(
    skill: str,
    args: dict[str, Any],
    *,
    trigger: str,
    requested_by: str,
    session_date: str | None = None,
    timeout_seconds: float | None = None,
    before_create=None,
) -> str:
    """Register and launch a run (fire-and-forget). Returns the alt-agi run id.

    Raises AgentGatewayBusy when the gateway still runs an earlier harness run, InvalidRunArgs
    for an environment outside paper/live or the agent principal's environments.
    ``timeout_seconds`` shortens the run's wall clock (never beyond AGENT_RUN_TIMEOUT_SECONDS).
    ``before_create`` (async, optional) runs under the run lock right before the run row is
    inserted — a caller-specific admission check (the copilot's per-principal in-flight limit).
    """
    st = state()
    if not settings.AGENT_URL:
        raise AgentTierDisabled("agent tier disabled — ALT_AGI_AGENT_URL is not set")
    _refuse_unstartable(skill, trigger)
    timeout = settings.AGENT_RUN_TIMEOUT_SECONDS
    if timeout_seconds is not None:
        timeout = min(timeout, max(1.0, float(timeout_seconds)))
    args = normalize_args(skill, args, session_date)
    from alt_agi.services.profiles import ProfileSkillRefused, require_skill  # noqa: PLC0415

    try:
        await require_skill(str(args["strategy_id"]), skill)
    except ProfileSkillRefused as exc:
        raise InvalidRunArgs(str(exc)) from None
    session_date = session_date or args.get("session_date")
    async with st.lock:
        if st.active is not None:
            raise AgentBusy(f"agent run {st.active.run_id} ({st.active.skill}) is still active")
        stray = await gateway_stray_run()
        if stray:
            raise AgentGatewayBusy(stray)
        if before_create is not None:
            await before_create()
        run_id = new_run_id()
        await _repo().create(
            run_id=run_id, skill=skill, trigger=trigger, args=args, session_date=session_date, requested_by=requested_by
        )
        st.active = ActiveRun(
            run_id,
            skill,
            f"agent:{settings.AGENT_MODEL or 'gateway-default'}",
            session_date,
            str(args["strategy_id"]),
            str(args["environment"]),
        )
    task = asyncio.create_task(_execute(run_id, skill, args, timeout=timeout))
    st.tasks.add(task)
    task.add_done_callback(st.tasks.discard)
    return run_id


async def status_extras() -> dict[str, Any]:
    """Schedule state for GET /v1/agent/status."""
    out: dict[str, Any] = {}
    try:
        out["schedule"] = await schedule_state()
    except Exception as exc:
        out["schedule"] = {"error": str(exc)}
    try:
        out["budget"] = await usage_state()  # usage only; limits constant (no token budget)
    except Exception as exc:
        out["budget"] = {"error": str(exc)}
    return out


def _as_utc(ts: Any) -> datetime | None:
    if isinstance(ts, datetime):
        return ts
    if isinstance(ts, str):
        try:
            return datetime.fromisoformat(ts.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


def slot_state(attempts: list[dict[str, Any]], now_et: datetime) -> tuple[str, str | None]:
    """("open" | "taken" | "retry_wait" | "exhausted" | "missed", detail) for one scheduled
    slot. "missed" = never attempted and the cutoff has passed (record a skip, do not run)."""
    from alt_agi.storage.agent_runs import ACTIVE_STATUSES, is_retryable_attempt  # noqa: PLC0415

    if not attempts:
        if now_et.time() >= SCHEDULE_RETRY_CUTOFF:
            return "missed", MISSED_REASON
        return "open", None
    if any(a["status"] in ACTIVE_STATUSES or not is_retryable_attempt(a) for a in attempts):
        return "taken", None
    if len(attempts) >= SCHEDULE_MAX_ATTEMPTS:
        return "exhausted", f"{len(attempts)} attempts failed before reaching the agent"
    if now_et.time() >= SCHEDULE_RETRY_CUTOFF:
        return "exhausted", f"retry cutoff {SCHEDULE_RETRY_CUTOFF.strftime('%H:%M')} ET passed"
    last = attempts[-1]
    finished = _as_utc(last.get("finished_at")) or _as_utc(last.get("started_at"))
    backoff = SCHEDULE_RETRY_BACKOFF_SECONDS[min(len(attempts) - 1, len(SCHEDULE_RETRY_BACKOFF_SECONDS) - 1)]
    if finished is not None and (now_et - finished).total_seconds() < backoff:
        return "retry_wait", f"retry {len(attempts) + 1}/{SCHEDULE_MAX_ATTEMPTS} after {backoff}s backoff"
    return "open", f"retry {len(attempts) + 1}/{SCHEDULE_MAX_ATTEMPTS}: {str(last.get('error') or '')[:200]}"


async def schedule_state(now_et: datetime | None = None) -> dict[str, Any]:
    """Today's schedule with the latest attempt (if any) recorded for each entry."""
    st = state()
    now_et = now_et or datetime.now(_ET)
    session_date = now_et.date().isoformat()
    trading = is_trading_day(now_et)
    entries = parse_schedule()
    repo = _repo()
    items = []
    for e in entries:
        attempts = await repo.attempts_for(skill=e.skill, trigger="schedule", session_date=session_date)
        run = attempts[-1] if attempts else None
        slot, detail = slot_state(attempts, now_et)
        items.append(
            {
                "skill": e.skill,
                "at_et": e.at_et,
                "due": trading and now_et.time() >= e.at,
                "run_id": run["run_id"] if run else None,
                "status": run["status"] if run else None,
                "verified": run["verified"] if run else None,
                "outcome": run.get("outcome") if run else None,
                "error": run["error"] if run else None,
                "attempts": len(attempts),
                "slot": slot,
                "retry_pending": slot in ("open", "retry_wait") and bool(attempts),
                "deferred": st.deferrals.get((e.skill, session_date)),
                "detail": detail,
            }
        )

    return {
        "session_date": session_date,
        "trading_day": trading,
        "entries": items,
        "post_close_import": post_close_import.inputs_status(session_date) if trading else None,
    }


_CRON_FIELDS = 5  # minute hour day-of-month month day-of-week


def _cron_time_today(expr: str, now_et: datetime) -> str | None:
    """'M H * * DOW' (DOW: '*', 'a-b' or 'a,b', 0/7=Sunday) → 'HH:MM' when it fires today, else None."""
    parts = expr.split()
    if (
        len(parts) != _CRON_FIELDS
        or parts[2] != "*"
        or parts[3] != "*"
        or not (parts[0].isdigit() and parts[1].isdigit())
    ):
        return None
    dow = now_et.isoweekday() % 7  # cron: 0 = Sunday … 6 = Saturday
    days: set[int] = set()
    for chunk in parts[4].split(","):
        if chunk == "*":
            days |= set(range(7))
        elif "-" in chunk:
            lo, hi = (int(x) for x in chunk.split("-"))
            days |= set(range(lo, hi + 1))
        elif chunk.isdigit():
            days.add(int(chunk) % 7)
    if dow not in days:
        return None
    return f"{int(parts[1]):02d}:{int(parts[0]):02d}"


async def harness_schedule_state(now_et: datetime | None = None) -> list[dict[str, Any]]:
    """Today's EXPECTED Hermes-cron runs (agent-profiles/hermes/altagi/cron-jobs.yaml shipped in
    this image) with the latest harness attempt of each, shaped like ``schedule_state`` entries so
    the scheduled-run missing / failed alerts also cover runs Hermes starts (agentic-first: an
    empty AGENT_SCHEDULE left them unalerted). Event-only jobs are never "expected".

    Office jobs (chief entries with a ``subject``, spec 0009) match only their subject's attempts, so
    two jobs of one office skill (a brief and a wrap) never mask each other; their entry's
    ``metric_label`` is the job name (the gauges keep their ``skill`` label set)."""
    now_et = now_et or datetime.now(_ET)
    if not is_trading_day(now_et):
        return []
    subjects = catalog.office_job_subjects()
    first_session = previous_trading_day(now_et.date()).month != now_et.month
    items = []
    for job in _hermes_jobs(subjects):
        if not first_session and _first_session_only(job.name):
            continue  # staff-review: begin_run refuses it "not due" on every other session (#134)
        at_et = None if job.event_only else _cron_time_today(job.schedule, now_et)
        if at_et is not None:
            items.append(await _harness_entry(job, at_et, subjects.get(job.name), now_et.date().isoformat()))
    return items


def _first_session_only(job_name: str) -> bool:
    """A chief schedule entry with ``first_session`` (spec 0007): expected on the month's first session only."""
    role = catalog.office_registry()[0].get(catalog.OFFICE_ROLE)
    return role is not None and any(s.job == job_name and s.first_session for s in role.schedule)


def _hermes_jobs(subjects: dict[str, str]) -> list[Any]:
    """This release's cron jobs, plus office jobs of the role registry the job file does not list."""
    from alt_agi.ops.hermes_cron import load_jobs  # noqa: PLC0415 — job file of this release

    jobs = list(load_jobs())
    names = {j.name for j in jobs}
    return jobs + [j for name, j in catalog.office_registry()[1].items() if name in subjects and name not in names]


async def _harness_entry(job: Any, at_et: str, subject: str | None, session_date: str) -> dict[str, Any]:
    """One expected Hermes-cron run with its latest harness attempt (an office job: its subject's only)."""
    skill = job.skills[0]
    attempts = await _repo().attempts_for(skill=skill, trigger="harness", session_date=session_date)
    if subject is not None:
        attempts = [a for a in attempts if (a.get("args") or {}).get("subject") == subject]
    run = attempts[-1] if attempts else {}
    return {
        "skill": skill,
        "at_et": at_et,
        "source": "hermes-cron",
        "job": job.name,
        "subject": subject,
        "metric_label": job.name if subject is not None else skill,
        "run_id": run.get("run_id"),
        "status": run.get("status"),
        "verified": run.get("verified"),
        "error": run.get("error"),
        "retry_pending": False,
    }


async def _defer_for_inputs(entry: ScheduleEntry, session_date: str, now_et: datetime) -> str | None:
    """The debrief waits (bounded) for the post-close import; None = start now."""
    if entry.skill != "session-debrief":
        return None

    if post_close_import.settled(session_date, now_et):
        return None
    deadline = post_close_import.give_up_at(session_date)
    if deadline is None or now_et >= deadline:
        return None  # run with args.inputs.status=incomplete — the skill states the gap
    status = post_close_import.inputs_status(session_date, now_et)
    return f"waiting for the post-close import ({status['status']}: {status['detail']})"


def _due_entries(now_et: datetime) -> list[ScheduleEntry] | None:
    """Today's schedule when runs may be scheduled now (agent tier on, trading day, valid
    schedule), else None. An invalid schedule is logged once per distinct error."""
    st = state()
    if not settings.AGENT_URL or not is_trading_day(now_et):
        return None
    try:
        return parse_schedule()
    except ValueError as exc:
        if st.schedule_error_logged != str(exc):
            logger.error("agent_tier: schedule disabled — %s", exc)
            st.schedule_error_logged = str(exc)
        return None


async def _skip_slot(entry: ScheduleEntry, session_date: str, reason: str) -> None:
    await _record_skipped(
        entry.skill, scheduled_args(entry.skill, session_date), session_date=session_date, reason=reason
    )


async def _start_scheduled(entry: ScheduleEntry, session_date: str, detail: str | None) -> tuple[bool, str | None]:
    """Start ``entry``'s run. (stop, run_id): stop=True ends this poll (started, busy or
    deferred); False lets the loop go on to the next entry (the slot was skipped)."""
    st = state()
    try:
        run_id = await start_run(
            entry.skill,
            scheduled_args(entry.skill, session_date),
            trigger="schedule",
            requested_by="scheduler",
            session_date=session_date,
        )
    except AgentBusy:
        return True, None  # retry next poll
    except AgentGatewayBusy as exc:
        st.deferrals[(entry.skill, session_date)] = str(exc)
        logger.warning("agent_tier: scheduled %s deferred — %s", entry.skill, exc)
        return True, None
    except InvalidRunArgs as exc:
        await _skip_slot(entry, session_date, f"invalid scope: {exc}")
        return False, None
    st.deferrals.pop((entry.skill, session_date), None)
    if detail:
        logger.warning("agent_tier: scheduled %s %s", entry.skill, detail)
    return True, run_id


async def _ready_to_start(entry: ScheduleEntry, session_date: str, now_et: datetime) -> bool | None:
    """True = start the slot now; False = skipped or deferred (go on to the next entry);
    None = stop this poll (gateway down)."""
    st = state()
    wait = await _defer_for_inputs(entry, session_date, now_et)
    if wait:
        # The debrief waits for the post-close import, but later slots (regime-review,
        # catalyst-review) do not depend on it: they may start meanwhile. The deferred
        # slot is earlier in the order, so it is picked first once it is ready.
        st.deferrals[(entry.skill, session_date)] = wait
        return False
    # Do not spend a slot attempt while the gateway is down (e.g. alt-agi restarted
    # before the Hermes pod resolves): defer until a probe succeeds. Never raises.
    from alt_agi.agent_tier import gateway  # noqa: PLC0415

    gw = await gateway.probe()
    if not gw.get("up"):
        st.deferrals[(entry.skill, session_date)] = f"agent gateway down: {gw.get('error')}"
        return None
    return True


async def _poll_slot(entry: ScheduleEntry, session_date: str, now_et: datetime) -> tuple[bool, str | None]:
    """One due schedule entry. (stop, run_id) as for ``_start_scheduled``."""
    attempts = await _repo().attempts_for(skill=entry.skill, trigger="schedule", session_date=session_date)
    slot, detail = slot_state(attempts, now_et)
    if slot in ("taken", "exhausted"):
        return False, None
    if slot == "missed":
        await _skip_slot(entry, session_date, MISSED_REASON)
        return False, None
    if slot == "retry_wait" or state().active is not None:
        # sequential: later entries wait for this slot's retry / for the active run to finish
        return True, None
    ready = await _ready_to_start(entry, session_date, now_et)
    if ready is None:
        return True, None
    if not ready:
        return False, None
    return await _start_scheduled(entry, session_date, detail)


async def maybe_start_scheduled(now_et: datetime | None = None) -> str | None:
    """Start the next due scheduled run for today (one at a time).

    Entries run in time order; while any run is active nothing new starts, so the
    schedule is sequential. A slot is done once an attempt is active or finished in a
    way that is final; attempts that never reached the agent (or were orphaned by a
    restart / shutdown) are retried with backoff (``slot_state``). The debrief waits up
    until the post-close import's cutoff (``post_close_import.give_up_at``) without
    blocking later slots. A slot never attempted before SCHEDULE_RETRY_CUTOFF is recorded
    as skipped (missed), never started late.
    """
    now_et = now_et or datetime.now(_ET)
    entries = _due_entries(now_et)
    if entries is None:
        return None
    session_date = now_et.date().isoformat()
    for entry in entries:
        if now_et.time() < entry.at:
            break
        stop, run_id = await _poll_slot(entry, session_date, now_et)
        if stop:
            return run_id
    return None


async def _record_skipped(skill: str, args: dict[str, Any], *, session_date: str, reason: str) -> str:
    run_id = new_run_id()
    await _repo().create_skipped(
        run_id=run_id,
        skill=skill,
        trigger="schedule",
        args=args,
        session_date=session_date,
        requested_by="scheduler",
        reason=reason,
    )
    from alt_agi.observability import AGENT_RUNS, inc_metric  # noqa: PLC0415

    inc_metric(AGENT_RUNS, status="skipped")
    _publish(
        "agent_run_skipped",
        {"run_id": run_id, "skill": skill, "environment": args.get("environment"), "reason": reason},
    )
    logger.warning("agent_tier: scheduled %s skipped for %s — %s", skill, session_date, reason)
    return run_id


# ── Scheduler jobs (alt_agi/scheduler/jobs.py registers them in this order, group
# "agent", every AGENT_POLL_INTERVAL_SECONDS after the previous round completes) ──
# The agent group always runs (gateway probe + agent metrics, so a missing tier is
# visible to the alert rules); runs are scheduled only when AGENT_URL is set. Each job
# guards and logs its own errors so one failure never skips the others.


async def startup_sweep() -> None:
    """``on_start`` of the agent group: mark orphaned runs (previous process) as error."""
    try:
        await stop_orphans()
    except Exception:
        logger.warning("agent_tier: orphan sweep failed", exc_info=True)


async def gateway_probe_job() -> None:
    from alt_agi.agent_tier import gateway  # noqa: PLC0415

    try:
        await gateway.probe()
    except Exception:
        logger.warning("agent_tier: gateway probe error", exc_info=True)


async def metrics_job() -> None:
    try:
        from alt_agi.agent_tier.value import refresh_metrics  # noqa: PLC0415

        await refresh_metrics()
    except Exception:
        logger.warning("agent_tier: metrics refresh failed", exc_info=True)


async def experiment_claim_expiry_job() -> None:
    """Experiment-loop claims past their TTL → QUEUED / FAILED by attempts."""
    try:
        from alt_agi.storage.experiment_loop import ExperimentLoopRepo  # noqa: PLC0415

        await ExperimentLoopRepo(get_duck()).expire_claims(settings.EXPERIMENT_MAX_ATTEMPTS)
    except Exception:
        logger.warning("agent_tier: experiment claim expiry failed", exc_info=True)


async def schedule_job() -> None:
    try:
        from alt_agi.agent_tier.harness_runs import expire_abandoned  # noqa: PLC0415

        await expire_abandoned()  # a harness run that never called end_run
        run_id = await maybe_start_scheduled()
        if run_id:
            logger.info("agent_tier: scheduled run started run=%s", run_id)
            return
    except Exception:
        logger.error("agent_tier: scheduler error", exc_info=True)


async def shutdown() -> None:
    st = state()
    for task in list(st.tasks):
        task.cancel()
    for task in list(st.tasks):
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task
