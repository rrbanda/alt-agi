"""Build an event exposure from a profile rule and facts already fetched.

No network call and no model call. Past moves are stored as given.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Literal

from alt_agi.contracts.event_exposure import EventExposure, PastMove


def build_event_exposure(
    *,
    symbol: str,
    event_class: Literal["earnings", "fda", "macro"],
    event_date: date,
    flat_required: bool,
    position_open: bool,
    past_moves: list[dict[str, Any]],
) -> dict[str, Any]:
    """Return the stored typed output. Clean means the rule requires flat and the book is flat."""
    moves = [
        PastMove(session_date=date.fromisoformat(str(item["session_date"])), move=str(item["move"]))
        for item in past_moves
    ]
    exposure = EventExposure(
        symbol=symbol,
        event_class=event_class,
        event_date=event_date,
        flat_required=flat_required,
        position_open=position_open,
        past_moves=moves,
        clean=flat_required and not position_open,
    )
    return exposure.model_dump(mode="json")
