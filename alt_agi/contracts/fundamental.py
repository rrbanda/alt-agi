"""A fundamental thesis stored as written, and the review computed from it.

The thesis text is not rewritten. The review records a newer filing, guidance, or
earnings date, the holding's weight against the size rule, and the result against
the named benchmark. It carries no rating and no buy or sell instruction.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ThesisFacts(BaseModel):
    """Dates the person already recorded. A null date means that kind has no date on record."""

    model_config = ConfigDict(extra="forbid")

    filing: date | None = None
    guidance: date | None = None
    earnings: date | None = None


class FundamentalThesis(BaseModel):
    """Human-written thesis. Extra keys such as a rating or an action are rejected."""

    model_config = ConfigDict(extra="forbid")

    symbol: str = Field(pattern=r"^[A-Z][A-Z0-9.-]{0,9}$")
    thesis: str = Field(min_length=1, max_length=400)
    benchmark: str = Field(pattern=r"^[A-Z][A-Z0-9.-]{0,9}$")
    max_weight: Decimal = Field(gt=0, le=1)
    reviewed_as_of: date
    facts: ThesisFacts | None = None
    holding_result: Decimal | None = None
    benchmark_result: Decimal | None = None

    @field_validator("holding_result", "benchmark_result")
    @classmethod
    def finite_result(cls, value: Decimal | None) -> Decimal | None:
        if value is not None and not value.is_finite():
            msg = "must be a finite number"
            raise ValueError(msg)
        return value


class FundamentalReview(BaseModel):
    """Facts for one thesis. ``clean`` means the book does not hold the symbol."""

    model_config = ConfigDict(extra="forbid")

    symbol: str
    thesis: str
    benchmark: str
    changed: bool
    changes: list[str]
    weight: str | None = None
    max_weight: str
    weight_breach: bool
    holding_result: str | None = None
    benchmark_result: str | None = None
    ahead_of_benchmark: bool | None = None
    position_open: bool
    clean: bool
