"""Persona profile: who a ``strategy_id`` is and the rules they trade or invest by.

A profile is data. It names the persona, a template, the decision right and a list of typed
**rules**; the deterministic profile check evaluates those rules against the person's book,
their ideas and public facts alt-agi fetches itself. A new persona is a stored profile
(``PUT /v1/profiles/{strategy_id}``), not code.

``ORB_PROFILE`` (ALT-ORB-01, the systematic day trader alt-backend trades) is the only builtin
profile and the only ``gate``: its identity is this module, never a database row. Every other
profile is ``advise``: alt-agi records and advises, the person acts in their own brokerage.
Nothing here is an order, a position size or a broker route.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ProfileCategory = Literal["trader", "investor"]
DecisionRight = Literal["gate", "advise"]
Horizon = Literal["intraday", "swing", "position", "long_term"]
AccountEnvironment = Literal["paper", "live"]

SYMBOL_PATTERN = r"^[A-Z][A-Z0-9.-]{0,9}$"
STRATEGY_PATTERN = r"^[A-Za-z0-9._:-]{1,64}$"
_MAX_PCT = Decimal(100)


def _positive(value: Decimal, label: str) -> Decimal:
    if not value.is_finite() or value <= 0:
        msg = f"{label} must be a positive finite number"
        raise ValueError(msg)
    return value


def _percent(value: Decimal, label: str) -> Decimal:
    if not value.is_finite() or not 0 < value <= _MAX_PCT:
        msg = f"{label} must be a percent in (0, 100]"
        raise ValueError(msg)
    return value


class _Rule(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class LossLimitRule(_Rule):
    """Realized P&L for the day (from the book's fills) must stay above minus ``amount``."""

    kind: Literal["loss_limit"] = "loss_limit"
    amount: Decimal

    @field_validator("amount")
    @classmethod
    def _amount(cls, value: Decimal) -> Decimal:
        return _positive(value, "amount")


class StandDownNamesRule(_Rule):
    """A halt, earnings today or a new SEC filing on any of these names stands the day down."""

    kind: Literal["stand_down_names"] = "stand_down_names"
    symbols: tuple[Annotated[str, Field(pattern=SYMBOL_PATTERN)], ...] = Field(min_length=1, max_length=50)


class FlatIntoEventsRule(_Rule):
    """No open position into these events (earnings of the held name, scheduled macro prints)."""

    kind: Literal["flat_into_events"] = "flat_into_events"
    events: tuple[Literal["earnings", "macro"], ...] = Field(min_length=1)
    within_days: int = Field(default=1, ge=0, le=10, description="calendar days before the event")


class MacroBlackoutRule(_Rule):
    """Minutes before and after a scheduled macro print the person stands aside."""

    kind: Literal["macro_blackout"] = "macro_blackout"
    minutes: int = Field(ge=1, le=120)


class MaxWeightRule(_Rule):
    """No single long position above ``max_pct`` of the book (marked at the latest close)."""

    kind: Literal["max_weight"] = "max_weight"
    max_pct: Decimal

    @field_validator("max_pct")
    @classmethod
    def _pct(cls, value: Decimal) -> Decimal:
        return _percent(value, "max_pct")


class TargetAllocationRule(_Rule):
    """Target weights per holding; a weight outside target +/- ``band_pct`` needs a rebalance."""

    kind: Literal["target_allocation"] = "target_allocation"
    targets: dict[Annotated[str, Field(pattern=SYMBOL_PATTERN)], Decimal] = Field(min_length=1, max_length=50)
    band_pct: Decimal = Decimal(5)

    @model_validator(mode="after")
    def _weights(self) -> TargetAllocationRule:
        for symbol, pct in self.targets.items():
            _percent(pct, f"target for {symbol}")
        if sum(self.targets.values(), Decimal(0)) > _MAX_PCT:
            msg = "targets add up to more than 100 percent"
            raise ValueError(msg)
        _percent(self.band_pct, "band_pct")
        return self


class MinIncomeRule(_Rule):
    """Dividends received over the trailing year on what is held must reach ``annual_amount``."""

    kind: Literal["min_income"] = "min_income"
    annual_amount: Decimal

    @field_validator("annual_amount")
    @classmethod
    def _amount(cls, value: Decimal) -> Decimal:
        return _positive(value, "annual_amount")


class CoveredCallsOnlyRule(_Rule):
    """Every short call is covered by shares of the underlying already held."""

    kind: Literal["covered_calls_only"] = "covered_calls_only"


class PremiumBudgetRule(_Rule):
    """Premium paid for long options still open stays within ``amount``."""

    kind: Literal["premium_budget"] = "premium_budget"
    amount: Decimal

    @field_validator("amount")
    @classmethod
    def _amount(cls, value: Decimal) -> Decimal:
        return _positive(value, "amount")


class TrendFilterRule(_Rule):
    """Stay in risk while ``symbol``'s trailing return over the lookback is above ``min_return_pct``."""

    kind: Literal["trend_filter"] = "trend_filter"
    symbol: str = Field(pattern=SYMBOL_PATTERN)
    lookback_sessions: int = Field(ge=5, le=252)
    min_return_pct: Decimal = Decimal(0)


class ContributionPlanRule(_Rule):
    """Contributions recorded on the book this calendar month must reach ``monthly_amount``."""

    kind: Literal["contribution_plan"] = "contribution_plan"
    monthly_amount: Decimal

    @field_validator("monthly_amount")
    @classmethod
    def _amount(cls, value: Decimal) -> Decimal:
        return _positive(value, "monthly_amount")


class HouseholdRule(_Rule):
    """An advisor's household: clean only when every member profile's check is clean."""

    kind: Literal["household"] = "household"
    members: tuple[Annotated[str, Field(pattern=STRATEGY_PATTERN)], ...] = Field(min_length=1, max_length=20)


Rule = Annotated[
    LossLimitRule
    | StandDownNamesRule
    | FlatIntoEventsRule
    | MacroBlackoutRule
    | MaxWeightRule
    | TargetAllocationRule
    | MinIncomeRule
    | CoveredCallsOnlyRule
    | PremiumBudgetRule
    | TrendFilterRule
    | ContributionPlanRule
    | HouseholdRule,
    Field(discriminator="kind"),
]


class ProfileUniverse(BaseModel):
    """Where this persona trades or invests. The brokerage is the venue of execution."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    asset_class: Literal["us_equity", "index_future"] = "us_equity"
    calendar: Literal["NYSE", "CME"] = "NYSE"
    timezone: Literal["US/Eastern"] = "US/Eastern"
    venue: str = Field(default="US listed equities", min_length=1, max_length=200)


class ProfilePlan(BaseModel):
    """The person's own words from onboarding — shown back to them (a sell-off, a quarterly
    re-confirmation); never rewritten by alt-agi and never evidence of anything else."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    purpose: str | None = Field(default=None, max_length=200)
    loss_scenario: str | None = Field(default=None, max_length=500)
    drawdown_plan: str | None = Field(default=None, max_length=1000)
    # The person's own trigger: show the drawdown plan when their holdings are this far below their
    # high over the window (both numbers are theirs; none → the daily check does not look).
    drawdown_trigger_pct: Decimal | None = Field(default=None, gt=0, le=90)
    drawdown_window_sessions: int = Field(default=63, ge=5, le=252)


Periodic = Literal["weekly", "monthly", "quarterly"]
CHANNEL_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"


class Cadence(BaseModel):
    """When a pot is looked at. The defaults are what every pot got before cadences existed: the
    16:05 ET check, a review only when it is not clean, the weekly heartbeat, the monthly feedback
    and the quarterly re-confirmation — no pre-open check and no re-check on a change."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # 08:45 ET: the pre-open ProfileCheck (stand-down names, macro blackout, loss limit) before the open.
    pre_open: bool = False
    # A holdings or idea change runs the pot's check again; the change card carries the result.
    event_recheck: bool = False
    # After the 16:05 ET check: a review only when the check is not clean.
    post_close: Literal["review_if_not_clean"] = "review_if_not_clean"
    periodic: tuple[Periodic, ...] = ("weekly", "monthly", "quarterly")
    description: str = Field(default="", max_length=300)


class PersonaProfile(BaseModel):
    """One persona, keyed by ``strategy_id``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    strategy_id: str = Field(pattern=STRATEGY_PATTERN)
    persona: str = Field(min_length=1, max_length=80)
    template: str = Field(min_length=1, max_length=40)
    category: ProfileCategory
    horizon: Horizon
    universe: ProfileUniverse = ProfileUniverse()
    decision_right: DecisionRight = "advise"
    # The account environment the person's records (book, ideas, decisions) are stored in.
    environment: AccountEnvironment = "paper"
    # The person who owns this pot (``contracts.person.Person.person_id``) and how it is shown to them.
    owner: str | None = Field(default=None, pattern=r"^[A-Za-z0-9._:-]{1,64}$")
    label: str | None = Field(default=None, min_length=1, max_length=80)
    plan: ProfilePlan | None = None
    # When the person last confirmed (or wrote) these rules; commitments decay, so a quarter on the
    # weekly heartbeat asks them to re-confirm (services/pot_reviews.py).
    rules_confirmed_on: date | None = None
    # The pot's own chat channel, recorded by the alt-infra bridge (PUT /v1/profiles/{id}/channel).
    channel_id: str | None = Field(default=None, pattern=CHANNEL_PATTERN)
    rules: tuple[Rule, ...] = Field(default=(), max_length=20)
    skill_ids: tuple[str, ...] = ()
    lever_ids: tuple[str, ...] = ()
    evidence_types: tuple[str, ...] = ()
    builtin: bool = False
    recorded_at: datetime | None = None

    @model_validator(mode="after")
    def _shape(self) -> PersonaProfile:
        kinds = [rule.kind for rule in self.rules]
        if len(kinds) != len(set(kinds)):
            msg = "each rule kind may appear once"
            raise ValueError(msg)
        if self.decision_right == "gate" and not self.builtin:
            msg = "only the builtin opening-range profile may gate a trade"
            raise ValueError(msg)
        return self

    def rule(self, kind: str) -> Rule | None:
        return next((r for r in self.rules if r.kind == kind), None)


# ── ALT-ORB-01: the only builtin, the only gate ───────────────────────────────

# The systematic day trader's skills and levers are locked to these tuples by
# tests/unit/test_persona_profile.py. A new opening-range skill or lever updates this profile
# in the same change. Order of lever_ids is application order.
_ORB_SKILL_IDS = (
    "alert-investigation",
    "catalyst-review",
    "chat-action",
    "execution-analysis",
    "operator-copilot",
    "performance-evaluation",
    "pipeline-audit",
    "portfolio-analysis",
    "premarket-check",
    "product-discovery",
    "quantitative-research",
    "regime-review",
    "session-debrief",
    "strategy-copilot",
    "strategy-optimization",
    "weekly-review",
)
_ORB_LEVER_IDS = (
    "doubtful_sizing",
    "market_regime_rule",
    "regime_sizing",
    "predicted_return_scaling",
    "model_haircut",
    "risk_budget_cap",
    "eligibility_exclusion",
    "catalyst_veto",
)
# Operational records the opening-range gate publishes.
_ORB_EVIDENCE_TYPES = (
    "CandidateRanking",
    "CatalystAssessment",
    "EligibilityAssessment",
    "EventCalendar",
    "MarketRegimeAssessment",
    "PremktScanResult",
)

ORB_STRATEGY_ID = "ALT-ORB-01"

ORB_PROFILE = PersonaProfile(
    strategy_id=ORB_STRATEGY_ID,
    persona="Systematic day trader (opening-range breakout)",
    template="systematic_orb",
    category="trader",
    horizon="intraday",
    decision_right="gate",
    environment="paper",
    skill_ids=_ORB_SKILL_IDS,
    lever_ids=_ORB_LEVER_IDS,
    evidence_types=_ORB_EVIDENCE_TYPES,
    builtin=True,
)

BUILTIN_PROFILES: tuple[PersonaProfile, ...] = (ORB_PROFILE,)

# Skills every advisory profile has: the scheduled review, copilot answers, the monthly feedback and the
# pre-open voice of a pot whose cadence has a pre-open check (spec 0007).
ADVISE_SKILLS: tuple[str, ...] = ("profile-review", "profile-copilot", "profile-feedback", "pot-preopen")


# ── Templates: the common personas, as starting points ─────────────────────────


class ProfileTemplate(BaseModel):
    """A starting point: persona, horizon and the rules that usually fit, with example values."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    template: str
    persona: str
    category: ProfileCategory
    horizon: Horizon
    universe: ProfileUniverse = ProfileUniverse()
    example_rules: tuple[Rule, ...]
    description: str
    cadence: Cadence  # required: every template declares when its pots are looked at


_FUTURES = ProfileUniverse(asset_class="index_future", calendar="CME", venue="CME index futures")

# Cadence by template (spec 0001, persona layer).
_INTRADAY = Cadence(
    pre_open=True,
    event_recheck=True,
    periodic=("monthly",),
    description="Pre-open brief (stand-down, blackout, earnings, loss limit); a reported fill re-checks the "
    "loss limit and stand-down names; review if not clean; monthly habits.",
)
_SWING = Cadence(
    event_recheck=True,
    periodic=("weekly", "monthly"),
    description="A change re-checks invalidation levels and events inside the hold; review if not clean; "
    "weekly heartbeat and monthly feedback.",
)
_OPTIONS = Cadence(
    event_recheck=True,
    periodic=("monthly",),
    description="A change re-checks coverage and earnings before expiry; review if not clean; monthly feedback.",
)
_HOLDER = Cadence(
    periodic=("monthly",),
    description="Review only when a filing or dividend change makes the check not clean; monthly feedback.",
)
_ALLOCATOR = Cadence(
    periodic=("monthly", "quarterly"),
    description="Review only on a band or trend breach; monthly contribution check; quarterly rebalance and "
    "re-confirmation.",
)
DEFAULT_CADENCE = Cadence()

TEMPLATES: dict[str, ProfileTemplate] = {
    t.template: t
    for t in (
        ProfileTemplate(
            template="day_trader",
            persona="Discretionary day trader",
            category="trader",
            horizon="intraday",
            example_rules=(
                LossLimitRule(amount=Decimal(500)),
                StandDownNamesRule(symbols=("SPY",)),
                MacroBlackoutRule(minutes=5),
            ),
            description="Intraday momentum / gap-and-go; a daily loss limit and stand-down names.",
            cadence=_INTRADAY,
        ),
        ProfileTemplate(
            template="swing_trader",
            persona="Swing trader",
            category="trader",
            horizon="swing",
            example_rules=(FlatIntoEventsRule(events=("earnings",), within_days=1), MaxWeightRule(max_pct=Decimal(20))),
            description="Multi-day holds from written ideas (thesis, planned hold, invalidation level).",
            cadence=_SWING,
        ),
        ProfileTemplate(
            template="event_trader",
            persona="Event-driven trader",
            category="trader",
            horizon="swing",
            example_rules=(FlatIntoEventsRule(events=("earnings", "macro"), within_days=0),),
            description="Trades around earnings and macro prints; flat into the event when the rule says so.",
            cadence=_SWING,
        ),
        ProfileTemplate(
            template="short_seller",
            persona="Short seller",
            category="trader",
            horizon="swing",
            example_rules=(MaxWeightRule(max_pct=Decimal(10)), FlatIntoEventsRule(events=("earnings",))),
            description="Catalyst shorts from written theses with a cover level (no locate, no borrow data).",
            cadence=_SWING,
        ),
        ProfileTemplate(
            template="futures_day_trader",
            persona="Index futures day trader",
            category="trader",
            horizon="intraday",
            universe=_FUTURES,
            example_rules=(LossLimitRule(amount=Decimal(1000)), MacroBlackoutRule(minutes=10)),
            description="Intraday index futures; stands aside around scheduled macro prints.",
            cadence=_INTRADAY,
        ),
        ProfileTemplate(
            template="options_trader",
            persona="Directional options trader",
            category="trader",
            horizon="swing",
            example_rules=(PremiumBudgetRule(amount=Decimal(2000)), FlatIntoEventsRule(events=("earnings",))),
            description="Long options and debit spreads; a premium budget, earnings before expiry flagged.",
            cadence=_OPTIONS,
        ),
        ProfileTemplate(
            template="premium_seller",
            persona="Premium seller",
            category="trader",
            horizon="position",
            example_rules=(CoveredCallsOnlyRule(), FlatIntoEventsRule(events=("earnings",), within_days=0)),
            description="Covered calls / cash-secured puts; calls must be covered, earnings inside a cycle flagged.",
            cadence=_OPTIONS,
        ),
        ProfileTemplate(
            template="fundamental_investor",
            persona="Fundamental investor",
            category="investor",
            horizon="long_term",
            example_rules=(MaxWeightRule(max_pct=Decimal(15)),),
            description="Quality holdings from written theses; new filings and weight drift flagged.",
            cadence=_HOLDER,
        ),
        ProfileTemplate(
            template="income_investor",
            persona="Equity-income investor",
            category="investor",
            horizon="long_term",
            example_rules=(MinIncomeRule(annual_amount=Decimal(5000)), MaxWeightRule(max_pct=Decimal(10))),
            description="Dividend income; trailing-year dividends on holdings against a minimum.",
            cadence=_HOLDER,
        ),
        ProfileTemplate(
            template="asset_allocator",
            persona="Strategic asset allocator",
            category="investor",
            horizon="long_term",
            example_rules=(
                TargetAllocationRule(targets={"VTI": Decimal(60), "BND": Decimal(40)}, band_pct=Decimal(5)),
            ),
            description="Target weights per sleeve; a weight outside its band needs a rebalance.",
            cadence=_ALLOCATOR,
        ),
        ProfileTemplate(
            template="tactical_allocator",
            persona="Tactical asset allocator",
            category="investor",
            horizon="position",
            example_rules=(TrendFilterRule(symbol="SPY", lookback_sessions=200, min_return_pct=Decimal(0)),),
            description="Stays in risk while a trend filter holds, rotates to defense when it does not.",
            cadence=_ALLOCATOR,
        ),
        ProfileTemplate(
            template="retirement_investor",
            persona="Retirement investor",
            category="investor",
            horizon="long_term",
            example_rules=(
                ContributionPlanRule(monthly_amount=Decimal(1000)),
                TargetAllocationRule(targets={"VTI": Decimal(70), "BND": Decimal(30)}, band_pct=Decimal(5)),
            ),
            description="A fixed plan: monthly contributions and target weights.",
            cadence=_ALLOCATOR,
        ),
        ProfileTemplate(
            template="advisor",
            persona="Investment advisor (household)",
            category="investor",
            horizon="long_term",
            example_rules=(HouseholdRule(members=("CLIENT-A-IRA", "CLIENT-A-TAXABLE")),),
            description="A household of client profiles; clean only when every member's check is clean.",
            cadence=DEFAULT_CADENCE,
        ),
    )
}


def profile_from_template(
    strategy_id: str, template: str, rules: tuple[Rule, ...], environment: AccountEnvironment = "paper"
) -> PersonaProfile:
    """A new advisory profile from a template (persona / category / horizon) and its rules."""
    base = TEMPLATES[template]
    return PersonaProfile(
        strategy_id=strategy_id,
        persona=base.persona,
        template=template,
        category=base.category,
        horizon=base.horizon,
        universe=base.universe,
        environment=environment,
        rules=rules,
        skill_ids=ADVISE_SKILLS,
    )


def cadence_for(profile: PersonaProfile) -> Cadence:
    """The pot's cadence: its template's (an unknown template keeps the default cadence)."""
    template = TEMPLATES.get(profile.template)
    return template.cadence if template is not None else DEFAULT_CADENCE
