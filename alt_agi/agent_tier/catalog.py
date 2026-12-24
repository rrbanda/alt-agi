"""Agent-tier catalogue: the skills the agent tier may run, their reviewed SKILL.md text
(delivered inline to the agent), the scope a run is stamped with and the errors raised
when a run cannot start."""

from __future__ import annotations

import functools
from pathlib import Path
from typing import Any

from alt_agi.config import settings

from alt_agi.services import agent_runs as _agent_runs

# Skills the agent tier may run (directories under skills/). The former ORB hot-path
# skills (market-regime, catalyst-research, opportunity-ranking) are retired.
# Advisory-profile skills (contracts.profile.ADVISE_SKILLS). Not on ALT-ORB-01; a run starts only
# when the stored profile lists the skill.
PROFILE_SKILLS = frozenset({"profile-review", "profile-copilot", "profile-feedback", "pot-preopen"})

AGENT_SKILLS = frozenset(
    {
        "session-debrief",
        "performance-evaluation",
        "execution-analysis",
        "portfolio-analysis",
        "quantitative-research",
        "strategy-optimization",
        "regime-review",
        "catalyst-review",
        "pipeline-audit",
        "strategy-copilot",
        "operator-copilot",
        "alert-investigation",
        "premarket-check",
        "weekly-review",
        "chat-action",
        "product-discovery",  # @product (spec 0007): weekly proposals from the discovery signals
        "chief-brief",  # @chief's office skills (spec 0007), begun only by a chief principal
        "staff-review",
        # Strategy Lab (spec 0017): @quant's chat intake / spec runs and report, @analyst's research
        "strategy-intake",
        "strategy-spec",
        "strategy-research",
        "strategy-report",
        *PROFILE_SKILLS,
    }
)

# The copilot skill names and the active-run state live in services/agent_runs.py so
# services can read them without importing the agent tier; re-exported here.
COPILOT_SKILL = _agent_runs.COPILOT_SKILL
OPERATOR_COPILOT_SKILL = _agent_runs.OPERATOR_COPILOT_SKILL
PROFILE_COPILOT_SKILL = _agent_runs.PROFILE_COPILOT_SKILL


# The office role whose skills run in the office slot (spec 0009): begun only by a CHIEF_PRINCIPALS
# principal through begin_run, never by alt-agi (start_run, POST /v1/agent/runs, AGENT_SCHEDULE).
OFFICE_ROLE = "chief"


@functools.cache
def office_registry() -> tuple[dict[str, Any], dict[str, Any]]:
    """(roles.yaml roles, cron-jobs.yaml jobs by name) of this release — the office schedule
    (``api.briefing`` builds its deliverables from it) and the office skills / subjects."""
    from alt_agi.agent_tier import roles as office  # noqa: PLC0415
    from alt_agi.ops import hermes_cron  # noqa: PLC0415 — imports agent_tier.roles

    jobs = hermes_cron.load_jobs()
    roles = office.load_roles(jobs=[j.name for j in jobs])
    return roles, {j.name: j for j in jobs}


def office_skills() -> frozenset[str]:
    """The office skills: the chief role's ``skills`` in roles.yaml."""
    roles, _jobs = office_registry()
    role = roles.get(OFFICE_ROLE)
    return frozenset(role.skills) if role is not None else frozenset()


def office_subjects(skill: str) -> frozenset[str]:
    """The subjects ``begin_run`` accepts for office skill ``skill``: those of the chief role's
    schedule entries whose cron job runs ``skill``."""
    roles, jobs = office_registry()
    role = roles.get(OFFICE_ROLE)
    if role is None:
        return frozenset()
    return frozenset(
        slot.subject
        for slot in role.schedule
        if slot.subject and (job := jobs.get(slot.job)) is not None and skill in job.skills
    )


def office_first_session_only(skill: str) -> bool:
    """True when every chief schedule entry whose cron job runs ``skill`` carries ``first_session``
    (staff-review): ``begin_run`` refuses it ``not due`` except on the month's first trading day."""
    roles, jobs = office_registry()
    role = roles.get(OFFICE_ROLE)
    if role is None:
        return False
    slots = [s for s in role.schedule if (job := jobs.get(s.job)) is not None and skill in job.skills]
    return bool(slots) and all(s.first_session for s in slots)


def office_environment(principal: str) -> str | None:
    """The account environment an office run of ``principal`` takes: its token's one account
    environment (None when the token has none, two or another name); auth off: the schedule
    environment."""
    from alt_agi.config.roles import chief_account_environment  # noqa: PLC0415
    from alt_agi.services.principals import configured_tokens  # noqa: PLC0415

    if not settings.require_auth:
        return settings.AGENT_SCHEDULE_ENVIRONMENT or "paper"
    entry = next((e for e in configured_tokens() if e.name == principal), None)
    return chief_account_environment(entry.environments if entry is not None else None)


def office_job_subjects() -> dict[str, str]:
    """job name → declared subject of the chief role's schedule entries (the office jobs)."""
    roles, _jobs = office_registry()
    role = roles.get(OFFICE_ROLE)
    return {slot.job: slot.subject for slot in role.schedule if slot.subject} if role is not None else {}


class AgentTierDisabled(RuntimeError):
    pass


class AgentBusy(RuntimeError):
    pass


class UnknownSkill(ValueError):
    pass


class AgentGatewayBusy(RuntimeError):
    """The gateway still runs a harness run alt-agi considers finished (stop failed,
    crash) — starting another would interleave two agents on one hermes token."""


class InvalidRunArgs(ValueError):
    pass


class NoOpRefused(ValueError):
    pass


_SKILLS_ROOT = Path(__file__).resolve().parent.parent.parent / "skills"
# The shared rules every skill run gets (a Hermes skill too: harness jobs load it by name).
SHARED_CONTEXT_SKILL = "altagi-context"


def load_skill_text(skill: str) -> str | None:
    """Reviewed skill procedure delivered inline to the agent: the skill's SKILL.md plus
    the shared context, read from alt-agi's own repository (never from the agent).
    Returns None if the skill file is missing (the run is then refused: no skill text, no run)."""
    if not skill or "/" in skill or skill.startswith(("_", ".")):
        return None
    path = _SKILLS_ROOT / skill / "SKILL.md"
    if not path.is_file():
        return None
    parts = [path.read_text()]
    shared = _SKILLS_ROOT / SHARED_CONTEXT_SKILL / "SKILL.md"
    if shared.is_file():
        parts.append(f"\n\n<!-- shared context: skills/{SHARED_CONTEXT_SKILL}/SKILL.md -->\n" + shared.read_text())
    return "".join(parts)


class SkillTextMissing(RuntimeError):
    def __init__(self, skill: str) -> None:
        super().__init__(f"reviewed skill text for {skill!r} not found (skills/{skill}/SKILL.md)")


def require_skill_text(skill: str) -> str:
    """:func:`load_skill_text` or :class:`SkillTextMissing` — a run is never started without it."""
    text = load_skill_text(skill)
    if text is None:
        raise SkillTextMissing(skill)
    return text


def normalize_args(skill: str, args: dict[str, Any], session_date: str | None) -> dict[str, Any]:
    """Run args with the scope made explicit: strategy_id, environment (paper|live) and
    session_date. These are the values every record of the run is stamped with."""
    out = dict(args)
    out.setdefault("strategy_id", settings.AGENT_SCHEDULE_STRATEGY_ID or "ALT-ORB-01")
    out.setdefault("environment", settings.AGENT_SCHEDULE_ENVIRONMENT or "paper")
    if session_date:
        out.setdefault("session_date", session_date)
    if out["environment"] not in ("paper", "live"):
        raise InvalidRunArgs(f"environment must be paper or live, got {out['environment']!r}")
    allowed = agent_principal_environments()
    if allowed is not None and out["environment"] not in allowed:
        raise InvalidRunArgs(
            f"environment {out['environment']!r} is outside the agent principal's "
            f"environments {sorted(allowed)} — its reads and writes would be refused"
        )
    if out.get("session_date") and session_date and out["session_date"] != session_date:
        raise InvalidRunArgs("args.session_date and session_date differ")
    return out


def agent_principal_environments() -> frozenset[str] | None:
    """Union of the environments lists of the agent principals' tokens (None = unrestricted)."""
    from alt_agi.services.principals import configured_tokens  # noqa: PLC0415
    from alt_agi.services.provenance import agent_principals  # noqa: PLC0415

    try:
        entries = [e for e in configured_tokens() if e.name in agent_principals()]
    except Exception:
        return None
    if not entries or any(e.environments is None for e in entries):
        return None
    out: set[str] = set()
    for e in entries:
        out |= set(e.environments or ())
    return frozenset(out)
