"""Target weights the person wrote, and the drift of the book against them.

A sleeve with no target is outside the band. The builder does not invent a target.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

_SLEEVE = Literal["equity", "bond", "etf", "cash"]


class SleeveTarget(BaseModel):
    """One target the person already set."""

    model_config = ConfigDict(extra="forbid")

    sleeve: _SLEEVE
    target: Decimal = Field(ge=0, le=1)
    band: Decimal = Field(gt=0, le=1)


class AllocationPolicy(BaseModel):
    """The targets for this account. Duplicate sleeves are rejected."""

    model_config = ConfigDict(extra="forbid")

    sleeves: list[SleeveTarget] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def one_row_per_sleeve(self) -> AllocationPolicy:
        names = [row.sleeve for row in self.sleeves]
        if len(names) != len(set(names)):
            msg = "sleeves has two rows for the same sleeve"
            raise ValueError(msg)
        return self


class SleeveDrift(BaseModel):
    """Actual weight against the stored target. ``inside_band`` is false when the target is missing."""

    model_config = ConfigDict(extra="forbid")

    sleeve: str
    actual: str | None = None
    target: str | None = None
    band: str | None = None
    inside_band: bool


class AllocationDrift(BaseModel):
    """``clean`` means every sleeve that has weight or a target is inside its band."""

    model_config = ConfigDict(extra="forbid")

    sleeves: list[SleeveDrift]
    inside_band: bool
    clean: bool
