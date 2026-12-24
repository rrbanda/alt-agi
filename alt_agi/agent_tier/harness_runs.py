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
(``expire_abandoned``, a scheduler job); a pot-preopen run after its own 240 s (spec 0007), and it
starts only once the pot's pre-open (or event) check of the session is stored. An office skill whose
chief schedule entries are all ``first_session`` (staff-review) is refused ``not due`` except on the
month's first trading day.

Chat (Hermes' Mattermost platform): a chat principal (AGENT_CHAT_PRINCIPALS) may begin only
``chat-action`` and no other principal may; the run takes the CHAT slot (never ``busy``
because of a scheduled run, never blocking one), any day, no per-session dedupe, stamped
``trigger=chat``. The human approval of each write happens in Hermes (an untrusted MCP
server), not here.

Office (spec 0009): the office skills (the chief role's ``skills`` in roles.yaml) are begun only
by a CHIEF_PRINCIPALS principal, and a chief principal begins only them. The run takes the OFFICE
slot (never ``busy`` because of a main or chat run, never blocking one), is bound to the chief
that began it, stamped ``trigger=harness``, needs a trading day and a ``subject`` declared by a
chief schedule entry whose cron job runs the skill (dedupe per skill, subject and session), skips
the ALT-ORB-01 profile check and takes the chief token's one account environment.
"""

from __future__ import annotations

import hashlib
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from alt_agi.agent_tier import catalog
from alt_agi.agent_tier.catalog import AGENT_SKILLS, load_skill_text, normalize_args
from alt_agi.agent_tier.execution import _record_finished
from alt_agi.agent_tier.schedule import scheduled_args
from alt_agi.agent_tier.scope import AgentToolRefused
from alt_agi.agent_tier.verification import verify_outcome
from alt_agi.config import settings
from alt_agi.market_calendar import is_trading_day, previous_trading_day
from alt_agi.services.agent_runs import (
    CHAT_SKILL,
    CHAT_SKILLS,
    CHAT_TRIGGER,
    COPILOT_SKILLS,
    ActiveRun,
    agent_tier_state,
    is_chat_principal,
    is_chief_principal,
    office_run_of,
)
from alt_agi.storage.agent_runs import AgentRunRepo
from alt_agi.storage.duckdb_database import get_duck

logger = logging.getLogger(__name__)

HARNESS_TRIGGER = "harness"
# Event skills run on any day (alerts do not wait for a session) and are deduplicated per
# subject (the alert fingerprint), not per session.
EVENT_SKILLS = frozenset({"alert-investigation"})
_ET = ZoneInfo("America/New_York")
# A pot's pre-open voice (spec 0007): it waits for the stored pre-open check, and its harness run times
# out after its own limit (one hung pot must not hold the main slot past the other pots' 09:28 deadline).
PRE_OPEN_SKILL = "pot-preopen"
SKILL_RUN_TIMEOUT_SECONDS: dict[str, float] = {PRE_OPEN_SKILL: 240.0}


def run_timeout_seconds(skill: str) -> float:
    """A harness run's limit without end_run: the skill's own, else AGENT_RUN_TIMEOUT_SECONDS."""
    return SKILL_RUN_TIMEOUT_SECONDS.get(skill, settings.AGENT_RUN_TIMEOUT_SECONDS)


class PublicOnlySkill(AgentToolRefused):
    def __init__(self, skill: str) -> None:
        super().__init__(f"begin_run: {skill} runs only on a public-only principal (spec 0017)")


def _refuse_non_public_research(principal: str, skill: str) -> None:
    """Strategy Lab research never sees account data: only a public-only principal may begin it."""
    if skill == "strategy-research" and principal not in settings.agent_public_principals:
        raise PublicOnlySkill(skill)


class NotSchedulable(AgentToolRefused):
    def __init__(self, skill: str, allowed: frozenset[str]) -> None:
        super().__init__(f"begin_run: {skill!r} is not a schedulable alt-agi skill {sorted(allowed)}")


class ChatSkillOnly(AgentToolRefused):
    def __init__(self, principal: str, skill: str) -> None:
        super().__init__(
            f"begin_run: chat principal {principal!r} may begin only {sorted(CHAT_SKILLS)} (got {skill!r})"
            if is_chat_principal(principal)
            else f"begin_run: {skill!r} is begun only from chat (an ALT_AGI_AGENT_CHAT_PRINCIPALS principal)"
        )


class OfficeSkillOnly(AgentToolRefused):
    def __init__(self, principal: str, skill: str) -> None:
        super().__init__(
            f"begin_run: chief principal {principal!r} may begin only the office skills (got {skill!r})"
            if is_chief_principal(principal)
            else f"begin_run: {skill!r} is an office skill, begun only by @chief (a chief principal)"
        )


class OfficeSubjectRefused(AgentToolRefused):
    def __init__(self, skill: str, subject: str | None, allowed: frozenset[str]) -> None:
        got = "no subject" if not subject else f"subject {subject!r}"
        super().__init__(
            f"begin_run: {skill} needs the job's declared subject {sorted(allowed)} (given in its prompt); got {got}"
        )


class OfficeEnvironmentRefused(AgentToolRefused):
    def __init__(self, principal: str) -> None:
        super().__init__(
            f"begin_run: chief principal {principal!r} needs a token whose environments hold exactly one "
            "account environment (paper or live, optionally plus public) — the office run takes it"
        )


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


class NoStoredCheck(AgentToolRefused):
    def __init__(self, strategy_id: str, day: str) -> None:
        super().__init__(f"no stored check: {strategy_id} has no profile check for {day} — nothing to review, end here")


class NoPreOpenCheck(AgentToolRefused):
    def __init__(self, strategy_id: str, day: str) -> None:
        super().__init__(
            f"no stored pre-open check: {strategy_id} has no pre-open (or event) profile check for {day} yet — "
            "end here (a retry may find it)"
        )


class NotDue(AgentToolRefused):
    def __init__(self, skill: str, day: str) -> None:
        super().__init__(f"not due: {skill} runs only on the month's first trading day ({day} is not) — end here")


class NoSkillText(AgentToolRefused):
    def __init__(self, skill: str) -> None:
        super().__init__(f"skill {skill!r} has no reviewed SKILL.md in alt-agi")


class SkillNotOnProfile(AgentToolRefused):
    def __init__(self, detail: str) -> None:
        super().__init__(f"begin_run: {detail}")


class NoActiveRun(AgentToolRefused):
    def __init__(self) -> None:
        super().__init__("end_run: no active alt-agi run")


class NotStartedByBeginRun(AgentToolRefused):
    def __init__(self) -> None:
        super().__init__("end_run: the active run was started by alt-agi, not by begin_run")


def _repo() -> AgentRunRepo:
    return AgentRunRepo(get_duck())


def schedulable_skills() -> frozenset[str]:
    return frozenset(AGENT_SKILLS - COPILOT_SKILLS - CHAT_SKILLS)


def _skill_sha256(skill: str) -> str:
    text = load_skill_text(skill)
    if text is None:
        raise NoSkillText(skill)
    return hashlib.sha256(text.encode()).hexdigest()


async def _refuse_duplicate(skill: str, session_date: str, subject: str | None, strategy_id: str) -> None:
    # A verified run of this skill for this session AND strategy from either path (Hermes cron or
    # alt-agi's own schedule, during the migration) means the slot is done. Per strategy: every
    # advisory profile has its own daily review (ALT-ORB-01's jobs have one strategy, unchanged).
    attempts = []
    for trigger in (HARNESS_TRIGGER, "schedule"):
        attempts += await _repo().attempts_for(skill=skill, trigger=trigger, session_date=session_date)
    done = [
        a
        for a in attempts
        if a.get("verified")
        and (subject is None or (a.get("args") or {}).get("subject") == subject)
        and (a.get("args") or {}).get("strategy_id", strategy_id) == strategy_id
    ]
    if done:
        raise DuplicateRun(skill, session_date, done[-1]["run_id"])


async def _run_args(skill: str, day: str, strategy_id: str | None) -> dict[str, Any]:
    """Scheduled args; a profile run takes the profile's strategy and its own account environment."""
    raw = scheduled_args(skill, day)
    if strategy_id:
        from alt_agi.services.profiles import get_profile  # noqa: PLC0415

        raw["strategy_id"] = strategy_id
        profile = await get_profile(strategy_id)
        if profile is not None and profile.decision_right == "advise":
            raw["environment"] = profile.environment
    return raw


async def _require_stored_check(skill: str, strategy_id: str, day: str, environment: str) -> None:
    """A profile review starts only once that day's deterministic ProfileCheck is stored; a pot's
    pre-open voice only once that day's pre-open (or event re-check) check is (spec 0007)."""
    if skill not in ("profile-review", PRE_OPEN_SKILL):
        return
    from alt_agi.agent_tier.clean_no_op import pre_open_check_of  # noqa: PLC0415
    from alt_agi.services.profile_checks import latest_check  # noqa: PLC0415

    check = await latest_check(strategy_id, environment, date.fromisoformat(day))
    if skill == PRE_OPEN_SKILL and not pre_open_check_of(check, day):
        raise NoPreOpenCheck(strategy_id, day)
    if check is None:
        raise NoStoredCheck(strategy_id, day)


def _first_session_of_month(day: str) -> bool:
    session = date.fromisoformat(day)
    return previous_trading_day(session).month != session.month


async def _profile_allows(strategy_id: str, skill: str) -> None:
    from alt_agi.agent_tier.lab_runs import LAB_SKILLS  # noqa: PLC0415
    from alt_agi.services.profiles import ProfileSkillRefused, require_skill  # noqa: PLC0415

    if skill in LAB_SKILLS:  # Strategy Lab runs (spec 0017) are about a lab idea, never a strategy profile
        return

    try:
        await require_skill(strategy_id, skill)
    except ProfileSkillRefused as exc:
        raise SkillNotOnProfile(str(exc)) from None


@dataclass(frozen=True)
class BeginRequest:
    """What a harness job asks begin_run for (the skill; the rest optional)."""

    skill: str
    session_date: str | None = None
    label: str | None = None
    subject: str | None = None
    strategy_id: str | None = None


async def begin_harness_run(principal: str, req: BeginRequest) -> dict[str, Any]:
    """Register a harness-initiated run as the active run of the caller's slot; returns its scope."""
    skill, session_date, label, subject, strategy_id = (
        req.skill,
        req.session_date,
        req.label,
        req.subject,
        req.strategy_id,
    )
    chief = is_chief_principal(principal)
    if chief != (skill in catalog.office_skills()):
        raise OfficeSkillOnly(principal, skill)
    if chief:
        return await _begin_office_run(principal, req)
    chat = is_chat_principal(principal)
    if chat != (skill in CHAT_SKILLS):
        raise ChatSkillOnly(principal, skill)
    if chat:
        return await _begin_chat_run(principal, session_date, label, strategy_id, skill)
    st = agent_tier_state()
    if skill not in schedulable_skills():
        raise NotSchedulable(skill, schedulable_skills())
    _refuse_non_public_research(principal, skill)
    day = session_date or datetime.now(_ET).date().isoformat()
    if skill not in EVENT_SKILLS and not is_trading_day(datetime.fromisoformat(day)):
        raise NotATradingDay(day)
    if skill in EVENT_SKILLS and not subject:
        raise MissingSubject(skill)
    sha = _skill_sha256(skill)
    args = normalize_args(skill, await _run_args(skill, day, strategy_id), day)
    await _profile_allows(str(args["strategy_id"]), skill)
    await _require_stored_check(skill, str(args["strategy_id"]), day, str(args["environment"]))
    if subject:
        args["subject"] = subject[:200]
    async with st.lock:
        if st.active is not None:
            raise RunBusy(st.active)
        await _refuse_duplicate(skill, day, args.get("subject"), str(args["strategy_id"]))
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


async def _chat_args(principal: str, day: str, strategy_id: str | None, skill: str = CHAT_SKILL) -> dict[str, Any]:
    """ALT-ORB-01 by default; a person's own advisory pot (its environment) when named. A Strategy Lab
    chat run (spec 0017) is about a lab idea, never a pot: the default scope, no profile check."""
    args = normalize_args(CHAT_SKILL, scheduled_args(CHAT_SKILL, day), day)
    if skill != CHAT_SKILL:
        return args
    if not strategy_id or strategy_id == args["strategy_id"]:
        await _profile_allows(str(args["strategy_id"]), CHAT_SKILL)
        return args
    from alt_agi.contracts.errors import DomainError  # noqa: PLC0415
    from alt_agi.services.pot_changes import owned_pot  # noqa: PLC0415

    try:
        profile = await owned_pot(principal, strategy_id)
    except DomainError as exc:
        raise SkillNotOnProfile(str(exc.detail)) from None
    return {**args, "strategy_id": profile.strategy_id, "environment": profile.environment}


async def _begin_chat_run(
    principal: str,
    session_date: str | None,
    label: str | None,
    strategy_id: str | None = None,
    skill: str = CHAT_SKILL,
) -> dict[str, Any]:
    """A chat run in the chat slot (chat-action or a lab chat skill): any day, no dedupe."""
    st = agent_tier_state()
    day = session_date or datetime.now(_ET).date().isoformat()
    sha = _skill_sha256(skill)
    args = await _chat_args(principal, day, strategy_id, skill)
    async with st.lock:
        if st.chat is not None:
            raise RunBusy(st.chat)
        run_id = f"agr_{uuid.uuid4().hex}"
        repo = _repo()
        await repo.create(
            run_id=run_id, skill=skill, trigger=CHAT_TRIGGER, args=args, session_date=day, requested_by=principal
        )
        await repo.update(
            run_id,
            status="running",
            runtime={"initiated_by": "hermes-chat", "label": (label or "")[:200], "skill_sha256": sha},
        )
        st.chat = ActiveRun(run_id, skill, "agent:hermes", day, str(args["strategy_id"]), str(args["environment"]))
    logger.info("agent_tier: chat run %s (%s) started session=%s by=%s", run_id, skill, day, principal)
    return {"run_id": run_id, "skill": skill, **args, "skill_sha256": sha}


def _office_environment(principal: str) -> str:
    """The chief token's one account environment (auth off: the schedule environment)."""
    env = catalog.office_environment(principal)
    if env is None:
        raise OfficeEnvironmentRefused(principal)
    return env


async def _begin_office_run(principal: str, req: BeginRequest) -> dict[str, Any]:
    """An office-skill run in the office slot, bound to ``principal`` (spec 0009)."""
    st = agent_tier_state()
    skill = req.skill
    if skill not in schedulable_skills():
        raise NotSchedulable(skill, schedulable_skills())
    environment = _office_environment(principal)
    day = req.session_date or datetime.now(_ET).date().isoformat()
    if not is_trading_day(datetime.fromisoformat(day)):
        raise NotATradingDay(day)
    if catalog.office_first_session_only(skill) and not _first_session_of_month(day):
        raise NotDue(skill, day)
    allowed = catalog.office_subjects(skill)
    subject = req.subject
    if not subject or subject not in allowed:
        raise OfficeSubjectRefused(skill, subject, allowed)
    sha = _skill_sha256(skill)
    # the default strategy (no profile check: office skills are never on the ALT-ORB-01 profile)
    args = {
        "session_date": day,
        "strategy_id": settings.AGENT_SCHEDULE_STRATEGY_ID or "ALT-ORB-01",
        "environment": environment,
        "subject": subject,
    }
    async with st.lock:
        if st.office is not None:
            raise RunBusy(st.office)
        await _refuse_duplicate(skill, day, subject, str(args["strategy_id"]))
        run_id = f"agr_{uuid.uuid4().hex}"
        repo = _repo()
        await repo.create(
            run_id=run_id, skill=skill, trigger=HARNESS_TRIGGER, args=args, session_date=day, requested_by=principal
        )
        await repo.update(
            run_id,
            status="running",
            runtime={"initiated_by": "hermes-office", "label": (req.label or "")[:200], "skill_sha256": sha},
        )
        st.office = ActiveRun(
            run_id, skill, "agent:hermes", day, str(args["strategy_id"]), environment, requested_by=principal
        )
    logger.info("agent_tier: office run %s started skill=%s subject=%s by=%s", run_id, skill, subject, principal)
    return {"run_id": run_id, "skill": skill, **args, "skill_sha256": sha}


def _take_slot(principal: str) -> ActiveRun | None:
    st = agent_tier_state()
    if is_chief_principal(principal):
        return office_run_of(principal)
    return st.chat if is_chat_principal(principal) else st.active


def _clear_slot(run: ActiveRun) -> None:
    st = agent_tier_state()
    if st.office is not None and st.office.run_id == run.run_id:
        st.office = None
    elif st.chat is not None and st.chat.run_id == run.run_id:
        st.chat = None
    elif st.active is not None and st.active.run_id == run.run_id:
        st.active = None


async def end_harness_run(principal: str, note: str | None) -> dict[str, Any]:
    """Verify and finish the caller's slot's harness / chat run; returns the verification outcome."""
    run = _take_slot(principal)
    if run is None:
        raise NoActiveRun
    row = await _repo().get(run.run_id) or {}
    if row.get("trigger") not in (HARNESS_TRIGGER, CHAT_TRIGGER):
        raise NotStartedByBeginRun
    runtime = {**(row.get("runtime") or {}), "end_note": (note or "")[:500], "ended_by": principal}
    fields = await verify_outcome(run.run_id, run.skill, row, runtime)
    _clear_slot(run)
    await _record_finished(_repo(), run.run_id, run.skill, row.get("args") or {}, fields)
    return {
        "run_id": run.run_id,
        "verified": fields["verified"],
        "outcome": fields.get("outcome"),
        "problems": fields.get("error"),
    }


async def expire_abandoned(now: datetime | None = None) -> str | None:
    """Time out an active harness / chat / office run that outlived its limit — AGENT_RUN_TIMEOUT_SECONDS,
    or the skill's own (pot-preopen: 240 s) — (returns the first run id timed out)."""
    st = agent_tier_state()
    runs = (st.active, st.chat, st.office)
    expired = [rid for run in runs if run is not None and (rid := await _expire(run, now))]
    return expired[0] if expired else None


async def _expire(run: ActiveRun, now: datetime | None) -> str | None:
    row = await _repo().get(run.run_id) or {}
    started = row.get("started_at")
    if isinstance(started, str):
        started = datetime.fromisoformat(started)
    if row.get("trigger") not in (HARNESS_TRIGGER, CHAT_TRIGGER) or not isinstance(started, datetime):
        return None
    age = ((now or datetime.now(UTC)) - started).total_seconds()
    limit = run_timeout_seconds(run.skill)
    if age < limit:
        return None
    _clear_slot(run)
    fields = {
        "status": "timeout",
        "verified": False,
        "error": f"harness run never called end_run within {limit:.0f}s",
        "runtime": row.get("runtime") or {},
    }
    await _record_finished(_repo(), run.run_id, run.skill, row.get("args") or {}, fields)
    logger.warning("agent_tier: harness run %s timed out (no end_run)", run.run_id)
    return run.run_id
