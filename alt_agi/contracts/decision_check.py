"""A check before a decision: the person's own rules evaluated on the book as it would be after the
trade they are considering, against fetched facts. Read-only; never a recommendation."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from alt_agi.contracts.profile import ProfilePlan
from alt_agi.contracts.profile_check import RuleResult, RuleStatus

DecisionSide = Literal["buy", "sell", "sell_short", "buy_to_cover"]
NOTICE = (
    "Your rules and fetched facts only — not a recommendation. alt-agi does not say whether to trade; "
    "the decision is yours."
)


class ConsideredAction(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str = Field(pattern=r"^[A-Z][A-Z0-9.-]{0,9}$")
    side: DecisionSide
    quantity: Decimal | None = Field(default=None, gt=0, le=Decimal("1000000000"))
    hold_until: date | None = None
    reason: str | None = Field(default=None, max_length=1000, description="The person's written reason")


class DecisionQuery(ConsideredAction):
    """GET /v1/persons/me/decision-check query: the pot and the considered action."""

    strategy_id: str = Field(pattern=r"^[A-Za-z0-9._:-]{1,64}$")

    def action(self) -> ConsideredAction:
        return ConsideredAction.model_validate(self.model_dump(exclude={"strategy_id"}))


class RuleChange(BaseModel):
    """A rule whose status the considered trade would change (or a check that only exists because of it)."""

    model_config = ConfigDict(frozen=True)

    rule: str
    before: RuleStatus | None
    after: RuleStatus
    summary: str


class DecisionCheck(BaseModel):
    model_config = ConfigDict(frozen=True)

    strategy_id: str
    pot_label: str
    session_date: date
    action: ConsideredAction
    price: str | None = Field(description="Latest fetched close used to value the trade (None: not fetched)")
    changes: list[RuleChange]
    results_after: list[RuleResult]
    data_gaps: list[str]
    reason_missing: bool
    needs_quantity: bool = Field(description="True when concentration could not be checked without a quantity")
    on_attention_list: bool | None = Field(
        default=None,
        description="On today's premarket gap scan (unusual-volume movers); None when no scan was stored",
    )
    your_plan: ProfilePlan | None = Field(
        default=None, description="Shown when the trade reduces risk: the person's plan in their own words"
    )
    notice: str = NOTICE
