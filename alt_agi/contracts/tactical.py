"""A stay-or-rotate signal from a rule the person already wrote.

The decision is stay or rotate only when the lookback has enough daily closes.
Otherwise it is unspecified. This record is not a market-regime assessment.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_SYMBOL = r"^[A-Z][A-Z0-9.-]{0,9}$"


class TacticalRule(BaseModel):
    """Absolute momentum on one named risk ETF, with the defensive ETF already named."""

    model_config = ConfigDict(extra="forbid")

    risk_symbol: str = Field(pattern=_SYMBOL)
    defensive_symbol: str = Field(pattern=_SYMBOL)
    lookback_sessions: int = Field(ge=1, le=252)
    threshold: Decimal

    @field_validator("lookback_sessions")
    @classmethod
    def sessions_are_a_count(cls, value: int) -> int:
        if isinstance(value, bool):
            raise ValueError("lookback_sessions must be a count of sessions")
        return value

    @field_validator("threshold")
    @classmethod
    def finite_threshold(cls, value: Decimal) -> Decimal:
        if not value.is_finite():
            raise ValueError("must be a finite number")
        return value

    @model_validator(mode="after")
    def two_sleeves(self) -> TacticalRule:
        if self.risk_symbol == self.defensive_symbol:
            raise ValueError("defensive_symbol is a different sleeve from risk_symbol")
        return self


class TacticalSignal(BaseModel):
    """``clean`` is true only when the completed rule says stay."""

    model_config = ConfigDict(extra="forbid")

    risk_symbol: str
    defensive_symbol: str
    lookback_sessions: int
    trailing_return: str | None = None
    threshold: str
    decision: Literal["stay", "rotate", "unspecified"]
    clean: bool
