"""Which pots need a review and what the last days looked like — the data gate for the quiet daily
review and the weekly heartbeat (Hermes cron jobs). Read-only; from stored ProfileCheck records and
the agent run ledger. Per pot: its template's cadence, what that cadence makes due on the session
(pre-open / daily / weekly / monthly / quarterly) and the pot's chat channel id, which the alt-infra
bridge records (``record_channel``; the only write here)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from alt_agi.config.roles import Role, role_registry
from alt_agi.contracts.errors import NotFound, ValidationFailed
from alt_agi.contracts.profile import Cadence, PersonaProfile, cadence_for
from alt_agi.market_calendar import is_trading_day, next_trading_day, previous_trading_day
from alt_agi.services.principals import enforce_record_access, require_named_principal
from alt_agi.services.profile_checks import latest_check
from alt_agi.services.profiles import advisory_profiles, get_profile, save_profile
from alt_agi.storage.agent_runs import AgentRunRepo
from alt_agi.storage.duckdb_database import get_duck

REVIEW_SKILL = "profile-review"
_REVIEW_TRIGGERS = ("harness", "schedule")
_QUARTER_MONTHS = (1, 4, 7, 10)
_MOMENT_KEYS = ("pre_open", "daily", "weekly", "monthly", "quarterly")
_SOURCE = {"paper": "PAPER_ACTUAL", "live": "LIVE_ACTUAL"}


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


@dataclass(frozen=True)
class _Moments:
    """What the calendar makes due on this session, before each pot's cadence filters it."""

    pre_open: bool  # the asked-for date is a trading day (the 08:45 ET pre-open check runs on it)
    weekly: bool  # the week's last trading day
    monthly: bool  # the month's first trading day
    quarterly: bool  # the quarter's first trading day


def _moments(on: date, session: date) -> _Moments:
    first_of_month = previous_trading_day(session).month != session.month
    return _Moments(
        pre_open=is_trading_day(on),
        weekly=next_trading_day(session).isocalendar()[1] != session.isocalendar()[1],
        monthly=first_of_month,
        quarterly=first_of_month and session.month in _QUARTER_MONTHS,
    )


def _due_by_cadence(cadence: Cadence, moments: _Moments, due_review: bool) -> dict[str, bool]:
    return {
        "pre_open": cadence.pre_open and moments.pre_open,
        "daily": cadence.post_close == "review_if_not_clean" and due_review,
        "weekly": "weekly" in cadence.periodic and moments.weekly,
        "monthly": "monthly" in cadence.periodic and moments.monthly,
        "quarterly": "quarterly" in cadence.periodic and moments.quarterly,
    }


async def _pot(
    profile: Any, days: list[date], reviewed: dict[date, dict[str, str]], moments: _Moments
) -> dict[str, Any]:
    rows = [
        _day(d, await latest_check(profile.strategy_id, profile.environment, d), reviewed[d].get(profile.strategy_id))
        for d in days
    ]
    latest = rows[-1]
    due_review = latest["clean"] is False and latest["reviewed"] is None
    cadence = cadence_for(profile)
    return {
        "strategy_id": profile.strategy_id,
        "label": profile.label or profile.persona,
        "owner": profile.owner,
        "environment": profile.environment,
        "template": profile.template,
        "channel_id": profile.channel_id,
        "days": rows,
        "due_review": due_review,
        "rules_confirmed_on": profile.rules_confirmed_on.isoformat() if profile.rules_confirmed_on else None,
        "reconfirm_due": _reconfirm_due(profile, days[-1]),
        "cadence": cadence.model_dump(mode="json"),
        "due_by_cadence": _due_by_cadence(cadence, moments, due_review),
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
    session = days[-1]
    moments = _moments(on, session)
    visible = [p for p in await advisory_profiles() if _visible(principal, p.environment)]
    pots = [await _pot(p, days, reviewed, moments) for p in visible]
    return {
        "session_date": session.isoformat(),
        "window": [days[0].isoformat(), session.isoformat()],
        # the week's last trading day: the daily job adds a one-line weekly heartbeat (window_days=5)
        "heartbeat_due": moments.weekly,
        # the month's first trading day: the daily job also runs profile-feedback for every pot
        "feedback_due": moments.monthly,
        "pots": pots,
        "due": [p["strategy_id"] for p in pots if p["due_review"]],
        "reconfirm": [p["strategy_id"] for p in pots if p["reconfirm_due"]],
        # per moment, the pots whose template cadence makes it due on this session
        "due_by_cadence": {m: [p["strategy_id"] for p in pots if p["due_by_cadence"][m]] for m in _MOMENT_KEYS},
        "totals": _totals(pots),
    }


async def record_channel(principal: Any, strategy_id: str, channel_id: str | None) -> dict[str, Any]:
    """The alt-infra bridge records the chat channel it created for an advisory pot (``None`` clears
    it). Only RUN_READER_PRINCIPALS (the bridge identity) — anyone else, admins included, 403."""
    require_named_principal(principal, role_registry().names(Role.RUN_READER), "RUN_READER_PRINCIPALS")
    profile = await get_profile(strategy_id)
    if profile is None:
        raise NotFound(detail=f"No persona profile for strategy_id {strategy_id!r}")
    if profile.builtin or profile.decision_right != "advise":
        raise ValidationFailed(detail=f"{strategy_id!r} is not an advisory pot")
    enforce_record_access(principal, _SOURCE[profile.environment], profile.environment)
    previous = profile.channel_id
    if previous != channel_id:
        await save_profile(PersonaProfile.model_validate({**profile.model_dump(), "channel_id": channel_id}))
    return {"strategy_id": strategy_id, "channel_id": channel_id, "previous": previous,
            "changed": previous != channel_id}  # fmt: skip
