"""An equity-income policy and the payout check computed from it.

The minimum is dollars per share over the trailing year. The record does not
divide by a price, so it is not a quote-page yield.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class RecordedPayout(BaseModel):
    """One distribution already recorded, in dollars per share."""

    model_config = ConfigDict(extra="forbid")

    ex_date: date
    amount: Decimal = Field(gt=0)

    @field_validator("amount")
    @classmethod
    def finite_amount(cls, value: Decimal) -> Decimal:
        if not value.is_finite():
            msg = "must be a finite number"
            raise ValueError(msg)
        return value


class IncomePolicy(BaseModel):
    """The payout the person requires, in dollars per share. Not a yield."""

    model_config = ConfigDict(extra="forbid")

    symbol: str = Field(pattern=r"^[A-Z][A-Z0-9.-]{0,9}$")
    min_annual_payout: Decimal = Field(gt=0)
    payouts: list[RecordedPayout] | None = Field(default=None, max_length=64)


class Payout(BaseModel):
    """One distribution already announced. Amount is dollars per share."""

    model_config = ConfigDict(extra="forbid")

    ex_date: date
    amount: str


class IncomeReview(BaseModel):
    """Trailing payout against the policy. ``clean`` means the minimum was met."""

    model_config = ConfigDict(extra="forbid")

    symbol: str
    payouts: list[Payout]
    trailing_payout: str
    minimum: str
    breach: bool
    clean: bool
