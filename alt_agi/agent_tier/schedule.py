"""Post-close agent schedule (``ALT_AGI_AGENT_SCHEDULE``): parsing, slot retry policy
constants and the args each scheduled run gets.

The runtime side — which slot starts when — is ``service.maybe_start_scheduled``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import time as dtime
from typing import Any

from alt_agi.agent_tier import catalog
from alt_agi.agent_tier.catalog import AGENT_SKILLS, load_skill_text
from alt_agi.config import settings
from alt_agi.services.agent_runs import COPILOT_SKILLS

_CLOSE = dtime(16, 0)

# Retry policy for scheduled slots (M1): an attempt that never reached the agent (submit
# connect error / HTTP error) or was orphaned by a restart is retried with backoff, at
# most SCHEDULE_MAX_ATTEMPTS attempts per slot, never after SCHEDULE_RETRY_CUTOFF ET.
# The same cutoff bounds FIRST attempts: a slot never attempted by then (e.g. alt-agi was
# down or redeployed in the evening) is recorded skipped("missed: after cutoff"), not run.
SCHEDULE_MAX_ATTEMPTS = 3
SCHEDULE_RETRY_BACKOFF_SECONDS = (120, 300)
SCHEDULE_RETRY_CUTOFF = dtime(20, 0)
MISSED_REASON = f"missed: after cutoff {SCHEDULE_RETRY_CUTOFF.strftime('%H:%M')} ET"
# The debrief waits for the post-close import (H1b) until the import's own wall-clock
# cutoff (post_close_import.give_up_at: close + GIVE_UP_AFTER, early-close aware) — at
# that instant the import reports ``incomplete``, so the debrief never starts while the
# import could still deliver, and never waits longer than the import tries.


@dataclass(frozen=True)
class ScheduleEntry:
    skill: str
    at: dtime

    @property
    def at_et(self) -> str:
        return self.at.strftime("%H:%M")


_CHAT_NOT_SCHEDULABLE = "AGENT_SCHEDULE skill 'chat-action' is begun only from chat"


class OfficeSkillNotSchedulable(ValueError):
    def __init__(self, skill: str) -> None:
        super().__init__(f"AGENT_SCHEDULE skill {skill!r} is an office skill, begun only by @chief (begin_run)")


def _check_skill(skill: str) -> None:
    if skill in catalog.office_skills():
        raise OfficeSkillNotSchedulable(skill)
    if skill not in AGENT_SKILLS:
        raise ValueError(f"AGENT_SCHEDULE skill {skill!r} is not an agent skill {sorted(AGENT_SKILLS)}")
    if skill == "chat-action":
        raise ValueError(_CHAT_NOT_SCHEDULABLE)
    if skill in COPILOT_SKILLS:
        raise ValueError(f"AGENT_SCHEDULE skill {skill!r} is on-demand only (POST /v1/copilot/requests)")
    if load_skill_text(skill) is None:
        raise ValueError(f"AGENT_SCHEDULE skill {skill!r} has no skills/{skill}/SKILL.md")


def _parse_time(skill: str, at: str) -> dtime:
    try:
        hh, mm = (int(x) for x in at.split(":"))
        t = dtime(hh, mm)
    except ValueError:
        raise ValueError(f"AGENT_SCHEDULE time {at!r} for {skill} is not HH:MM") from None
    if t < _CLOSE:
        raise ValueError(
            f"AGENT_SCHEDULE time {at} for {skill} is before the 16:00 ET close "
            "— the agent tier stays off the order path"
        )
    if t >= SCHEDULE_RETRY_CUTOFF:
        raise ValueError(
            f"AGENT_SCHEDULE time {at} for {skill} is at/after the "
            f"{SCHEDULE_RETRY_CUTOFF.strftime('%H:%M')} ET schedule cutoff — it would never run"
        )
    return t


def _parse_entry(part: str) -> ScheduleEntry:
    skill, sep, at = part.partition("@")
    skill, at = skill.strip(), at.strip()
    if not sep or not skill or not at:
        raise ValueError(f"AGENT_SCHEDULE entry {part!r} is not skill@HH:MM")
    _check_skill(skill)
    return ScheduleEntry(skill, _parse_time(skill, at))


def parse_schedule(raw: str | None = None) -> list[ScheduleEntry]:
    """Parse ``skill@HH:MM[,skill@HH:MM...]`` (US/Eastern), sorted by time.

    Raises ValueError for unknown skills, skills without a reviewed SKILL.md, malformed
    or pre-close times (the agent never runs while the ORB strategy trades), times at or
    after SCHEDULE_RETRY_CUTOFF (they would always be missed) and duplicate skills.
    """
    raw = settings.AGENT_SCHEDULE if raw is None else raw
    entries: list[ScheduleEntry] = []
    for part in (p.strip() for p in raw.split(",")):
        if not part:
            continue
        entry = _parse_entry(part)
        if any(e.skill == entry.skill for e in entries):
            raise ValueError(f"AGENT_SCHEDULE lists {entry.skill!r} twice")
        entries.append(entry)
    return sorted(entries, key=lambda e: e.at)


def scheduled_args(skill: str, session_date: str) -> dict[str, Any]:
    args: dict[str, Any] = {
        "session_date": session_date,
        "strategy_id": settings.AGENT_SCHEDULE_STRATEGY_ID,
        "environment": settings.AGENT_SCHEDULE_ENVIRONMENT,
    }
    if skill == "session-debrief":
        # Whether the post-close import delivered EXECUTIONS / PERFORMANCE: lets the debrief
        # tell "no trades" (inputs complete, zero orders) from "inputs missing" (H1b).
        from alt_agi.services import post_close_import  # noqa: PLC0415

        args["inputs"] = post_close_import.inputs_status(session_date)
    return args
