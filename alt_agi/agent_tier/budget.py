"""Agent-tier cost controls: today's (ET) token budget and why a run does not fit it."""

from __future__ import annotations

from datetime import datetime, time as dtime
from typing import Any
from zoneinfo import ZoneInfo

from alt_agi.config import settings
from alt_agi.storage.agent_runs import AgentRunRepo, run_tokens
from alt_agi.storage.duckdb_database import get_duck

_ET = ZoneInfo("America/New_York")


def _et_midnight(now_et: datetime) -> datetime:
    return datetime.combine(now_et.date(), dtime(0, 0), tzinfo=_ET)


def _set_remaining_gauge(value: int) -> None:
    """altagi_agent_budget_remaining_tokens (-1 = unlimited); never raises."""
    try:
        from alt_agi.observability import AGENT_BUDGET_REMAINING  # noqa: PLC0415

        AGENT_BUDGET_REMAINING.set(value)
    except Exception:
        pass


async def budget_state(now_et: datetime | None = None) -> dict[str, Any]:
    """Today's (ET) token budget: used by runs started today, remaining, and whether one
    more run fits (a full AGENT_MAX_TOKENS_PER_RUN must fit in the remainder)."""
    now_et = (now_et or datetime.now(_ET)).astimezone(_ET)
    rows = await AgentRunRepo(get_duck()).usage_since(_et_midnight(now_et))
    used = sum(run_tokens(r["usage"]) for r in rows)
    budget = max(0, settings.AGENT_DAILY_TOKEN_BUDGET)
    per_run = max(0, settings.AGENT_MAX_TOKENS_PER_RUN)
    if budget == 0:
        # Unlimited (default): usage is reported, never used to refuse a run.
        _set_remaining_gauge(-1)
        return {
            "date": now_et.date().isoformat(),
            "daily_budget_tokens": None,
            "max_tokens_per_run": per_run or None,
            "used_tokens": used,
            "remaining_tokens": None,
            "runs_today": len(rows),
            "can_start_run": True,
            "unlimited": True,
        }
    remaining = budget - used
    needed = min(per_run, budget) if per_run else 1
    _set_remaining_gauge(max(0, remaining))
    return {
        "date": now_et.date().isoformat(),
        "daily_budget_tokens": budget,
        "max_tokens_per_run": per_run,
        "used_tokens": used,
        "remaining_tokens": max(0, remaining),
        "runs_today": len(rows),
        "can_start_run": remaining >= needed,
        "unlimited": False,
    }


def budget_reason(state: dict[str, Any]) -> str:
    return (
        f"daily token budget exhausted: {state['used_tokens']} of {state['daily_budget_tokens']} "
        f"tokens used today ({state['date']} ET); {state['remaining_tokens']} left is less than one "
        f"run's cap of {state['max_tokens_per_run']}"
    )
