"""Session template for an index-futures day trader.

The overnight and the cash window are the CME equity-index session in US/Eastern.
Closed windows are the profile's blackout around macro prints supplied to the
builder. This is not a market-regime record and it does not name an order.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class MacroPrint(BaseModel):
    """One macro print the person already recorded. The time is timezone-aware."""

    model_config = ConfigDict(extra="forbid")

    label: str = Field(min_length=1, max_length=40)
    at: datetime

    @field_validator("at")
    @classmethod
    def aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            msg = "a macro print time must be timezone-aware"
            raise ValueError(msg)
        return value


class FuturesPlan(BaseModel):
    """The root and the prints recorded for one futures session. An empty list means none were recorded."""

    model_config = ConfigDict(extra="forbid")

    root: str = Field(pattern=r"^[A-Z]{1,5}$")
    prints: list[MacroPrint] = Field(max_length=8)


class SessionWindow(BaseModel):
    """One part of the futures session."""

    model_config = ConfigDict(extra="forbid")

    label: Literal["overnight", "cash"]
    start: datetime
    end: datetime


class ClosedWindow(BaseModel):
    """Minutes the profile treats as closed around one macro print."""

    model_config = ConfigDict(extra="forbid")

    label: str = Field(min_length=1, max_length=40)
    start: datetime
    end: datetime


class FuturesSession(BaseModel):
    """The session template. ``clean`` means the book shows no position and no fill in the session."""

    model_config = ConfigDict(extra="forbid")

    root: str = Field(pattern=r"^[A-Z]{1,5}$")
    session_date: date
    windows: list[SessionWindow]
    closed_windows: list[ClosedWindow]
    cash_open_closed: bool
    position_open: bool
    traded: bool
    clean: bool
