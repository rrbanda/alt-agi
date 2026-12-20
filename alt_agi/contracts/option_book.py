"""Exposure for long options, and the cycle check for short premium.

Both records are computed from contracts already on the book. Neither chooses a
strike, neither reads an option chain, and neither carries greeks or IV.
"""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class DatedEvent(BaseModel):
    """One event date supplied to the builder."""

    model_config = ConfigDict(extra="forbid")

    label: str = Field(min_length=1, max_length=80)
    event_date: date


class OptionCalendar(BaseModel):
    """Events recorded through expiration. An empty list means none were recorded."""

    model_config = ConfigDict(extra="forbid")

    events: list[DatedEvent] = Field(max_length=12)


class OptionLine(BaseModel):
    """One long option already on the book."""

    model_config = ConfigDict(extra="forbid")

    occ_symbol: str
    underlying: str
    expiry: date
    right: Literal["call", "put"]
    strike: str
    quantity: str
    premium: str | None = None


class OptionExposure(BaseModel):
    """Long options, events through expiry, and premium against the profile limit."""

    model_config = ConfigDict(extra="forbid")

    lines: list[OptionLine]
    events_inside_expiration: list[DatedEvent]
    premium_at_risk: str | None = None
    premium_limit: str | None = None
    breached: bool
    clean: bool


class ShortOptionLine(BaseModel):
    """One short option. ``uncovered_call`` is a short call larger than the shares held."""

    model_config = ConfigDict(extra="forbid")

    occ_symbol: str
    underlying: str
    expiry: date
    right: Literal["call", "put"]
    assignment_shares: str
    shares_held: str
    uncovered_call: bool
    events_inside_cycle: list[DatedEvent]


class PremiumCycle(BaseModel):
    """Short premium already on the book. ``clean`` means no event inside a cycle and no uncovered call."""

    model_config = ConfigDict(extra="forbid")

    lines: list[ShortOptionLine]
    blocked: bool
    clean: bool
