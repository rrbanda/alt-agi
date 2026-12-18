"""Agent-tier token usage today (ET) — reported, never used to refuse a run.

There is no token budget (owner decision: cost is not a concern). ``usage_state`` keeps
the shape of the former budget payload in ``GET /v1/agent/status`` (``budget``) so
existing consumers keep working: the limit fields are constant (``unlimited: true``,
``can_start_run: true``, no budget / cap / remaining); ``used_tokens`` and
``runs_today`` are the real usage Hermes reported for runs started today.
"""

from __future__ import annotations

from datetime import datetime, time as dtime
from typing import Any
from zoneinfo import ZoneInfo

from alt_agi.storage.agent_runs import AgentRunRepo, run_tokens
from alt_agi.storage.duckdb_database import get_duck

_ET = ZoneInfo("America/New_York")


async def usage_state(now_et: datetime | None = None) -> dict[str, Any]:
    """Tokens used by agent runs started today (ET); the limits are constant (unlimited)."""
    now_et = (now_et or datetime.now(_ET)).astimezone(_ET)
    since = datetime.combine(now_et.date(), dtime(0, 0), tzinfo=_ET)
    rows = await AgentRunRepo(get_duck()).usage_since(since)
    return {
        "date": now_et.date().isoformat(),
        "daily_budget_tokens": None,
        "max_tokens_per_run": None,
        "used_tokens": sum(run_tokens(r["usage"]) for r in rows),
        "remaining_tokens": None,
        "runs_today": len(rows),
        "can_start_run": True,
        "unlimited": True,
    }
