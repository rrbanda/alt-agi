"""A swing idea and the hold calendar computed for it.

The idea is research the person already wrote. The calendar lists events that fall
inside the intended hold, plus trend and relative-strength facts supplied to the
builder. Neither record is an order and neither uses opening-range fields.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class RecordedHoldEvent(BaseModel):
    """One event the person already wrote onto the idea."""

    model_config = ConfigDict(extra="forbid")

    label: str = Field(min_length=1, max_length=80)
    event_date: date


class SwingIdea(BaseModel):
    """One research idea. The thesis is stored as written."""

    model_config = ConfigDict(extra="forbid")

    symbol: str = Field(pattern=r"^[A-Z][A-Z0-9.-]{0,9}$")
    thesis: str = Field(min_length=1, max_length=400)
    hold_start: date
    hold_end: date
    invalidation: str = Field(min_length=1, max_length=200)
    events: list[RecordedHoldEvent] | None = Field(default=None, max_length=12)
    sector_overlap: bool | None = None
    trend: Literal["up", "down", "flat"] | None = None
    relative_strength: bool | None = None
    prior_close: Decimal | None = None
    session_open: Decimal | None = None

    @field_validator("prior_close", "session_open")
    @classmethod
    def finite_price(cls, value: Decimal | None) -> Decimal | None:
        if value is not None and (not value.is_finite() or value <= 0):
            raise ValueError("must be a positive finite price")
        return value

    @model_validator(mode="after")
    def hold_is_ordered(self) -> SwingIdea:
        if self.hold_end < self.hold_start:
            raise ValueError("hold_end is before hold_start")
        if (self.hold_end - self.hold_start).days > 366:
            raise ValueError("a swing hold is at most 366 days")
        return self


class HoldEvent(BaseModel):
    """One event whose date falls inside the intended hold."""

    model_config = ConfigDict(extra="forbid")

    label: str = Field(min_length=1, max_length=80)
    event_date: date


class HoldCalendar(BaseModel):
    """Facts for the intended hold. ``clean`` means no open position and no event inside the hold."""

    model_config = ConfigDict(extra="forbid")

    symbol: str
    hold_start: date
    hold_end: date
    events_inside_hold: list[HoldEvent]
    sector_overlap: bool
    trend: Literal["up", "down", "flat"]
    relative_strength: bool
    position_open: bool
    overnight_gap: str | None = None
    clean: bool
