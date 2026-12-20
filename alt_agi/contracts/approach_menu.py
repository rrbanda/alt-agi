"""The onboarding menu: the same approaches, in the same order, for everyone.

Never ranked, filtered or scored for a person — alt-agi does not say an approach "fits" anyone
(docs/product/ux-research.md). Each approach states what it is, the time it takes, what can go wrong
and, for active styles, the base rate once with its source. The interview questions are the person's
to answer in their own words; their answers become the pot's plan and rules only through a diff card
they approve.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from alt_agi.contracts.profile import TEMPLATES
from alt_agi.contracts.strategy import STAGE_MEANING, STRATEGIES


class BaseRate(BaseModel):
    model_config = ConfigDict(frozen=True)

    statement: str
    source: str


class Approach(BaseModel):
    model_config = ConfigDict(frozen=True)

    approach_id: str
    mode: Literal["advisory", "autonomous"]
    name: str
    what_it_is: str
    time_needed: str
    what_can_go_wrong: str
    base_rates: tuple[BaseRate, ...] = ()
    note: str | None = None


class Question(BaseModel):
    model_config = ConfigDict(frozen=True)

    key: str
    question: str
    why: str


NOTICE = (
    "alt-agi holds you to rules you write and checks them against fetched facts. It never tells you what "
    "to buy, sell or hold, never sizes a position, never says an approach suits you, and never places an "
    "order for you. It can be wrong: every fact it shows names its source so you can check it."
)

_DAY_TRADING = (
    BaseRate(
        statement="Among people in Brazil who day-traded for more than 300 days, 97% lost money.",
        source="Chague, De-Losso & Giovannetti (2020)",
    ),
    BaseRate(
        statement="In Taiwan, fewer than 1% of day traders earned reliable profits year after year.",
        source="Barber, Lee, Liu & Odean (2014)",
    ),
)
_TURNOVER = BaseRate(
    statement="Households that traded the most earned less than the market after costs.",
    source="Barber & Odean (2000)",
)
_OPTIONS = BaseRate(
    statement="Retail investors as a group lost money trading options in a large US study.",
    source="Bryzgalova, Pavlova & Sikorskaya (2023)",
)

_TIME = {
    "intraday": "Hours on every trading day, during market hours.",
    "swing": "Time on most days to follow open ideas and their exit levels.",
    "position": "A check-in every week, more around expirations or rotations.",
    "long_term": "A few hours a quarter, plus the plan's contributions.",
}
_RISK = {
    "day_trader": "Small losses add up fast; costs are paid on every trade.",
    "swing_trader": "Gaps through an exit level overnight; holding past the planned exit.",
    "event_trader": "Prices can jump either way on the event; the gap can skip any exit level.",
    "short_seller": "Losses on a short have no upper limit; borrow can be recalled.",
    "futures_day_trader": "Leverage: a small move against the position is a large loss of the money posted.",
    "options_trader": "An option can expire worthless; time decay works against a long option.",
    "premium_seller": "Small regular income with an occasional large loss; shares can be called away.",
    "fundamental_investor": "A thesis can be wrong for years; concentration in a few names.",
    "income_investor": "A dividend can be cut; chasing yield concentrates risk.",
    "asset_allocator": "Every sleeve can fall at once; rebalancing means buying what fell.",
    "tactical_allocator": "Whipsaw: the trend filter can switch late or often.",
    "retirement_investor": "Long falls in the market; stopping contributions after a loss.",
}
_RATES = {
    "day_trader": _DAY_TRADING,
    "futures_day_trader": _DAY_TRADING,
    "swing_trader": (_TURNOVER,),
    "event_trader": (_TURNOVER,),
    "short_seller": (_TURNOVER,),
    "options_trader": (_OPTIONS,),
    "premium_seller": (_OPTIONS,),
}
# Individuals only: the advisor template is a household of client profiles (later, with counsel).
_MENU_TEMPLATES = tuple(t for t in TEMPLATES if t != "advisor")


def _advisory(template: str) -> Approach:
    t = TEMPLATES[template]
    return Approach(
        approach_id=template,
        mode="advisory",
        name=t.persona,
        what_it_is=t.description + " You decide and trade; alt-agi checks your rules.",
        time_needed=_TIME[t.horizon],
        what_can_go_wrong=_RISK[template],
        base_rates=_RATES.get(template, ()),
    )


def _autonomous(strategy_id: str) -> Approach:
    s = STRATEGIES[strategy_id]
    return Approach(
        approach_id=strategy_id,
        mode="autonomous",
        name=s.name,
        what_it_is=s.summary + " alt-backend trades it; the daily review shows what it did and why.",
        time_needed=s.time_needed,
        what_can_go_wrong=" ".join(s.risks),
        base_rates=(BaseRate(statement=s.base_rate, source=f"{s.strategy_id} registry entry"),),
        note=f"Stage: {s.stage} — {STAGE_MEANING[s.stage]} Trading for someone else needs counsel's review first.",
    )


def approaches() -> tuple[Approach, ...]:
    """Every approach, always in this order: advisory templates, then the strategies alt-backend runs."""
    return tuple(_advisory(t) for t in _MENU_TEMPLATES) + tuple(_autonomous(s) for s in STRATEGIES)


QUESTIONS: tuple[Question, ...] = (
    Question(key="purpose", question="What is this money for?", why="Names the pot and its horizon."),
    Question(key="horizon", question="When might you need it?", why="Money needed soon cannot wait out a fall."),
    Question(key="time", question="How much time a week will you give it?", why="Active approaches need daily time."),
    Question(
        key="loss_scenario",
        question="Your $10,000 is $7,000 after three months. What do you do?",
        why="Your answer, in your words, becomes part of your plan.",
    ),
    Question(
        key="drawdown_plan",
        question=(
            "Write the plan you want to be shown in a sell-off, while the market is calm — and how far down "
            "(a percent from the recent high) should trigger it."
        ),
        why="Shown back to you when that drop happens, and before you sell during a fall.",
    ),
    Question(
        key="rules",
        question="Pick an approach and say your rules as if-then statements, with your own numbers.",
        why="alt-agi drafts the rules from your words; it never sets a threshold for you.",
    ),
)
