"""The contribution plan the person already funds, and whether this month followed it.

The check names symbols only when they are already on the plan or already in the book.
"""

from __future__ import annotations

import re
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_SYMBOL = r"^[A-Z][A-Z0-9.-]{0,9}$"


class RetirementPlan(BaseModel):
    """Monthly dollars and the funds the plan already names."""

    model_config = ConfigDict(extra="forbid")

    contribution: Decimal = Field(gt=0)
    symbols: list[str] = Field(min_length=1, max_length=12)

    @field_validator("contribution")
    @classmethod
    def finite_contribution(cls, value: Decimal) -> Decimal:
        if not value.is_finite():
            msg = "must be a finite number"
            raise ValueError(msg)
        return value

    @field_validator("symbols")
    @classmethod
    def listed_symbols(cls, value: list[str]) -> list[str]:
        pattern = re.compile(_SYMBOL)
        if any(pattern.fullmatch(symbol) is None for symbol in value):
            msg = "symbols must be listed tickers"
            raise ValueError(msg)
        return value

    @model_validator(mode="after")
    def one_row_per_symbol(self) -> RetirementPlan:
        if len(self.symbols) != len(set(self.symbols)):
            msg = "symbols has two rows for the same symbol"
            raise ValueError(msg)
        return self


class PlanCheck(BaseModel):
    """``on_plan`` when the month's contributions match and the book holds the plan's symbols."""

    model_config = ConfigDict(extra="forbid")

    contribution: str
    received: str
    shortfall: str
    outside_plan: list[str]
    unheld: list[str]
    on_plan: bool
    clean: bool
