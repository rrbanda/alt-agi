"""Session hazard for a discretionary day trader.

The record states facts already known for the session: a halt, earnings that day,
a filing since the prior close, and the day's realized P&L against the profile's
loss limit. It does not rank a candidate and it does not name an order.
"""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel, ConfigDict, Field


class SessionFact(BaseModel):
    """One halt, earnings, or filing fact recorded for the session."""

    model_config = ConfigDict(extra="forbid")

    symbol: str = Field(pattern=r"^[A-Z][A-Z0-9.-]{0,9}$")
    halt: bool = False
    earnings_today: bool = False
    filing_since_prior_close: bool = False


class SessionSheet(BaseModel):
    """The facts recorded for one discretionary session. An empty list means none were recorded."""

    model_config = ConfigDict(extra="forbid")

    facts: list[SessionFact] = Field(max_length=50)


class SymbolHazard(BaseModel):
    """One name on the session sheet."""

    model_config = ConfigDict(extra="forbid")

    symbol: str = Field(min_length=1, max_length=10)
    halt: bool
    earnings_today: bool
    filing_since_prior_close: bool
    hard_stop: bool


class SessionHazard(BaseModel):
    """The session's hazard sheet. ``clean`` is true when the session stands down and the book has no fill."""

    model_config = ConfigDict(extra="forbid")

    session_date: date
    stand_down: bool
    day_pnl: str = Field(min_length=1, max_length=40)
    loss_limit: str | None = None
    loss_limit_breached: bool
    symbols: list[SymbolHazard]
    clean: bool
