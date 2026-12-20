"""Read-only equity book: positions, cash, and fills a brokerage has already reported.

This is an account observation stored under a strategy_id. It is not an order, not
buying power, and not an opening-range record. The pipeline does not read it.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# Listed equity tickers, including class shares (BRK.B, BF-B). Option symbols do not fit.
_SYMBOL = r"^[A-Z][A-Z0-9.-]{0,9}$"
_OCC = r"^[A-Z]{1,6}\d{6}[CP]\d{8}$"
_EQUITY_FILLS = frozenset({"buy", "sell", "sell_short", "buy_to_cover"})
_OPTION_FILLS = frozenset({"buy_to_open", "sell_to_close", "sell_to_open", "buy_to_close"})
_FILL_SIDES = Literal[
    "buy",
    "sell",
    "sell_short",
    "buy_to_cover",
    "buy_to_open",
    "sell_to_close",
    "sell_to_open",
    "buy_to_close",
]


def _finite(value: Decimal) -> Decimal:
    if not value.is_finite():
        msg = "must be a finite number"
        raise ValueError(msg)
    return value


class OptionContract(BaseModel):
    """One listed option the brokerage already reported. No chain, no greeks, and no IV."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    occ_symbol: str = Field(pattern=_OCC)
    underlying: str = Field(pattern=_SYMBOL)
    expiry: date
    right: Literal["call", "put"]
    strike: Decimal = Field(gt=0)
    multiplier: int = Field(default=100, ge=1, le=1000)

    @field_validator("strike")
    @classmethod
    def finite_strike(cls, value: Decimal) -> Decimal:
        return _finite(value)


class BookPosition(BaseModel):
    """Shares or contracts already held. Quantity is positive; side says long or short."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str = Field(pattern=_SYMBOL)
    quantity: Decimal = Field(gt=0, le=Decimal("1000000000"))
    side: Literal["long", "short"]
    contract: OptionContract | None = None
    # Set by the import. Unset means a listed equity. The allocator does not invent a sleeve.
    instrument_class: Literal["equity", "bond", "etf"] | None = None
    # Price recorded with the position. Unset means this book does not carry a mark.
    mark: Decimal | None = None

    @field_validator("quantity")
    @classmethod
    def finite_quantity(cls, value: Decimal) -> Decimal:
        return _finite(value)

    @field_validator("mark")
    @classmethod
    def positive_mark(cls, value: Decimal | None) -> Decimal | None:
        if value is None:
            return None
        if _finite(value) <= 0:
            msg = "mark must be a positive finite price"
            raise ValueError(msg)
        return value

    @model_validator(mode="after")
    def underlying_matches(self) -> BookPosition:
        if self.contract is not None and self.symbol != self.contract.underlying:
            msg = "symbol is the underlying when a contract is set"
            raise ValueError(msg)
        return self


class BookFill(BaseModel):
    """One fill the brokerage has already reported. Not an instruction to trade."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    fill_id: str = Field(min_length=1, max_length=80)
    symbol: str = Field(pattern=_SYMBOL)
    side: _FILL_SIDES
    quantity: Decimal = Field(gt=0, le=Decimal("1000000000"))
    price: Decimal = Field(gt=0)
    filled_at: datetime
    contract: OptionContract | None = None

    @field_validator("quantity", "price")
    @classmethod
    def finite_number(cls, value: Decimal) -> Decimal:
        return _finite(value)

    @model_validator(mode="after")
    def fill_matches_contract(self) -> BookFill:
        if self.contract is None and self.side not in _EQUITY_FILLS:
            msg = "an equity or futures fill uses buy, sell, sell_short, or buy_to_cover"
            raise ValueError(msg)
        if self.contract is not None and self.side not in _OPTION_FILLS:
            msg = "an option fill uses buy_to_open, sell_to_close, sell_to_open, or buy_to_close"
            raise ValueError(msg)
        if self.contract is not None and self.symbol != self.contract.underlying:
            msg = "symbol is the underlying when a contract is set"
            raise ValueError(msg)
        return self

    @field_validator("filled_at")
    @classmethod
    def tz_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            msg = "filled_at must be timezone-aware"
            raise ValueError(msg)
        return value.astimezone(UTC)


class BookCashFlow(BaseModel):
    """Cash the account already received or paid. A contribution is not an order."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    flow_id: str = Field(min_length=1, max_length=80)
    kind: Literal["contribution", "withdrawal"]
    amount: Decimal = Field(gt=0)
    occurred_on: date

    @field_validator("amount")
    @classmethod
    def finite_amount(cls, value: Decimal) -> Decimal:
        return _finite(value)


class EquityBook(BaseModel):
    """Cash balance plus positions, fills, and cash flows. Extra keys (orders, buying power) are rejected."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    cash: Decimal
    positions: list[BookPosition] = Field(default_factory=list, max_length=500)
    fills: list[BookFill] = Field(default_factory=list, max_length=2000)
    cash_flows: list[BookCashFlow] = Field(default_factory=list, max_length=500)

    @field_validator("cash")
    @classmethod
    def finite_cash(cls, value: Decimal) -> Decimal:
        return _finite(value)

    @model_validator(mode="after")
    def unique_rows(self) -> EquityBook:
        held = [(row.symbol, row.side, row.contract.occ_symbol if row.contract else "") for row in self.positions]
        if len(held) != len(set(held)):
            msg = "positions has two rows for the same symbol and side"
            raise ValueError(msg)
        fill_ids = [row.fill_id for row in self.fills]
        if len(fill_ids) != len(set(fill_ids)):
            msg = "fills has a duplicate fill_id"
            raise ValueError(msg)
        flow_ids = [row.flow_id for row in self.cash_flows]
        if len(flow_ids) != len(set(flow_ids)):
            msg = "cash_flows has a duplicate flow_id"
            raise ValueError(msg)
        return self
