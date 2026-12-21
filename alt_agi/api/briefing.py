"""The agent office's accountability reads (spec 0003) — deterministic, read-only, no LLM.

GET /v1/briefing?session_date=&role=           (read) — decisions (what, why, deadline, safe default,
    links), the session's deliverables on time / late / missed, and info per role
GET /v1/agent/roles/scorecard?window_days=30   (read) — per role: deliverables on time, verified rate,
    findings confirmed (automatic signals), experiment verdicts, approval health and tokens

Readers: any read principal (environment rules apply to every item), the run-reader (alt-infra's
bridge renders the brief / wrap and decision cards from /v1/briefing), @chief (CHIEF_PRINCIPALS,
read-only everywhere) and HolmesGPT (HOLMESGPT_PRINCIPALS, /v1/briefing with role=sre only: ops facts).

The office schedule (jobs, deadlines, weekdays, the per-pot slot, skill → role) comes from the role
registry ``agent-profiles/hermes/roles.yaml`` and the job file ``cron-jobs.yaml`` of this release.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from fastapi import APIRouter, Depends, Query

from alt_agi.agent_tier import catalog
from alt_agi.agent_tier import roles as office
from alt_agi.agent_tier.skill_outputs import SKILL_SPECS
from alt_agi.api.auth import require_token
from alt_agi.config import settings
from alt_agi.config.roles import Role, role_registry
from alt_agi.contracts.errors import Forbidden
from alt_agi.market_calendar import ET
from alt_agi.ops import hermes_cron
from alt_agi.services import briefing as briefing_svc
from alt_agi.services import scorecards
from alt_agi.services.deliverables import OfficeSchedule, PotSlot, PreOpenSlot, ScheduledJob, cron_weekdays
from alt_agi.services.principals import Principal

router = APIRouter(tags=["office"])

BriefingRole = Literal["chief", "pm", "analyst", "coach", "product", "sre"]
CHAT_SKILL = "chat-action"


def _registry() -> tuple[dict[str, office.OfficeRole], dict[str, hermes_cron.DesiredJob]]:
    """roles.yaml + cron-jobs.yaml of this release (cached; the same registry ``begin_run`` takes the
    office skills and their subjects from)."""
    return catalog.office_registry()


def _clock(hhmm: str):
    return datetime.strptime(hhmm, "%H:%M").time()  # noqa: DTZ007 — a wall-clock time, ET by contract


def _scheduled_jobs(
    roles: dict[str, office.OfficeRole], jobs: dict[str, hermes_cron.DesiredJob], replaced: str | None
) -> tuple[ScheduledJob, ...]:
    """Every clock-deadline job (event-only jobs have none; the job the per-pot jobs replace is
    counted per pot instead)."""
    schedule_env = settings.AGENT_SCHEDULE_ENVIRONMENT or "paper"
    out = []
    for role in roles.values():
        # office jobs (chief) run in the office slot, in the chief token's account environment
        office_env = catalog.office_environment(role.principal) if role.name == catalog.OFFICE_ROLE else None
        env = office_env or schedule_env
        for slot in role.schedule:
            job = jobs.get(slot.job)
            if slot.deadline is None or job is None or job.event_only or slot.job == replaced:
                continue
            weekdays = cron_weekdays(job.schedule)
            skill = job.skills[0]
            scope = SKILL_SPECS[skill].scope if skill in SKILL_SPECS else "account"
            visible_in = "public" if scope == "public" else env
            # an office job (chief) matches only its own subject's attempts: one skill, two jobs a session
            out.append(
                ScheduledJob(
                    role.name, slot.job, skill, _clock(slot.deadline), weekdays, visible_in, slot.subject,
                    slot.first_session,
                )
            )  # fmt: skip
    return tuple(out)


def _pot_slot(coach: office.OfficeRole) -> PotSlot | None:
    spec = coach.pot_jobs
    if spec is None:
        return None
    return PotSlot(
        coach.name, _clock(spec.time), spec.stagger_minutes, spec.deadline_minutes,
        cron_weekdays(f"0 0 * * {spec.days}"), lambda sid: hermes_cron.Pot(sid).job_name,
    )  # fmt: skip


def _pre_open_slot(coach: office.OfficeRole) -> PreOpenSlot | None:
    spec = coach.pot_jobs.pre_open if coach.pot_jobs else None
    if spec is None:
        return None
    return PreOpenSlot(
        coach.name, spec.skills[0], _clock(spec.time), spec.stagger_minutes, _clock(spec.deadline),
        cron_weekdays(f"0 0 * * {spec.days}"), lambda sid: hermes_cron.Pot(sid).preopen_name,
    )  # fmt: skip


def office_schedule() -> OfficeSchedule:
    """The office's deliverable schedule from roles.yaml and cron-jobs.yaml (per-pot jobs replace the
    single-profile pot review they name)."""
    roles, jobs = _registry()
    coach = next((r for r in roles.values() if r.pot_jobs), None)
    replaced = coach.pot_jobs.replaces if coach and coach.pot_jobs else None
    skill_roles = {skill: role.name for role in roles.values() for skill in role.skills}
    strategy_chat = next((r.name for r in roles.values() if CHAT_SKILL in r.also_uses), None)
    chat_roles = (strategy_chat or "pm", skill_roles.get(CHAT_SKILL, "coach"))
    pot_slot = _pot_slot(coach) if coach is not None else None
    pre_open = _pre_open_slot(coach) if coach is not None else None
    scheduled = _scheduled_jobs(roles, jobs, replaced)
    return OfficeSchedule(tuple(roles), scheduled, pot_slot, skill_roles, chat_roles, pre_open)


def _sre_only(principal: Principal, role: str | None) -> str | None:
    """HolmesGPT reads the briefing only as @sre (ops facts, no decisions)."""
    if principal.authenticated and role_registry().has(principal.name, Role.HOLMESGPT):
        if role not in (None, briefing_svc.SRE):
            raise Forbidden(
                detail={
                    "error": "ROLE_PRINCIPAL_FORBIDDEN",
                    "principal": principal.name,
                    "detail": "this principal reads the briefing as role=sre only",
                }
            )
        return briefing_svc.SRE
    return role


@router.get("/v1/briefing")
async def get_briefing(
    session_date: date | None = Query(None, description="NYSE session (YYYY-MM-DD); default today ET"),
    role: BriefingRole | None = Query(None, description="One office role; omitted or chief = the whole office"),
    _principal: Principal = Depends(require_token),
) -> dict:
    """The office briefing: decisions (stable id, what, why, deadline, safe default = do nothing, links), the
    session's deliverables on time / late / missed / pending, and info per role. Deterministic, read-only."""
    as_role = _sre_only(_principal, role)
    session = session_date or datetime.now(ET).date()
    return await briefing_svc.briefing(office_schedule(), _principal, session, as_role)


@router.get("/v1/agent/roles/scorecard")
async def get_role_scorecards(
    window_days: int = Query(30, ge=1, le=92), _principal: Principal = Depends(require_token)
) -> dict:
    """Per office role over the window: deliverables on time, verified rate, defects confirmed by automatic
    signals (admin reviews informational), experiment verdicts, approval health and tokens."""
    return await scorecards.role_scorecards(office_schedule(), _principal, window_days)
