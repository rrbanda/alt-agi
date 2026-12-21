"""Which pots need a review and what the last days looked like — the data gate for the quiet daily
review and the weekly heartbeat (Hermes cron jobs). Read-only; from stored ProfileCheck records and
the agent run ledger."""

from __future__ import annotations

from datetime import date
from typing import Any

from alt_agi.market_calendar import is_trading_day, next_trading_day, previous_trading_day
from alt_agi.services.profile_checks import latest_check
from alt_agi.services.profiles import advisory_profiles
from alt_agi.storage.agent_runs import AgentRunRepo
from alt_agi.storage.duckdb_database import get_duck

REVIEW_SKILL = "profile-review"
_REVIEW_TRIGGERS = ("harness", "schedule")


def _days(on: date, window_days: int) -> list[date]:
    day = on if is_trading_day(on) else previous_trading_day(on)
    out = [day]
    while len(out) < window_days:
        out.append(previous_trading_day(out[-1]))
    return sorted(out)


async def _reviewed(day: date) -> dict[str, str]:
    """strategy_id -> outcome of the verified review run of that session."""
    repo = AgentRunRepo(get_duck())
    out: dict[str, str] = {}
    for trigger in _REVIEW_TRIGGERS:
        for a in await repo.attempts_for(skill=REVIEW_SKILL, trigger=trigger, session_date=day.isoformat()):
            if a.get("verified"):
                out[str((a.get("args") or {}).get("strategy_id"))] = str(a.get("outcome") or "published")
    return out


def _day(day: date, row: dict[str, Any] | None, reviewed: str | None) -> dict[str, Any]:
    if row is None:
        return {"session_date": day.isoformat(), "check_id": None, "clean": None, "reviewed": reviewed}
    typed = row.get("typed_output") or {}
    counts = typed.get("counts") or {}
    return {
        "session_date": day.isoformat(),
        "check_id": row.get("intelligence_id"),
        "clean": typed.get("clean"),
        "breach": counts.get("breach", 0),
        "attention": counts.get("attention", 0),
        "unknown": counts.get("unknown", 0),
        "reviewed": reviewed,
    }


def _visible(principal: Any, environment: str) -> bool:
    allowed = getattr(principal, "can_access_record", None)
    source = "LIVE_ACTUAL" if environment == "live" else "PAPER_ACTUAL"
    return allowed is None or bool(allowed(source, environment))


RECONFIRM_DAYS = 91


def _reconfirm_due(profile: Any, session: date) -> bool:
    """Rules unconfirmed for a quarter (or never confirmed) — asked on the weekly heartbeat."""
    confirmed = profile.rules_confirmed_on
    return confirmed is None or (session - confirmed).days >= RECONFIRM_DAYS


async def _pot(profile: Any, days: list[date], reviewed: dict[date, dict[str, str]]) -> dict[str, Any]:
    rows = [
        _day(d, await latest_check(profile.strategy_id, profile.environment, d), reviewed[d].get(profile.strategy_id))
        for d in days
    ]
    latest = rows[-1]
    return {
        "strategy_id": profile.strategy_id,
        "label": profile.label or profile.persona,
        "owner": profile.owner,
        "environment": profile.environment,
        "days": rows,
        "due_review": latest["clean"] is False and latest["reviewed"] is None,
        "rules_confirmed_on": profile.rules_confirmed_on.isoformat() if profile.rules_confirmed_on else None,
        "reconfirm_due": _reconfirm_due(profile, days[-1]),
    }


def _totals(pots: list[dict[str, Any]]) -> dict[str, int]:
    rows = [d for p in pots for d in p["days"]]
    checked = [d for d in rows if d["check_id"]]
    return {
        "pots": len(pots),
        "checks": len(checked),
        "clean": sum(1 for d in checked if d["clean"]),
        "breach": sum(int(d["breach"]) for d in checked),
        "attention": sum(int(d["attention"]) for d in checked),
        "missing": len(rows) - len(checked),
        "reviews": sum(1 for d in rows if d["reviewed"]),
    }


async def pot_reviews(principal: Any, on: date, window_days: int) -> dict[str, Any]:
    days = _days(on, window_days)
    reviewed = {d: await _reviewed(d) for d in days}
    pots = [await _pot(p, days, reviewed) for p in await advisory_profiles() if _visible(principal, p.environment)]
    session = days[-1]
    return {
        "session_date": session.isoformat(),
        "window": [days[0].isoformat(), session.isoformat()],
        # the week's last trading day: the daily job adds a one-line weekly heartbeat (window_days=5)
        "heartbeat_due": next_trading_day(session).isocalendar()[1] != session.isocalendar()[1],
        # the month's first trading day: the daily job also runs profile-feedback for every pot
        "feedback_due": previous_trading_day(session).month != session.month,
        "pots": pots,
        "due": [p["strategy_id"] for p in pots if p["due_review"]],
        "reconfirm": [p["strategy_id"] for p in pots if p["reconfirm_due"]],
        "totals": _totals(pots),
    }
