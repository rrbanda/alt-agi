"""Runs the agent harness starts itself (Hermes cron jobs, Hermes webhook routes).

Agentic-first split (docs/concepts/agent-tier.md, "Who does what"): Hermes owns WHEN an
agent runs — its cron scheduler and webhook platform fire jobs that load the reviewed
alt-agi skill from the mounted skills directory. alt-agi owns provenance and verification:
the job's first tool call, ``begin_run(skill)``, registers the run (an ``agent_runs`` row,
the single active run, the run's evidence ledger and write scope) and its last,
``end_run()``, verifies it with the same outcome / grounding checks as a run alt-agi
submitted. No agent logic lives here — only the run's admission rules and bookkeeping.

Admission (``begin_run``): an agent principal; a schedulable skill (copilots stay
UI-initiated); a NYSE trading day for the session; no other active run (``busy``); not a
second verified run of the same skill for the same session (``duplicate``). The run is
stamped ``trigger=harness`` with the reviewed skill text's sha256 (the same files Hermes
loads, mounted read-only from this repository's release).

A run that never calls ``end_run`` is timed out after AGENT_RUN_TIMEOUT_SECONDS
(``expire_abandoned``, a scheduler job).
"""

from __future__ import annotations

import hashlib
import logging
import uuid
from datetime import datetime, UTC
from typing import Any
from zoneinfo import ZoneInfo

from alt_agi.agent_tier.catalog import AGENT_SKILLS, load_skill_text, normalize_args
from alt_agi.agent_tier.execution import _record_finished
from alt_agi.agent_tier.schedule import scheduled_args
from alt_agi.agent_tier.scope import AgentToolRefused
from alt_agi.agent_tier.verification import verify_outcome
from alt_agi.config import settings
from alt_agi.market_calendar import is_trading_day
from alt_agi.services.agent_runs import COPILOT_SKILLS, ActiveRun, agent_tier_state
from alt_agi.storage.agent_runs import AgentRunRepo
from alt_agi.storage.duckdb_database import get_duck

logger = logging.getLogger(__name__)

HARNESS_TRIGGER = "harness"
# Event skills run on any day (alerts do not wait for a session) and are deduplicated per
# subject (the alert fingerprint), not per session.
EVENT_SKILLS = frozenset({"alert-investigation"})
_ET = ZoneInfo("America/New_York")


class NotSchedulable(AgentToolRefused):
    def __init__(self, skill: str, allowed: frozenset[str]) -> None:
        super().__init__(f"begin_run: {skill!r} is not a schedulable alt-agi skill {sorted(allowed)}")


class NotATradingDay(AgentToolRefused):
    def __init__(self, day: str) -> None:
        super().__init__(f"not a trading day: {day} is not an NYSE session — nothing to run, end here")


class MissingSubject(AgentToolRefused):
    def __init__(self, skill: str) -> None:
        super().__init__(f"begin_run: {skill} needs subject=<the alert fingerprint from the trigger context>")


class RunBusy(AgentToolRefused):
    def __init__(self, run: ActiveRun) -> None:
        super().__init__(f"busy: alt-agi run {run.run_id} ({run.skill}) is still active")


class DuplicateRun(AgentToolRefused):
    def __init__(self, skill: str, day: str, run_id: str) -> None:
        super().__init__(f"duplicate: {skill} already has a verified run for {day} ({run_id}) — end here")


class NoSkillText(AgentToolRefused):
    def __init__(self, skill: str) -> None:
        super().__init__(f"skill {skill!r} has no reviewed SKILL.md in alt-agi")


class NoActiveRun(AgentToolRefused):
    def __init__(self) -> None:
        super().__init__("end_run: no active alt-agi run")


class NotStartedByBeginRun(AgentToolRefused):
    def __init__(self) -> None:
        super().__init__("end_run: the active run was started by alt-agi, not by begin_run")


def _repo() -> AgentRunRepo:
    return AgentRunRepo(get_duck())


def schedulable_skills() -> frozenset[str]:
    return frozenset(AGENT_SKILLS - COPILOT_SKILLS)


def _skill_sha256(skill: str) -> str:
    text = load_skill_text(skill)
    if text is None:
        raise NoSkillText(skill)
    return hashlib.sha256(text.encode()).hexdigest()


async def _refuse_duplicate(skill: str, session_date: str, subject: str | None) -> None:
    # A verified run of this skill for this session from either path (Hermes cron or
    # alt-agi's own schedule, during the migration) means the slot is done.
    attempts = []
    for trigger in (HARNESS_TRIGGER, "schedule"):
        attempts += await _repo().attempts_for(skill=skill, trigger=trigger, session_date=session_date)
    done = [
        a
        for a in attempts
        if a.get("verified") and (subject is None or (a.get("args") or {}).get("subject") == subject)
    ]
    if done:
        raise DuplicateRun(skill, session_date, done[-1]["run_id"])


async def begin_harness_run(
    principal: str, skill: str, session_date: str | None, label: str | None, subject: str | None = None
) -> dict[str, Any]:
    """Register a harness-initiated run as the active run; returns its scope."""
    st = agent_tier_state()
    if skill not in schedulable_skills():
        raise NotSchedulable(skill, schedulable_skills())
    day = session_date or datetime.now(_ET).date().isoformat()
    if skill not in EVENT_SKILLS and not is_trading_day(datetime.fromisoformat(day)):
        raise NotATradingDay(day)
    if skill in EVENT_SKILLS and not subject:
        raise MissingSubject(skill)
    sha = _skill_sha256(skill)
    args = normalize_args(skill, scheduled_args(skill, day), day)
    if subject:
        args["subject"] = subject[:200]
    async with st.lock:
        if st.active is not None:
            raise RunBusy(st.active)
        await _refuse_duplicate(skill, day, args.get("subject"))
        run_id = f"agr_{uuid.uuid4().hex}"
        repo = _repo()
        await repo.create(
            run_id=run_id, skill=skill, trigger=HARNESS_TRIGGER, args=args, session_date=day, requested_by=principal
        )
        await repo.update(
            run_id,
            status="running",
            runtime={"initiated_by": "hermes", "label": (label or "")[:200], "skill_sha256": sha},
        )
        st.active = ActiveRun(run_id, skill, "agent:hermes", day, str(args["strategy_id"]), str(args["environment"]))
    logger.info("agent_tier: harness run %s started skill=%s session=%s by=%s", run_id, skill, day, principal)
    return {"run_id": run_id, "skill": skill, **args, "skill_sha256": sha}


async def end_harness_run(principal: str, note: str | None) -> dict[str, Any]:
    """Verify and finish the active harness run; returns the verification outcome."""
    st = agent_tier_state()
    run = st.active
    if run is None:
        raise NoActiveRun
    row = await _repo().get(run.run_id) or {}
    if row.get("trigger") != HARNESS_TRIGGER:
        raise NotStartedByBeginRun
    runtime = {**(row.get("runtime") or {}), "end_note": (note or "")[:500], "ended_by": principal}
    fields = await verify_outcome(run.run_id, run.skill, row, runtime)
    st.active = None
    await _record_finished(_repo(), run.run_id, run.skill, row.get("args") or {}, fields)
    return {
        "run_id": run.run_id,
        "verified": fields["verified"],
        "outcome": fields.get("outcome"),
        "problems": fields.get("error"),
    }


async def expire_abandoned(now: datetime | None = None) -> str | None:
    """Time out the active harness run if it outlived AGENT_RUN_TIMEOUT_SECONDS."""
    st = agent_tier_state()
    run = st.active
    if run is None:
        return None
    row = await _repo().get(run.run_id) or {}
    started = row.get("started_at")
    if isinstance(started, str):
        started = datetime.fromisoformat(started)
    if row.get("trigger") != HARNESS_TRIGGER or not isinstance(started, datetime):
        return None
    age = ((now or datetime.now(UTC)) - started).total_seconds()
    if age < settings.AGENT_RUN_TIMEOUT_SECONDS:
        return None
    st.active = None
    fields = {
        "status": "timeout",
        "verified": False,
        "error": f"harness run never called end_run within {settings.AGENT_RUN_TIMEOUT_SECONDS:.0f}s",
        "runtime": row.get("runtime") or {},
    }
    await _record_finished(_repo(), run.run_id, run.skill, row.get("args") or {}, fields)
    logger.warning("agent_tier: harness run %s timed out (no end_run)", run.run_id)
    return run.run_id
