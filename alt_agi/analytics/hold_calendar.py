"""Build a hold calendar from a swing idea and facts already fetched.

Events outside the intended hold are dropped. No network call and no model call.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any, Literal

from alt_agi.contracts.swing import HoldCalendar, HoldEvent, SwingIdea


def build_hold_calendar(
    *,
    idea: SwingIdea,
    events: list[dict[str, Any]],
    sector_overlap: bool,
    trend: Literal["up", "down", "flat"],
    relative_strength: bool,
    position_open: bool,
    prior_close: Decimal | None = None,
    session_open: Decimal | None = None,
) -> dict[str, Any]:
    """Return the stored typed output. ``overnight_gap`` is session open minus prior close."""
    inside = [
        HoldEvent(label=str(event["label"]), event_date=_day(event["date"]))
        for event in events
        if idea.hold_start <= _day(event["date"]) <= idea.hold_end
    ]
    gap = _gap(prior_close, session_open)
    calendar = HoldCalendar(
        symbol=idea.symbol,
        hold_start=idea.hold_start,
        hold_end=idea.hold_end,
        events_inside_hold=inside,
        sector_overlap=sector_overlap,
        trend=trend,
        relative_strength=relative_strength,
        position_open=position_open,
        overnight_gap=gap,
        clean=not position_open and not inside,
    )
    return calendar.model_dump(mode="json")


def _day(value: date | str) -> date:
    return value if isinstance(value, date) else date.fromisoformat(value)


def _gap(prior_close: Decimal | None, session_open: Decimal | None) -> str | None:
    if prior_close is None or session_open is None or prior_close <= 0:
        return None
    return format(session_open - prior_close, "f")
