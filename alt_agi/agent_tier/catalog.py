"""Agent-tier catalogue: the skills the agent tier may run, their reviewed SKILL.md text
(delivered inline to the agent), the scope a run is stamped with and the errors raised
when a run cannot start."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from alt_agi.config import settings

from alt_agi.services import agent_runs as _agent_runs

# Skills the agent tier may run (directories under skills/). The former ORB hot-path
# skills (market-regime, catalyst-research, opportunity-ranking) are retired.
# The host skills. They are not on the ALT-ORB-01 profile. A run starts only when the
# stored profile lists the skill.
PROFILE_HOST_SKILLS = frozenset({"profile-note", "profile-copilot"})
PERSONA_SKILLS = frozenset(
    {
        "session-plan",
        "session-review",
        "idea-review",
        "book-review",
        "exit-review",
        "event-brief",
        "short-thesis",
        "cover-review",
        "futures-session-brief",
        "futures-session-review",
        "structure-review",
        "cycle-review",
        "thesis-review",
        "holdings-review",
        "income-review",
        "rebalance-note",
        "allocation-review",
        "plan-check",
        "household-review",
    }
)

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
        *PROFILE_HOST_SKILLS,
        *PERSONA_SKILLS,
    }
)

# The copilot skill names and the active-run state live in services/agent_runs.py so
# services can read them without importing the agent tier; re-exported here.
COPILOT_SKILL = _agent_runs.COPILOT_SKILL
OPERATOR_COPILOT_SKILL = _agent_runs.OPERATOR_COPILOT_SKILL
PROFILE_COPILOT_SKILL = _agent_runs.PROFILE_COPILOT_SKILL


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
