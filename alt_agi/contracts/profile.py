"""Persona profile: who a ``strategy_id`` is.

The profile is identity. It names the persona, the strategy or style, the horizon,
and which evidence, skills, and levers belong to that identity. It is not an order
and it does not carry ranking weights, freshness deadlines, or a broker route.

``ORB_PROFILE`` is the systematic day trader. Its ``implementation_id`` is ``orb-v1``,
which means the existing opening-range code remains the implementation. The per-snapshot
chain and the lever and gate reports run only for that profile. Market-wide premarket
records and the catalyst-veto read stay available to the ORB worker.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

ProfileCategory = Literal["trader", "investor"]
DecisionRight = Literal["gate", "advise"]
ProfileSide = Literal["long", "short", "long_short"]

_MAX_BLACKOUT_MINUTES = 30
_MAX_TICKER_CHARS = 10


class ProfileUniverse(BaseModel):
    """Where this persona trades or invests. The brokerage is the venue of execution."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    asset_class: Literal["us_equity", "index_future"]
    calendar: Literal["NYSE", "CME"]
    timezone: Literal["US/Eastern"]
    venue: str = Field(min_length=1, max_length=200)


class PersonaProfile(BaseModel):
    """One stored persona, keyed by ``strategy_id``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    strategy_id: str = Field(min_length=1, max_length=64)
    persona: str = Field(min_length=1, max_length=80)
    category: ProfileCategory
    strategy: str | None = Field(default=None, max_length=80)
    setup: str | None = Field(default=None, max_length=120)
    style: str | None = Field(default=None, max_length=120)
    horizon: str = Field(min_length=1, max_length=200)
    universe: ProfileUniverse
    side: ProfileSide | None = None
    decision_right: DecisionRight
    outcome_window: str = Field(min_length=1, max_length=200)
    implementation_id: str = Field(min_length=1, max_length=64)
    evidence_types: tuple[str, ...]
    skill_ids: tuple[str, ...]
    lever_ids: tuple[str, ...]
    # Positive dollars. None means this profile has no loss-limit rule.
    loss_limit: Decimal | None = None
    # Names whose halt, earnings or new filing stands the session down.
    hard_stop_symbols: tuple[str, ...] = ()
    # When true, an open position into the event is a breach. Take or fade stays judgment.
    always_flat: bool = False
    # Minutes before and after a macro print that this profile treats as closed. None means no such rule.
    macro_blackout_minutes: int | None = None
    builtin: bool
    recorded_at: datetime | None = None

    @field_validator("loss_limit")
    @classmethod
    def loss_limit_amount(cls, value: Decimal | None) -> Decimal | None:
        if value is None:
            return None
        if not value.is_finite() or value <= 0:
            msg = "loss_limit must be a positive finite amount"
            raise ValueError(msg)
        return value

    @field_validator("macro_blackout_minutes")
    @classmethod
    def blackout_minutes(cls, value: int | None) -> int | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= _MAX_BLACKOUT_MINUTES:
            msg = "macro_blackout_minutes must be from 1 to 30"
            raise ValueError(msg)
        return value

    @field_validator("hard_stop_symbols")
    @classmethod
    def hard_stop_tickers(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for symbol in value:
            if not symbol.isascii() or not symbol.isupper() or len(symbol) > _MAX_TICKER_CHARS:
                msg = "hard_stop_symbols must be listed equity tickers"
                raise ValueError(msg)
        return value


# The systematic day trader's skills and the lever catalog are locked to these tuples by
# tests/unit/test_persona_profile.py. A profile-host skill is not added here. A new
# opening-range skill or lever updates this profile in the same change.
# Order of lever_ids is application order.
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

# Operational records the opening-range gate actually publishes. TradeSignal and
# PositionSizeRecommendation stay reserved and are not part of this profile.
_ORB_EVIDENCE_TYPES = (
    "CandidateRanking",
    "CatalystAssessment",
    "EligibilityAssessment",
    "EventCalendar",
    "MarketRegimeAssessment",
    "PremktScanResult",
)

ORB_IMPLEMENTATION_ID = "orb-v1"
ORB_STRATEGY_ID = "ALT-ORB-01"

ORB_PROFILE = PersonaProfile(
    strategy_id=ORB_STRATEGY_ID,
    persona="Systematic day trader",
    category="trader",
    strategy=ORB_STRATEGY_ID,
    setup="Opening-range breakout",
    style=None,
    horizon="one NYSE cash session, flat by the close",
    universe=ProfileUniverse(
        asset_class="us_equity",
        calendar="NYSE",
        timezone="US/Eastern",
        venue="US listed equities",
    ),
    side="long",
    decision_right="gate",
    outcome_window="same-session gross P&L and close reason",
    implementation_id=ORB_IMPLEMENTATION_ID,
    evidence_types=_ORB_EVIDENCE_TYPES,
    skill_ids=_ORB_SKILL_IDS,
    lever_ids=_ORB_LEVER_IDS,
    builtin=True,
)

DISC_STRATEGY_ID = "ALT-DISC-01"

DISC_PROFILE = PersonaProfile(
    strategy_id=DISC_STRATEGY_ID,
    persona="Discretionary day trader",
    category="trader",
    strategy="Intraday momentum",
    setup="Gap-and-go",
    style=None,
    horizon="One NYSE cash session, flat by the close",
    universe=ProfileUniverse(
        asset_class="us_equity",
        calendar="NYSE",
        timezone="US/Eastern",
        venue="US listed equities",
    ),
    side="long_short",
    decision_right="advise",
    outcome_window="That session's realized P&L from stored fills",
    implementation_id="advise-v1",
    evidence_types=("SessionHazard",),
    skill_ids=("session-plan", "session-review"),
    lever_ids=(),
    loss_limit=Decimal("500"),
    hard_stop_symbols=("AAPL",),
    builtin=True,
)

SWING_STRATEGY_ID = "ALT-SWING-01"

SWING_PROFILE = PersonaProfile(
    strategy_id=SWING_STRATEGY_ID,
    persona="Swing trader",
    category="trader",
    strategy="Swing trading",
    setup="Trend continuation",
    style=None,
    horizon="Several sessions to a few weeks",
    universe=ProfileUniverse(
        asset_class="us_equity",
        calendar="NYSE",
        timezone="US/Eastern",
        venue="US listed equities",
    ),
    side="long",
    decision_right="advise",
    outcome_window="Realized P&L over the intended hold, from stored fills",
    implementation_id="advise-v1",
    evidence_types=("HoldCalendar",),
    skill_ids=("idea-review", "book-review", "exit-review"),
    lever_ids=(),
    builtin=True,
)

EVENT_STRATEGY_ID = "ALT-EVENT-01"

EVENT_PROFILE = PersonaProfile(
    strategy_id=EVENT_STRATEGY_ID,
    persona="Event-driven trader",
    category="trader",
    strategy="Earnings trades",
    setup=None,
    style=None,
    horizon="The session of the event",
    universe=ProfileUniverse(
        asset_class="us_equity",
        calendar="NYSE",
        timezone="US/Eastern",
        venue="US listed equities",
    ),
    side="long_short",
    decision_right="advise",
    outcome_window="Realized P&L from the event session's stored fills",
    implementation_id="advise-v1",
    evidence_types=("EventExposure",),
    skill_ids=("event-brief",),
    lever_ids=(),
    always_flat=True,
    builtin=True,
)

SHORT_STRATEGY_ID = "ALT-SHORT-01"

SHORT_PROFILE = PersonaProfile(
    strategy_id=SHORT_STRATEGY_ID,
    persona="Short seller",
    category="trader",
    strategy="Catalyst short",
    setup=None,
    style=None,
    horizon="Until the cover condition already written on the thesis",
    universe=ProfileUniverse(
        asset_class="us_equity",
        calendar="NYSE",
        timezone="US/Eastern",
        venue="US listed equities",
    ),
    side="short",
    decision_right="advise",
    outcome_window="Realized P&L from the short fill to the cover fill",
    implementation_id="advise-v1",
    evidence_types=("ShortThesis", "CoverNote"),
    skill_ids=("short-thesis", "cover-review"),
    lever_ids=(),
    builtin=True,
)

FUT_STRATEGY_ID = "ALT-FUT-01"

FUT_PROFILE = PersonaProfile(
    strategy_id=FUT_STRATEGY_ID,
    persona="Index futures day trader",
    category="trader",
    strategy="Intraday index futures",
    setup="Opening drive",
    style=None,
    horizon="The overnight and the cash session, flat by the cash close",
    universe=ProfileUniverse(
        asset_class="index_future",
        calendar="CME",
        timezone="US/Eastern",
        venue="CME equity index futures",
    ),
    side="long_short",
    decision_right="advise",
    outcome_window="That session's realized P&L from stored fills",
    implementation_id="advise-v1",
    evidence_types=("FuturesSession",),
    skill_ids=("futures-session-brief", "futures-session-review"),
    lever_ids=(),
    macro_blackout_minutes=5,
    builtin=True,
)

OPT_STRATEGY_ID = "ALT-OPT-01"

OPT_PROFILE = PersonaProfile(
    strategy_id=OPT_STRATEGY_ID,
    persona="Directional options trader",
    category="trader",
    strategy="Long options or debit spreads",
    setup=None,
    style=None,
    horizon="Until expiration",
    universe=ProfileUniverse(
        asset_class="us_equity",
        calendar="NYSE",
        timezone="US/Eastern",
        venue="US listed equity options",
    ),
    side="long",
    decision_right="advise",
    outcome_window="Premium paid and the fill P&L through expiration",
    implementation_id="advise-v1",
    evidence_types=("OptionExposure",),
    skill_ids=("structure-review",),
    lever_ids=(),
    loss_limit=Decimal("2000"),
    builtin=True,
)

PREM_STRATEGY_ID = "ALT-PREM-01"

PREM_PROFILE = PersonaProfile(
    strategy_id=PREM_STRATEGY_ID,
    persona="Premium seller",
    category="trader",
    strategy="Covered calls, cash-secured puts, or short premium",
    setup=None,
    style=None,
    horizon="The option cycle through expiration",
    universe=ProfileUniverse(
        asset_class="us_equity",
        calendar="NYSE",
        timezone="US/Eastern",
        venue="US listed equity options",
    ),
    side="short",
    decision_right="advise",
    outcome_window="Premium kept and assignment through expiration",
    implementation_id="advise-v1",
    evidence_types=("PremiumCycle",),
    skill_ids=("cycle-review",),
    lever_ids=(),
    builtin=True,
)

FUND_STRATEGY_ID = "ALT-FUND-01"

FUND_PROFILE = PersonaProfile(
    strategy_id=FUND_STRATEGY_ID,
    persona="Fundamental investor",
    category="investor",
    strategy=None,
    setup=None,
    style="Quality",
    horizon="Multi-year",
    universe=ProfileUniverse(
        asset_class="us_equity",
        calendar="NYSE",
        timezone="US/Eastern",
        venue="US listed equities",
    ),
    side="long",
    decision_right="advise",
    outcome_window="Result versus the named benchmark over the thesis window",
    implementation_id="advise-v1",
    evidence_types=("FundamentalReview",),
    skill_ids=("thesis-review", "holdings-review"),
    lever_ids=(),
    builtin=True,
)

ALLOC_STRATEGY_ID = "ALT-ALLOC-01"

ALLOC_PROFILE = PersonaProfile(
    strategy_id=ALLOC_STRATEGY_ID,
    persona="Asset allocator",
    category="investor",
    strategy=None,
    setup=None,
    style="Strategic asset allocation",
    horizon="Multi-year",
    universe=ProfileUniverse(
        asset_class="us_equity",
        calendar="NYSE",
        timezone="US/Eastern",
        venue="US listed equities and bonds",
    ),
    side="long",
    decision_right="advise",
    outcome_window="Drift from the stored target weights",
    implementation_id="advise-v1",
    evidence_types=("AllocationDrift",),
    skill_ids=("rebalance-note",),
    lever_ids=(),
    builtin=True,
)

ADV_STRATEGY_ID = "ALT-ADV-01"

ADV_PROFILE = PersonaProfile(
    strategy_id=ADV_STRATEGY_ID,
    persona="Investment advisor",
    category="investor",
    strategy=None,
    setup=None,
    style="The client's style, per household",
    horizon="The household",
    universe=ProfileUniverse(
        asset_class="us_equity",
        calendar="NYSE",
        timezone="US/Eastern",
        venue="US listed funds and equities",
    ),
    side="long",
    decision_right="advise",
    outcome_window="The household's stored checks",
    implementation_id="advise-v1",
    evidence_types=("HouseholdReview",),
    skill_ids=("household-review",),
    lever_ids=(),
    builtin=True,
)

TACT_STRATEGY_ID = "ALT-TACT-01"

TACT_PROFILE = PersonaProfile(
    strategy_id=TACT_STRATEGY_ID,
    persona="Tactical allocator",
    category="investor",
    strategy="Tactical asset allocation",
    setup=None,
    style=None,
    horizon="The lookback the rule names",
    universe=ProfileUniverse(
        asset_class="us_equity",
        calendar="NYSE",
        timezone="US/Eastern",
        venue="US listed ETFs",
    ),
    side="long",
    decision_right="advise",
    outcome_window="Stay or rotate on the stored absolute-momentum rule",
    implementation_id="advise-v1",
    evidence_types=("TacticalSignal",),
    skill_ids=("allocation-review",),
    lever_ids=(),
    builtin=True,
)

RET_STRATEGY_ID = "ALT-RET-01"

RET_PROFILE = PersonaProfile(
    strategy_id=RET_STRATEGY_ID,
    persona="Retirement investor",
    category="investor",
    strategy=None,
    setup=None,
    style="The fixed allocation they fund",
    horizon="The contribution month",
    universe=ProfileUniverse(
        asset_class="us_equity",
        calendar="NYSE",
        timezone="US/Eastern",
        venue="US listed funds",
    ),
    side="long",
    decision_right="advise",
    outcome_window="This month's contribution against the stored plan",
    implementation_id="advise-v1",
    evidence_types=("PlanCheck",),
    skill_ids=("plan-check",),
    lever_ids=(),
    builtin=True,
)

INC_STRATEGY_ID = "ALT-INC-01"

INC_PROFILE = PersonaProfile(
    strategy_id=INC_STRATEGY_ID,
    persona="Equity-income investor",
    category="investor",
    strategy=None,
    setup=None,
    style="Dividend investing",
    horizon="Multi-year",
    universe=ProfileUniverse(
        asset_class="us_equity",
        calendar="NYSE",
        timezone="US/Eastern",
        venue="US listed equities",
    ),
    side="long",
    decision_right="advise",
    outcome_window="Trailing payout against the stated dollars per share",
    implementation_id="advise-v1",
    evidence_types=("IncomeReview",),
    skill_ids=("income-review",),
    lever_ids=(),
    builtin=True,
)

BUILTIN_PROFILES: tuple[PersonaProfile, ...] = (
    ORB_PROFILE,
    DISC_PROFILE,
    SWING_PROFILE,
    EVENT_PROFILE,
    SHORT_PROFILE,
    FUT_PROFILE,
    OPT_PROFILE,
    PREM_PROFILE,
    FUND_PROFILE,
    INC_PROFILE,
    ALLOC_PROFILE,
    TACT_PROFILE,
    RET_PROFILE,
    ADV_PROFILE,
)

# Builtin advise personas (every builtin except the ALT-ORB-01 gate). The opening-range chain
# skips their CANDIDATES; any other strategy_id is ranked as before the personas existed.
ADVISE_STRATEGY_IDS: frozenset[str] = frozenset(
    profile.strategy_id for profile in BUILTIN_PROFILES if profile.decision_right == "advise"
)
