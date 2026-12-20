"""Build an event exposure from a profile rule and facts already fetched.

No network call and no model call. Past moves are stored as given.
"""

from __future__ import annotations

from typing import Any

from alt_agi.contracts.event_exposure import EventCard, EventExposure


def build_event_exposure(*, card: EventCard, flat_required: bool, position_open: bool) -> dict[str, Any]:
    """Return the stored typed output. Clean means the rule requires flat and the book is flat."""
    exposure = EventExposure(
        symbol=card.symbol,
        event_class=card.event_class,
        event_date=card.event_date,
        flat_required=flat_required,
        position_open=position_open,
        past_moves=list(card.past_moves),
        clean=flat_required and not position_open,
    )
    return exposure.model_dump(mode="json")
