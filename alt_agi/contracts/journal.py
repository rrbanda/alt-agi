"""A profile's decision and the outcome joined to fills already in the book.

ALT-ORB-01 keeps SIGNALS, DECISION and TRADE_OUTCOME. These records are for every
other profile. A decision stores what the person already did or declined. An outcome
names that decision, the book, and the window. Realized P&L is computed from the
book's fills when the record is read. The payload cannot carry an order or a P&L.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_SYMBOL = r"^[A-Z][A-Z0-9.-]{0,9}$"
_ID = r"^[A-Za-z0-9._:-]{1,80}$"


def _finite(value: Decimal) -> Decimal:
    if not value.is_finite():
        raise ValueError("must be a finite number")
    return value


class ProfileDecision(BaseModel):
    """The action a person took or declined. ``order_ref`` is a brokerage reference, never sent."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    action: Literal["taken", "declined"]
    symbol: str = Field(pattern=_SYMBOL)
    side: Literal["buy", "sell", "sell_short", "buy_to_cover", "none"]
    quantity: Decimal | None = None
    decided_at: datetime
    order_ref: str | None = Field(default=None, pattern=_ID)
    evidence_ids: list[str] = Field(default_factory=list, max_length=20)
    note: str | None = Field(default=None, max_length=400)

    @field_validator("quantity")
    @classmethod
    def finite_quantity(cls, value: Decimal | None) -> Decimal | None:
        return None if value is None else _finite(value)

    @field_validator("decided_at")
    @classmethod
    def tz_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("decided_at must be timezone-aware")
        return value

    @field_validator("evidence_ids")
    @classmethod
    def evidence_id_shape(cls, value: list[str]) -> list[str]:
        for item in value:
            if len(item) > 80 or not item:
                raise ValueError("evidence_ids entries must be 1-80 characters")
        return value

    @model_validator(mode="after")
    def action_shape(self) -> ProfileDecision:
        if self.action == "declined":
            if self.side != "none" or self.quantity is not None or self.order_ref is not None:
                raise ValueError("a declined decision has side none, no quantity and no order_ref")
            return self
        if self.side == "none" or self.quantity is None or self.quantity <= 0:
            raise ValueError("a taken decision needs a trade side and a positive quantity")
        return self


class ProfileOutcomeLink(BaseModel):
    """Which decision and book to join, and the window. P&L is not a client field."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    decision_snapshot_id: str = Field(pattern=_ID)
    book_snapshot_id: str = Field(pattern=_ID)
    window_start: date
    window_end: date

    @model_validator(mode="after")
    def window_order(self) -> ProfileOutcomeLink:
        if self.window_end < self.window_start:
            raise ValueError("window_end is before window_start")
        if (self.window_end - self.window_start).days > 3660:
            raise ValueError("window is longer than 10 years")
        return self
