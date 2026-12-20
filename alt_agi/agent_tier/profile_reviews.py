"""Start one advise-profile review after its 16:05 check is stored.

This is not a Hermes cron job. An empty profile does not start a run and does not
post a message. At most one review starts per scheduler poll, after 18:05 ET.
"""

from __future__ import annotations

from datetime import datetime, time
from zoneinfo import ZoneInfo

from alt_agi.agent_tier.catalog import AgentBusy, AgentGatewayBusy, AgentTierDisabled, InvalidRunArgs
from alt_agi.agent_tier.profile_schedule import PROFILE_REVIEWS
from alt_agi.config import settings
from alt_agi.market_calendar import is_trading_day, session_date_et
from alt_agi.storage.agent_runs import AgentRunRepo
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.repos.intelligence import IntelligenceRepo

_ET = ZoneInfo("America/New_York")
_AFTER = time(18, 5)


async def maybe_start_profile_review() -> str | None:
    """The next profile whose check is stored and which has not already run today."""
    if not settings.AGENT_URL:
        return None
    now = datetime.now(_ET)
    if now.time() < _AFTER or not is_trading_day(now):
        return None
    from alt_agi.agent_tier.service import start_run, state  # noqa: PLC0415

    if state().active is not None:
        return None
    day = session_date_et(now)
    repo = AgentRunRepo(get_duck())
    for skill, strategy_id, _schedule in PROFILE_REVIEWS:
        if await _taken(repo, skill, day):
            continue
        row = await IntelligenceRepo(get_duck()).get_by_id(f"profile-check-{strategy_id}-{day}")
        if row is None:
            continue
        return await _start(start_run, skill, strategy_id, day)
    return None


async def _taken(repo: AgentRunRepo, skill: str, day: str) -> bool:
    for trigger in ("schedule", "harness"):
        if await repo.exists_for(skill=skill, trigger=trigger, session_date=day):
            return True
    return False


async def _start(start_run, skill: str, strategy_id: str, day: str) -> str | None:
    try:
        return await start_run(
            skill,
            {
                "strategy_id": strategy_id,
                "environment": settings.AGENT_SCHEDULE_ENVIRONMENT,
                "session_date": day,
            },
            trigger="schedule",
            requested_by="scheduler",
            session_date=day,
        )
    except (AgentBusy, AgentGatewayBusy, AgentTierDisabled, InvalidRunArgs):
        return None
