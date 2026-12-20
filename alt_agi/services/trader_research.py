"""Validate the research a trader profile stores: session sheet, event card, futures plan, option calendar."""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from alt_agi.contracts.core import SourceType
from alt_agi.contracts.event_exposure import EventCard
from alt_agi.contracts.futures_session import FuturesPlan
from alt_agi.contracts.hazard import SessionSheet
from alt_agi.contracts.option_book import OptionCalendar
from alt_agi.contracts.profile import (
    DISC_STRATEGY_ID,
    EVENT_STRATEGY_ID,
    FUT_STRATEGY_ID,
    OPT_STRATEGY_ID,
    PREM_STRATEGY_ID,
)

_ACCOUNT = {SourceType.PAPER_ACTUAL.value, SourceType.LIVE_ACTUAL.value}


def session_sheet_errors(body: dict[str, Any]) -> list[str]:
    """Errors for the discretionary profile's research snapshot. Empty for every other snapshot."""
    return _errors(body, DISC_STRATEGY_ID, SessionSheet, "A session sheet", "session sheet")


def event_card_errors(body: dict[str, Any]) -> list[str]:
    """Errors for the event-driven profile's research snapshot. Empty for every other snapshot."""
    return _errors(body, EVENT_STRATEGY_ID, EventCard, "An event card", "event card")


def futures_plan_errors(body: dict[str, Any]) -> list[str]:
    """Errors for the index-futures profile's research snapshot. Empty for every other snapshot."""
    return _errors(body, FUT_STRATEGY_ID, FuturesPlan, "A futures plan", "futures plan")


def option_calendar_errors(body: dict[str, Any]) -> list[str]:
    """Errors for either options profile's research snapshot. Empty for every other snapshot."""
    return _errors(
        body,
        frozenset({OPT_STRATEGY_ID, PREM_STRATEGY_ID}),
        OptionCalendar,
        "An option calendar",
        "option calendar",
    )


def _errors(
    body: dict[str, Any],
    strategy_id: str | frozenset[str],
    model: type[Any],
    noun: str,
    label: str,
) -> list[str]:
    if body.get("snapshot_type") != "RESEARCH":
        return []
    raw_context = body.get("context")
    context = raw_context if isinstance(raw_context, dict) else {}
    allowed = {strategy_id} if isinstance(strategy_id, str) else set(strategy_id)
    if context.get("strategy_id") not in allowed:
        return []
    if context.get("source_type") not in _ACCOUNT:
        return [f"{noun} is paper or live account research."]
    payload = body.get("payload")
    if not isinstance(payload, dict):
        return [f"{noun} needs a payload."]
    try:
        model.model_validate(payload)
    except ValidationError as exc:
        return [_item(label, item) for item in exc.errors()]
    return []


def _item(label: str, item: Any) -> str:
    loc = item["loc"]
    field = loc[0] if loc else "payload"
    return f"{label}: {field}: {item['msg']}"
