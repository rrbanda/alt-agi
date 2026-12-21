"""Changes a person makes to one of their own pots, written as diff cards.

Every change names the value it replaces (``old``) and the value it writes (``new``). The server
refuses a change whose ``old`` is not what is stored now, so the arguments a person approves in
chat are the true before → after. Tiers follow the research (docs/product/ux-research.md):
explicit approval for rules, holdings and ideas; implicit with undo for journal decisions.
"""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from alt_agi.contracts.book import BookFill
from alt_agi.contracts.journal import ProfileDecision, ProfileIdea
from alt_agi.contracts.profile import ProfilePlan

ChangeKind = Literal["pot", "profile", "holdings", "idea", "decision", "note", "confirm", "undo"]
TIERS: dict[str, str] = {
    "pot": "explicit",
    "profile": "explicit",
    "holdings": "explicit",
    "idea": "explicit",
    "decision": "implicit",
    "note": "implicit",
    "confirm": "implicit",
    "undo": "implicit",
}
UNDO_HOURS = 24
_SYMBOL = r"^[A-Z][A-Z0-9.-]{0,9}$"
_STRATEGY = r"^[A-Za-z0-9._:-]{1,64}$"
_CHANGE_ID = r"^chg_[0-9a-f]{8,40}$"
_SOURCE_HELP = (
    "The person's own words this change came from (quoted on the card). From an agent, every number in a "
    "rule must appear here: thresholds are the person's, never the agent's."
)


class _Request(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    strategy_id: str = Field(pattern=_STRATEGY)
    source_message: str | None = Field(default=None, max_length=1000, description=_SOURCE_HELP)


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


class PlanChange(BaseModel):
    """The person's plan in their own words (purpose, loss scenario, drawdown plan)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    old: ProfilePlan | None = None
    new: ProfilePlan


class ProfileChange(_Request):
    """Rules, the pot's label or the person's plan, on an advisory profile the person owns."""

    rules: list[RuleChange] = Field(default_factory=list, max_length=12)
    label: TextChange | None = None
    plan: PlanChange | None = None

    @model_validator(mode="after")
    def _one_change(self) -> ProfileChange:
        if not self.rules and self.label is None and self.plan is None:
            msg = "a profile change needs a rule, label or plan change"
            raise ValueError(msg)
        kinds = [r.kind for r in self.rules]
        if len(kinds) != len(set(kinds)):
            msg = "each rule kind may appear once"
            raise ValueError(msg)
        return self


class PotCreate(BaseModel):
    """A new advisory pot from onboarding: the approach the person picked (a template id from the
    approach menu), its label, their rules in their words and their plan. The owner is the person
    the principal acts for; the strategy_id is minted from the person and the label."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    template: str = Field(min_length=1, max_length=40)
    label: str = Field(min_length=1, max_length=80)
    rules: list[dict[str, Any]] = Field(default_factory=list, max_length=20)
    plan: ProfilePlan | None = None
    source_message: str | None = Field(default=None, max_length=1000, description=_SOURCE_HELP)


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


class NoteEntry(_Request):
    """A note in the person's own words, optionally tagged and tied to a symbol (implicit tier — undo
    within 24 h). Not analysis: the agent's own observations are CHAT_NOTE records."""

    text: str = Field(min_length=1, max_length=1000)
    tags: list[str] = Field(default_factory=list, max_length=10)
    symbol: str | None = Field(default=None, pattern=_SYMBOL)

    @model_validator(mode="after")
    def _tag_shape(self) -> NoteEntry:
        for tag in self.tags:
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,29}", tag):
                msg = f"tag {tag!r}: lowercase letters, digits and dashes, at most 30"
                raise ValueError(msg)
        return self


class ConfirmRules(_Request):
    """The person says their rules still hold as written (implicit tier); quote their words."""


UNDOABLE = frozenset({"decision", "note"})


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
