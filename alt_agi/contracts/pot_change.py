"""Changes a person makes to one of their own pots, written as diff cards.

Every change names the value it replaces (``old``) and the value it writes (``new``). The server
refuses a change whose ``old`` is not what is stored now, so the arguments a person approves in
chat are the true before → after. Tiers follow the research (docs/product/ux-research.md):
explicit approval for rules, holdings and ideas; implicit with undo for journal decisions.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from alt_agi.contracts.book import BookFill
from alt_agi.contracts.journal import ProfileDecision, ProfileIdea

ChangeKind = Literal["profile", "holdings", "idea", "decision", "undo"]
TIERS: dict[str, str] = {
    "profile": "explicit",
    "holdings": "explicit",
    "idea": "explicit",
    "decision": "implicit",
    "undo": "implicit",
}
UNDO_HOURS = 24
_SYMBOL = r"^[A-Z][A-Z0-9.-]{0,9}$"
_STRATEGY = r"^[A-Za-z0-9._:-]{1,64}$"
_CHANGE_ID = r"^chg_[0-9a-f]{8,40}$"


class _Request(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    strategy_id: str = Field(pattern=_STRATEGY)
    source_message: str | None = Field(
        default=None, max_length=400, description="The person's own words this change came from (quoted on the card)"
    )


class RuleChange(BaseModel):
    """One rule kind: ``old`` = the stored rule (null when the profile has none), ``new`` = the rule
    to store (null removes it)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: str = Field(min_length=1, max_length=40)
    old: dict[str, Any] | None = None
    new: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _changes_something(self) -> RuleChange:
        if self.old == self.new:
            msg = f"rule {self.kind}: old and new are the same"
            raise ValueError(msg)
        for side in (self.old, self.new):
            if side is not None and side.get("kind", self.kind) != self.kind:
                msg = f"rule {self.kind}: old/new must be that kind"
                raise ValueError(msg)
        return self


class TextChange(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    old: str | None = Field(default=None, max_length=80)
    new: str = Field(min_length=1, max_length=80)


class ProfileChange(_Request):
    """Rules (and the pot's label) of an advisory profile the person owns."""

    rules: list[RuleChange] = Field(default_factory=list, max_length=12)
    label: TextChange | None = None

    @model_validator(mode="after")
    def _one_change(self) -> ProfileChange:
        if not self.rules and self.label is None:
            msg = "a profile change needs at least one rule change or a label change"
            raise ValueError(msg)
        kinds = [r.kind for r in self.rules]
        if len(kinds) != len(set(kinds)):
            msg = "each rule kind may appear once"
            raise ValueError(msg)
        return self


class PositionState(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    quantity: Decimal = Field(gt=0, le=Decimal("1000000000"))
    side: Literal["long", "short"]


class PositionChange(BaseModel):
    """A stock/ETF position by symbol: ``old`` null = new position, ``new`` null = position closed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str = Field(pattern=_SYMBOL)
    old: PositionState | None = None
    new: PositionState | None = None

    @model_validator(mode="after")
    def _changes_something(self) -> PositionChange:
        if self.old == self.new:
            msg = f"position {self.symbol}: old and new are the same"
            raise ValueError(msg)
        return self


class CashChange(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    old: Decimal
    new: Decimal


class HoldingsChange(_Request):
    """The pot's book: positions, cash and fills the person reports. Option positions are not edited here."""

    positions: list[PositionChange] = Field(default_factory=list, max_length=20)
    cash: CashChange | None = None
    fills_added: list[BookFill] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def _one_change(self) -> HoldingsChange:
        if not self.positions and self.cash is None and not self.fills_added:
            msg = "a holdings change needs a position, cash or fill change"
            raise ValueError(msg)
        symbols = [p.symbol for p in self.positions]
        if len(symbols) != len(set(symbols)):
            msg = "each symbol may appear once"
            raise ValueError(msg)
        return self


class IdeaChange(_Request):
    """An idea for one symbol: ``old`` = the stored idea (null when none), ``new`` replaces it
    (``status: closed`` closes it)."""

    symbol: str = Field(pattern=_SYMBOL)
    old: ProfileIdea | None = None
    new: ProfileIdea

    @model_validator(mode="after")
    def _same_symbol(self) -> IdeaChange:
        if self.new.symbol != self.symbol or (self.old is not None and self.old.symbol != self.symbol):
            msg = "old/new idea must be for the change's symbol"
            raise ValueError(msg)
        if self.old == self.new:
            msg = "old and new idea are the same"
            raise ValueError(msg)
        return self


class DecisionEntry(_Request):
    """A journal entry: what the person did or declined (implicit tier — undo within 24 h)."""

    decision: ProfileDecision


class UndoChange(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    change_id: str = Field(pattern=_CHANGE_ID)


class DiffLine(BaseModel):
    model_config = ConfigDict(frozen=True)

    field: str
    old: Any = None
    new: Any = None


class ChangeCard(BaseModel):
    """What was written: the diff (server-verified ``old``), where it landed, and how to undo it."""

    model_config = ConfigDict(frozen=True)

    change_id: str
    kind: ChangeKind
    tier: Literal["explicit", "implicit"]
    person_id: str
    strategy_id: str
    pot_label: str
    diff: list[DiffLine]
    applied_ref: str
    status: Literal["applied", "undone"] = "applied"
    source_message: str | None = None
    requested_by: str
    producer_run_id: str | None = None
    recorded_at: datetime
    undo_until: datetime | None = None
