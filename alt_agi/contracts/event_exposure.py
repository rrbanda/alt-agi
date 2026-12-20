"""Exposure into one scheduled event.

``flat_required`` is copied from the profile rule. Past moves are the facts
supplied to the builder. Take or fade is not decided here.
"""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class EventCard(BaseModel):
    """One event the person already scheduled, with the past moves they recorded."""

    model_config = ConfigDict(extra="forbid")

    symbol: str = Field(pattern=r"^[A-Z][A-Z0-9.-]{0,9}$")
    event_class: Literal["earnings", "fda", "macro"]
    event_date: date
    past_moves: list[PastMove] = Field(max_length=12)


class PastMove(BaseModel):
    """One earlier session's move on this event class. The caller supplies the number."""

    model_config = ConfigDict(extra="forbid")

    session_date: date
    move: str = Field(min_length=1, max_length=40)


class EventExposure(BaseModel):
    """Whether the book is flat into the event, and the past moves already measured."""

    model_config = ConfigDict(extra="forbid")

    symbol: str = Field(pattern=r"^[A-Z][A-Z0-9.-]{0,9}$")
    event_class: Literal["earnings", "fda", "macro"]
    event_date: date
    flat_required: bool
    position_open: bool
    past_moves: list[PastMove]
    clean: bool
