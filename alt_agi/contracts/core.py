"""Canonical intelligence protocol models — schema_version v1.

All timestamps must be timezone-aware UTC datetimes.
All monetary/financial quantities use Decimal where precision matters.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, UTC
from decimal import Decimal
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from alt_agi.contracts import registry as _registry

from alt_agi.contracts.experiments import (
    EvaluationPlan,
    EvaluationWindow,
    ExperimentEvaluation,
    ExperimentPhase,
    ExperimentVariant,
    ExperimentVerdict,
    StoredBacktestArms,
)

SCHEMA_VERSION = "v1"

# Reserved strategy_id for strategy-neutral, market-wide PUBLIC_OBSERVATION records
# (market regime, premarket gap scan, event calendar, eligibility): one record per
# session shared by every strategy. POST /v1/intelligence stamps it on
# PUBLIC_OBSERVATION records of these typed output types (and rejects it on any other
# record), strategy-filtered reads always include them, and their SSE events go to
# every strategy's subscribers.
MARKET_WIDE_STRATEGY_ID = "__market__"
# Derived from the typed-output registry (TypedOutputSpec.market_wide).
MARKET_WIDE_TYPED_OUTPUT_TYPES = _registry.MARKET_WIDE_TYPED_OUTPUT_TYPES


# ── Shared identity context ───────────────────────────────────────────────────


class StrategyContext(BaseModel):
    model_config = ConfigDict(frozen=True)

    installation_id: str
    environment: str
    account_ref: str
    strategy_id: str
    strategy_version: str
    config_digest: str
    session_id: str | None = None
    session_date: str | None = None  # YYYY-MM-DD ET
    data_feed: str
    source_type: SourceType


class SourceType(str, Enum):
    """Provenance classification for all observations and intelligence.

    Operational retrieval rules (enforced by IntelligenceRepo.list()):
    - LIVE_ACTUAL intelligence is ONLY consumable by LIVE_ACTUAL decision contexts.
    - PAPER_ACTUAL intelligence is ONLY consumable by PAPER_ACTUAL decision contexts.
    - PUBLIC_OBSERVATION intelligence (market regime, macro) is shareable across
      all operational environments — it has no account-specific scope.
    - HISTORICAL_REPLAY and SHADOW_SIMULATION are research-only; never operational.
    - SYNTHETIC_FIXTURE and QUARANTINED_FIXTURE are always excluded from retrieval.
    """

    LIVE_ACTUAL = "LIVE_ACTUAL"  # real broker execution, real money
    PAPER_ACTUAL = "PAPER_ACTUAL"  # Alpaca Paper simulation
    HISTORICAL_REPLAY = "HISTORICAL_REPLAY"  # backtest replay (BAR_MODELED)
    SHADOW_SIMULATION = "SHADOW_SIMULATION"  # hypothetical/counterfactual
    PUBLIC_OBSERVATION = "PUBLIC_OBSERVATION"  # public market data, shareable
    SYNTHETIC_FIXTURE = "SYNTHETIC_FIXTURE"  # test/dev, always excluded
    QUARANTINED_FIXTURE = "QUARANTINED_FIXTURE"  # corrupted, always excluded


# Operational retrieval: account observations + public data. Everything else is research /
# test data, returned only with exclude_fixtures=false (storage isolation_clause()).
OPERATIONAL_SOURCE_TYPES = frozenset(
    {SourceType.LIVE_ACTUAL.value, SourceType.PAPER_ACTUAL.value, SourceType.PUBLIC_OBSERVATION.value}
)
NON_OPERATIONAL_SOURCE_TYPES = frozenset(
    {
        SourceType.SYNTHETIC_FIXTURE.value,
        SourceType.QUARANTINED_FIXTURE.value,
        SourceType.HISTORICAL_REPLAY.value,
        SourceType.SHADOW_SIMULATION.value,
    }
)


# ── Data quality ──────────────────────────────────────────────────────────────


class DataQuality(str, Enum):
    COMPLETE = "COMPLETE"
    PARTIAL = "PARTIAL"
    UNAVAILABLE = "UNAVAILABLE"


# ── Snapshot types ────────────────────────────────────────────────────────────


class SnapshotType(str, Enum):
    SESSION = "SESSION"
    MARKET = "MARKET"
    CANDIDATES = "CANDIDATES"
    PORTFOLIO = "PORTFOLIO"
    EXECUTIONS = "EXECUTIONS"
    PERFORMANCE = "PERFORMANCE"
    NEWS = "NEWS"
    RESEARCH = "RESEARCH"
    DECISION = "DECISION"
    TRADE_OUTCOME = "TRADE_OUTCOME"
    # ORB session universe (alt-backend intelligence-export /universe): the symbols the
    # worker watched for a session, with how each entered (scan / ADV fallback / ETF floor).
    UNIVERSE = "UNIVERSE"
    # ORB breakout signals (alt-backend intelligence-export /signals): every confirmed
    # breakout, accepted or refused, with the refusal reason (e.g. CATALYST_VETO:<codes>,
    # ELIGIBILITY_EXCLUDED:<codes>, BELOW_MIN_QUANTITY_*) and, for sizing refusals, the
    # levers that acted on it (lever_effects).
    SIGNALS = "SIGNALS"
    # Counterfactual replays of breakouts an alt-agi skip lever vetoed (alt-backend drift
    # monitor, BAR_MODELED; source_type SHADOW_SIMULATION — research, never operational).
    SKIP_REPLAY = "SKIP_REPLAY"
    # Read-only equity account: positions, cash, and fills the brokerage already reported.
    EQUITY_BOOK = "EQUITY_BOOK"
    # What a person already did or declined in their brokerage. Not an order.
    PROFILE_DECISION = "PROFILE_DECISION"
    # Join of a profile decision to book fills. Numbers are computed on read.
    PROFILE_OUTCOME = "PROFILE_OUTCOME"


# ── Candidate payload ─────────────────────────────────────────────────────────


class CandidateEntry(BaseModel):
    model_config = ConfigDict(frozen=True)

    symbol: str
    baseline_rank: int
    or_open: Decimal
    or_high: Decimal
    or_low: Decimal
    or_close: Decimal
    or_volume: int
    relative_volume: Decimal
    atr: Decimal
    static_eligible: bool
    freeze_timestamp: datetime
    strategy_version: str
    candidate_digest: str

    @field_validator("freeze_timestamp")
    @classmethod
    def tz_aware(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError("freeze_timestamp must be timezone-aware")
        return v.astimezone(UTC)


class CandidatesPayload(BaseModel):
    model_config = ConfigDict(frozen=True)

    session_date: str
    freeze_timestamp: datetime
    candidates: list[CandidateEntry]
    candidate_count: int
    content_digest: str

    @field_validator("freeze_timestamp")
    @classmethod
    def tz_aware(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError("freeze_timestamp must be timezone-aware")
        return v.astimezone(UTC)


# ── Universe payload ──────────────────────────────────────────────────────────


class UniverseSymbol(BaseModel):
    """One symbol in the ORB session universe (alt-backend ``orb_universe`` row).

    Prices/ATR/ADV are Decimal-serialized strings in the backend export.
    """

    model_config = ConfigDict(frozen=True)

    symbol: str
    asset_id: str | None = None
    atr14: Decimal | None = None
    adv20: Decimal | None = None
    prior_close: Decimal | None = None
    rank: int | None = None
    source: str = "scan"  # scan | adv_fallback | etf_floor (open set: backend may add sources)
    added_at: datetime | None = None

    @field_validator("added_at")
    @classmethod
    def tz_aware_optional(cls, v: datetime | None) -> datetime | None:
        if v is None:
            return v
        if v.tzinfo is None:
            raise ValueError("added_at must be timezone-aware")
        return v.astimezone(UTC)


class UniversePayload(BaseModel):
    """Payload of a UNIVERSE snapshot."""

    model_config = ConfigDict(frozen=True)

    symbols: list[UniverseSymbol]
    total: int
    by_source: dict[str, int] = Field(default_factory=dict)


# ── Portfolio payload ─────────────────────────────────────────────────────────


class PortfolioPosition(BaseModel):
    model_config = ConfigDict(frozen=True)

    symbol: str
    quantity: int
    side: Literal["long", "short"]
    cost_basis: Decimal | None = None
    current_price: Decimal | None = None
    unrealized_pnl: Decimal | None = None
    strategy_owned: bool


class PortfolioPayload(BaseModel):
    model_config = ConfigDict(frozen=True)

    account_equity: Decimal | None
    cash: Decimal | None
    strategy_exposure: Decimal | None
    unrelated_exposure: Decimal | None
    pending_commitments: Decimal | None
    protection_coverage: Decimal | None
    positions: list[PortfolioPosition]
    completeness: DataQuality


# ── Execution payload ─────────────────────────────────────────────────────────


class OrderRecord(BaseModel):
    model_config = ConfigDict(frozen=True)

    order_id: str
    client_order_id: str | None
    position_id: str | None
    symbol: str
    side: str
    status: str
    requested_qty: Decimal
    filled_qty: Decimal
    fill_price: Decimal | None
    submitted_at: datetime | None
    filled_at: datetime | None
    cost_estimate: Decimal | None

    @field_validator("submitted_at", "filled_at")
    @classmethod
    def tz_aware_optional(cls, v: datetime | None) -> datetime | None:
        if v is None:
            return v
        if v.tzinfo is None:
            raise ValueError("timestamps must be timezone-aware")
        return v.astimezone(UTC)


class ExecutionsPayload(BaseModel):
    model_config = ConfigDict(frozen=True)

    orders: list[OrderRecord]
    completeness: DataQuality


# ── Performance payload ───────────────────────────────────────────────────────


class ClosedTrade(BaseModel):
    model_config = ConfigDict(frozen=True)

    trade_id: str
    symbol: str
    entry_price: Decimal
    exit_price: Decimal
    quantity: Decimal
    gross_pnl: Decimal
    net_pnl: Decimal | None
    costs_known: bool
    entry_time: datetime
    exit_time: datetime

    @field_validator("entry_time", "exit_time")
    @classmethod
    def tz_aware(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError("timestamps must be timezone-aware")
        return v.astimezone(UTC)


class PerformancePayload(BaseModel):
    model_config = ConfigDict(frozen=True)

    closed_trades: list[ClosedTrade]
    realized_gross_pnl: Decimal
    realized_net_pnl: Decimal | None
    unrealized_pnl: Decimal | None
    equity_start: Decimal | None
    equity_end: Decimal | None
    deposits: Decimal
    withdrawals: Decimal
    source_type: SourceType
    completeness: DataQuality


# ── Generic snapshot ──────────────────────────────────────────────────────────


class SourceSnapshot(BaseModel):
    model_config = ConfigDict(frozen=True)

    schema_version: str = SCHEMA_VERSION
    snapshot_id: str
    snapshot_type: SnapshotType
    context: StrategyContext
    source_ref: str
    content_digest: str
    observed_at: datetime
    available_at: datetime
    recorded_at: datetime | None = None
    quality: DataQuality
    payload: Any
    limitations: list[str] = Field(default_factory=list)

    @field_validator("observed_at", "available_at", "recorded_at")
    @classmethod
    def tz_aware_optional(cls, v: datetime | None) -> datetime | None:
        if v is None:
            return v
        if v.tzinfo is None:
            raise ValueError("timestamps must be timezone-aware")
        return v.astimezone(UTC)

    @model_validator(mode="after")
    def available_not_before_observed(self) -> SourceSnapshot:
        if self.available_at < self.observed_at:
            raise ValueError("available_at cannot be before observed_at")
        return self


# ── Intelligence record ───────────────────────────────────────────────────────


class IntelligenceStatus(str, Enum):
    COMPLETE = "COMPLETE"
    INSUFFICIENT_DATA = "INSUFFICIENT_DATA"


class EvidenceEntry(BaseModel):
    model_config = ConfigDict(frozen=True)

    evidence_id: str
    source: str
    source_reference: str
    observed_at: datetime
    available_at: datetime
    description: str
    content_digest: str | None = None

    @field_validator("observed_at", "available_at")
    @classmethod
    def tz_aware(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError("timestamps must be timezone-aware")
        return v.astimezone(UTC)


class IntelligenceRecord(BaseModel):
    model_config = ConfigDict(frozen=True)

    schema_version: str = SCHEMA_VERSION
    intelligence_id: str
    producer_run_id: str
    skill_name: str
    skill_version: str
    model_id: str
    context: StrategyContext
    input_snapshot_ids: list[str]
    as_of: datetime
    valid_until: datetime
    status: IntelligenceStatus
    evidence: list[EvidenceEntry]
    findings: list[dict[str, Any]]
    metrics: dict[str, Any]
    typed_output: Any
    summary: str
    limitations: list[str] = Field(default_factory=list)
    supersedes_id: str | None = None

    @field_validator("as_of", "valid_until")
    @classmethod
    def tz_aware(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError("timestamps must be timezone-aware")
        return v.astimezone(UTC)

    @model_validator(mode="after")
    def validate_expiry(self) -> IntelligenceRecord:
        if self.valid_until <= self.as_of:
            raise ValueError("valid_until must be after as_of")
        for m_key, m_val in self.metrics.items():
            if isinstance(m_val, float) and (m_val != m_val or m_val in (float("inf"), float("-inf"))):
                raise ValueError(f"metric {m_key} has non-finite value")
        return self


# ── Typed intelligence outputs ────────────────────────────────────────────────


class MarketDirection(str, Enum):
    BULLISH = "BULLISH"
    BEARISH = "BEARISH"
    NEUTRAL = "NEUTRAL"
    UNKNOWN = "UNKNOWN"


class MarketStructure(str, Enum):
    TRENDING = "TRENDING"
    RANGING = "RANGING"
    UNKNOWN = "UNKNOWN"


class VolatilityLevel(str, Enum):
    LOW = "LOW"
    NORMAL = "NORMAL"
    HIGH = "HIGH"
    UNKNOWN = "UNKNOWN"


class TailScenario(BaseModel):
    model_config = ConfigDict(frozen=True)

    scenario: str  # e.g. "elevated_tail_risk", "vol_spike_continuation"
    trigger: str  # observable condition that defined this scenario
    prob_estimate: float  # probability estimate — not a forecast, an order-of-magnitude signal
    description: str  # plain-language implication for ORB trading


class MarketRegimeAssessment(BaseModel):
    model_config = ConfigDict(frozen=True)

    direction: MarketDirection
    structure: MarketStructure
    volatility: VolatilityLevel
    methodology_id: str
    methodology_version: str
    observation_window_days: int
    quantitative_features: dict[str, Any]
    evidence_ids: list[str]
    # Tail risk scenarios from VIX and realized vol — populated by deterministic tier,
    # refined by agent tier when macro context elevates specific scenarios.
    tail_scenarios: list[TailScenario] = Field(default_factory=list)
    # Agent-tier synthesis: qualitative implication of this regime for today's ORB session.
    # Empty string when only deterministic Tier 1 record exists.
    orb_implications: str = ""


class CatalystStatus(str, Enum):
    CONFIRMED = "CONFIRMED"
    UNVERIFIED = "UNVERIFIED"
    CONFLICTING = "CONFLICTING"
    NONE_FOUND = "NONE_FOUND"
    UNKNOWN = "UNKNOWN"


class CatalystCategory(str, Enum):
    EARNINGS = "EARNINGS"
    GUIDANCE = "GUIDANCE"
    SEC_FILING = "SEC_FILING"
    REGULATORY = "REGULATORY"
    MACRO = "MACRO"
    INDUSTRY = "INDUSTRY"
    OTHER = "OTHER"


class CatalystItem(BaseModel):
    model_config = ConfigDict(frozen=True)

    symbol: str
    status: CatalystStatus
    category: CatalystCategory | None
    publication_time: datetime | None
    availability_time: datetime | None
    source_reference: str
    factual_summary: str
    evidence_ids: list[str]
    # Agent-tier field: analytical reasoning behind the status/category classification.
    # Not populated by the deterministic tier. Stored as extra JSON alongside factual_summary.
    reasoning: str | None = None


class CatalystAssessment(BaseModel):
    model_config = ConfigDict(frozen=True)

    catalysts: list[CatalystItem]


class RankingEntry(BaseModel):
    model_config = ConfigDict(frozen=True)

    symbol: str
    baseline_rank: int
    contextual_rank: int
    feature_contributions: dict[str, float]
    evidence_ids: list[str]
    # ATR-based projections for position sizing — populated by both deterministic and agent tiers.
    # predicted_return_pct: expected gain if OR breakout follows through (regime + catalyst adjusted).
    # risk_estimate_pct: natural stop distance as % of entry (OR-low or ATR fraction).
    # Downstream consumers (ORB worker) use these for stop placement and Kelly sizing.
    predicted_return_pct: float | None = None
    risk_estimate_pct: float | None = None
    # Gate classification emitted by the deterministic pipeline: top half by
    # contextual_rank = "approved", bottom half = "doubtful" (mirrors alt-backend's
    # ALT_AGI_GATE_THRESHOLD=0.50). Optional so agent-tier rankings may omit it.
    tier: Literal["approved", "doubtful"] | None = None
    # Agent-tier field: qualitative explanation of why a candidate was promoted/demoted.
    # Not populated by the deterministic tier.
    reasoning: str | None = None


class RankingCompleteness(str, Enum):
    COMPLETE = "COMPLETE"
    PARTIAL = "PARTIAL"
    INSUFFICIENT = "INSUFFICIENT"


class CandidateRanking(BaseModel):
    model_config = ConfigDict(frozen=True)

    candidate_snapshot_id: str
    candidate_content_digest: str
    ranking_method_id: str
    ranking_method_version: str
    feature_definition_version: str
    completeness: RankingCompleteness
    rankings: list[RankingEntry]


class PortfolioContext(BaseModel):
    model_config = ConfigDict(frozen=True)

    account_equity: Decimal | None
    strategy_exposure: Decimal | None
    strategy_exposure_pct: Decimal | None
    cash_available: Decimal | None
    pending_commitments: Decimal | None
    position_count: int
    max_concentration_pct: Decimal | None
    sector_weights: dict[str, Decimal]
    completeness: DataQuality


class ProfileRecommendation(BaseModel):
    model_config = ConfigDict(frozen=True)

    profile_id: str
    profile_version: str
    profile_config_digest: str
    applicability_conditions: list[str]
    experiment_result_id: str | None
    evidence_ids: list[str]
    rationale: str


class StrategyProfileRecommendation(ProfileRecommendation):
    pass


class ExecutionProfileRecommendation(ProfileRecommendation):
    pass


# ── Experiment ────────────────────────────────────────────────────────────────


class ThesisChallenge(BaseModel):
    """The challenge a hypothesis must survive before it becomes an experiment.

    Built from the SAME evidence as the hypothesis (``challenge_evidence`` ⊆ the
    experiment's ``supporting_evidence``), so the counter-case cannot cherry-pick.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    devils_advocate: str = Field(min_length=1, max_length=2000)
    challenge_evidence: list[str] = Field(min_length=1, max_length=50)
    pre_mortem: str = Field(min_length=1, max_length=2000)
    prior_evidence: str = Field(min_length=1, max_length=2000)


class ExperimentSpecification(BaseModel):
    model_config = ConfigDict(frozen=True)

    experiment_id: str
    hypothesis: str
    baseline_strategy_id: str
    baseline_strategy_version: str
    baseline_config_digest: str
    observed_problem: str
    supporting_evidence: list[str]
    proposed_change: str
    expected_mechanism: str
    required_datasets: list[str]
    evaluation_metrics: list[str]
    evaluation_periods: list[str]
    transaction_cost_assumptions: str
    acceptance_criteria: list[str]
    out_of_sample_methodology: str
    created_at: datetime
    # Observable conditions under which the hypothesis is considered refuted
    # (pre-registered, like acceptance_criteria). Required for agent proposals.
    invalidation_conditions: list[str] = Field(default_factory=list, max_length=20)
    thesis_challenge: ThesisChallenge | None = None
    # Experiment loop: a backtestable change = 1–3 overrides of the runner's parameter
    # catalog. Absent → free-text proposal (stored NOT_RUNNABLE).
    variant: ExperimentVariant | None = None
    # Server-stamped at creation (never accepted from a client); immutable.
    evaluation_plan: EvaluationPlan | None = None

    @field_validator("created_at")
    @classmethod
    def tz_aware(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError("created_at must be timezone-aware")
        return v.astimezone(UTC)


class ExperimentResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    result_id: str
    experiment_id: str
    source_type: SourceType
    baseline_metrics: dict[str, Any]
    variant_metrics: dict[str, Any]
    comparison: dict[str, Any]
    limitations: list[str]
    acceptance_met: bool | None
    recorded_at: datetime
    # Experiment-loop backtest results (runner-result): per-arm metrics for the full
    # window, in-sample and out-of-sample, and the verdict alt-agi computed from them.
    phase: ExperimentPhase | None = None
    window: EvaluationWindow | None = None
    arms: StoredBacktestArms | None = None
    # sha256 of both arms' per-day series the paired test ran on, and their day count.
    daily_digest: str | None = None
    daily_days: int | None = None
    evaluation: ExperimentEvaluation | None = None
    engine_ref: str | None = None
    engine_ref_clean: bool | None = None
    engine_digest: str | None = None
    baseline_digest: str | None = None
    catalog_version: str | None = None
    baseline_config_hash: str | None = None
    variant_config_hash: str | None = None
    runtime_seconds: float | None = None
    label: str | None = None
    # Engine fidelity at claim time partial, engine_ref not a clean sha, engine_digest
    # missing, or a replication that ran another engine_digest / baseline → provisional (never PROMOTABLE); reasons listed.
    provisional: bool | None = None
    provisional_reasons: list[str] | None = None
    fidelity: dict[str, Any] | None = None
    # v1.5/v1.6 robustness corners (ambiguity modes / fidelity bracket corners): per-corner
    # arms summaries, evaluations, verdicts and daily digests; ``evaluation.verdict`` is the
    # combined verdict (IMPROVED / WORSE / NO_EFFECT only when every corner agrees). Null →
    # provisional ("ambiguity robustness unavailable").
    mode_arms: dict[str, StoredBacktestArms] | None = None
    mode_evaluations: dict[str, ExperimentEvaluation] | None = None
    mode_verdicts: dict[str, ExperimentVerdict] | None = None
    mode_daily_digests: dict[str, str] | None = None
    # v1.7 forward phase: the runner's optional live paper-trade cross-check (informational).
    live_trades: dict[str, Any] | None = None

    @field_validator("recorded_at")
    @classmethod
    def tz_aware(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError("recorded_at must be timezone-aware")
        return v.astimezone(UTC)


# ── Pre-market scan result ────────────────────────────────────────────────────


class PremktCandidate(BaseModel):
    model_config = ConfigDict(frozen=True)

    symbol: str
    gap_pct: float | None = None
    relative_volume: float | None = None
    close: float | None = None
    atr: float | None = None
    market_cap: float | None = None
    avg_volume_10d: int | None = None
    premarket_change_pct: float | None = None
    rank: int
    static_eligible: bool


class PremktScanResult(BaseModel):
    """Typed output for pre-market gap scanner — published before 09:28 ET."""

    model_config = ConfigDict(frozen=True)

    session_date: str  # YYYY-MM-DD ET
    scan_time: str  # ISO-8601 UTC
    candidates: list[PremktCandidate]
    total_scanned: int


# ── Performance evaluation ────────────────────────────────────────────────────


class PerformanceEvaluation(BaseModel):
    """Typed output for performance-evaluation skill — computed from closed trades."""

    model_config = ConfigDict(frozen=True)

    # Always present
    trade_count: int
    win_count: int
    loss_count: int
    breakeven_count: int
    all_costs_known: bool
    gross_realized_pnl: str | None = None  # Decimal serialized as string
    net_realized_pnl: str | None = None
    # Rate metrics (null when trade_count=0)
    win_rate: str | None = None
    expectancy_gross: str | None = None
    profit_factor: str | None = None
    avg_win_gross: str | None = None
    avg_loss_gross: str | None = None
    # Risk metrics (null when insufficient data)
    max_drawdown: str | None = None
    modified_dietz_return: str | None = None
    sortino_ratio: str | None = None
    historical_var_95: str | None = None
    calmar_ratio: str | None = None
    information_ratio: str | None = None
    # Methodology
    evaluation_period_sessions: int | None = None
    methodology_id: str = "performance-evaluation-v1"
    evidence_ids: list[str] = Field(default_factory=list)


# ── Execution analysis ────────────────────────────────────────────────────────


class ExecutionOutcome(str, Enum):
    FILLED = "FILLED"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    REJECTED = "REJECTED"
    CANCELLED = "CANCELLED"
    OPEN = "OPEN"  # submitted, no terminal status yet
    UNKNOWN = "UNKNOWN"


class ExecutionOrderMetrics(BaseModel):
    """Per-order execution quality row (POST /v1/analytics/execution ``orders[]``)."""

    model_config = ConfigDict(frozen=True)

    order_id: str | None = None
    symbol: str
    side: str
    outcome: ExecutionOutcome
    requested_qty: Decimal | None = None
    filled_qty: Decimal | None = None  # broker cumulative quantity, never summed increments
    fill_ratio: Decimal | None = None  # null when requested_qty is 0/unknown
    reference_price: Decimal | None = None
    fill_price: Decimal | None = None
    slippage_bps: Decimal | None = None  # positive = adverse; null without a reference price
    latency_seconds: Decimal | None = None  # submitted_at → filled_at; null if either missing

    @field_validator("outcome", mode="before")
    @classmethod
    def upper_outcome(cls, v: Any) -> Any:
        return v.upper() if isinstance(v, str) else v


class ExecutionAnalysis(BaseModel):
    """Typed output of the execution-analysis skill.

    Field names match POST /v1/analytics/execution so a producer can pass the
    analytics response through and add ``evidence_ids``. Decimal values may be sent
    as strings (the analytics endpoint serializes Decimals as strings).
    """

    model_config = ConfigDict(frozen=True)

    session_date: str | None = None  # YYYY-MM-DD ET
    total_orders: int
    filled: int = 0
    partially_filled: int = 0
    rejected: int = 0
    cancelled: int = 0
    fill_ratio_mean: Decimal | None = None
    no_fill_rate: Decimal | None = None
    avg_adverse_slippage_bps: Decimal | None = None
    max_adverse_slippage_bps: Decimal | None = None
    mean_latency_seconds: Decimal | None = None
    max_latency_seconds: Decimal | None = None
    market_impact_estimate_bps: Decimal | None = None
    no_trade: bool = False  # True when no orders were submitted
    orders: list[ExecutionOrderMetrics] = Field(default_factory=list)
    methodology_id: str = "execution-analysis-v1"
    evidence_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def counts_consistent(self) -> ExecutionAnalysis:
        if self.total_orders < 0:
            raise ValueError("total_orders must be >= 0")
        classified = self.filled + self.partially_filled + self.rejected + self.cancelled
        if classified > self.total_orders:
            raise ValueError("filled+partially_filled+rejected+cancelled exceeds total_orders")
        if self.orders and len(self.orders) != self.total_orders:
            raise ValueError("orders[] length must equal total_orders when provided")
        return self


# ── Trade signal — actionable output for execution engines ────────────────────


class SignalDirection(str, Enum):
    LONG = "LONG"
    SHORT = "SHORT"
    FLAT = "FLAT"


class TradeSignal(BaseModel):
    """Actionable signal for a strategy engine — entry, stop, target, sizing cap.

    Published after opportunity-ranking when intelligence justifies an entry.
    Execution engines consume this directly; no interpretation of CandidateRanking needed.
    """

    model_config = ConfigDict(frozen=True)

    symbol: str
    direction: SignalDirection
    # Prices are strings (Decimal-serialized) so JSON stays portable across languages
    entry_price: str | None = None  # limit/market reference price
    stop_loss: str | None = None  # hard stop price
    target_price: str | None = None  # first profit target
    max_size_fraction: str | None = None  # max fraction of account equity (e.g. "0.05")
    signal_expires_at: datetime | None = None
    candidate_snapshot_id: str | None = None
    ranking_intelligence_id: str | None = None
    rationale: str = ""
    methodology_id: str = "trade-signal-v1"
    evidence_ids: list[str] = Field(default_factory=list)

    @field_validator("signal_expires_at", mode="before")
    @classmethod
    def tz_aware_optional(cls, v: datetime | None) -> datetime | None:
        if v is None:
            return v
        if isinstance(v, str):
            v = datetime.fromisoformat(v.replace("Z", "+00:00"))
        if v.tzinfo is None:
            raise ValueError("signal_expires_at must be timezone-aware")
        return v.astimezone(UTC)


class PositionSizeRecommendation(BaseModel):
    """Position sizing output — Kelly-fraction-limited allocation per symbol.

    Published by the opportunity-ranking or position-sizing skill alongside a TradeSignal.
    Execution engines use max_shares/max_notional directly; no sizing logic in the engine.
    """

    model_config = ConfigDict(frozen=True)

    symbol: str
    account_equity: str  # Decimal string
    risk_per_trade_pct: str  # e.g. "0.01" = 1% risk per trade
    atr: str  # Average True Range used for stop distance
    stop_distance: str  # entry_price - stop_loss
    max_shares: int | None = None  # shares (integer positions)
    max_notional: str | None = None  # Decimal string — dollar amount
    kelly_fraction: str | None = None  # raw Kelly fraction before cap
    methodology_id: str = "position-size-v1"
    evidence_ids: list[str] = Field(default_factory=list)


# ── Event calendar & eligibility (premarket, PUBLIC_OBSERVATION) ─────────────


def _aware_utc(v: datetime | None) -> datetime | None:
    if v is not None and v.tzinfo is None:
        raise ValueError("timestamps must be timezone-aware")
    return None if v is None else v.astimezone(UTC)


class EventImportance(str, Enum):
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


class MarketEventType(str, Enum):
    FOMC_DECISION = "FOMC_DECISION"
    FOMC_MINUTES = "FOMC_MINUTES"
    FOMC_PRESS_CONFERENCE = "FOMC_PRESS_CONFERENCE"
    CPI = "CPI"
    PPI = "PPI"
    EMPLOYMENT_SITUATION = "EMPLOYMENT_SITUATION"
    RETAIL_SALES = "RETAIL_SALES"
    GDP = "GDP"
    PCE = "PCE"
    MONTHLY_OPEX = "MONTHLY_OPEX"
    QUARTERLY_OPEX = "QUARTERLY_OPEX"  # triple witching (Mar/Jun/Sep/Dec)
    INDEX_REBALANCE = "INDEX_REBALANCE"  # S&P 500 / Nasdaq-100 quarterly, effective after close
    EARLY_CLOSE = "EARLY_CLOSE"


class EarningsTiming(str, Enum):
    BMO = "BMO"  # before market open
    AMC = "AMC"  # after market close
    DURING_MARKET = "DURING_MARKET"
    UNKNOWN = "UNKNOWN"


class EventSourceStatus(BaseModel):
    """Per-source fetch outcome — makes gaps in the calendar explicit."""

    model_config = ConfigDict(frozen=True)

    name: str
    url: str | None = None
    available: bool
    retrieved_at: datetime | None = None
    error: str | None = None

    _tz = field_validator("retrieved_at")(classmethod(lambda cls, v: _aware_utc(v)))


class MarketEvent(BaseModel):
    """A market-wide scheduled event on the session date (times in ET)."""

    model_config = ConfigDict(frozen=True)

    event_id: str
    event_type: MarketEventType
    title: str
    scheduled_at: datetime | None = None  # UTC instant; None for all-day items
    time_et: str | None = None  # "08:30" ET, None for all-day items
    importance: EventImportance
    during_regular_session: bool  # inside 09:30–close on the session date
    source: str
    source_url: str | None = None
    retrieved_at: datetime  # point-in-time: when the source was read

    _tz = field_validator("scheduled_at", "retrieved_at")(classmethod(lambda cls, v: _aware_utc(v)))


class SymbolEarningsEvent(BaseModel):
    """An earnings report relevant to the session for one scan symbol."""

    model_config = ConfigDict(frozen=True)

    symbol: str
    report_date: str  # YYYY-MM-DD ET
    timing: EarningsTiming
    # True when the report moves today's open: BMO today, or AMC on the previous
    # trading day. AMC today reports after the ORB worker is flat.
    affects_session_open: bool
    fiscal_quarter: str | None = None
    eps_forecast: str | None = None
    source: str
    source_url: str | None = None
    retrieved_at: datetime

    _tz = field_validator("retrieved_at")(classmethod(lambda cls, v: _aware_utc(v)))


class OddsOutcome(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    price: float = Field(ge=0.0, le=1.0)  # implied probability at retrieved_at


class EventOdds(BaseModel):
    """Prediction-market odds for a scheduled macro event — LOG-ONLY.

    Point-in-time snapshot of a FIXED, configured Polymarket market taken at
    ``retrieved_at`` (the source keeps no queryable history). No decision reads it.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    event_type: MarketEventType
    market_slug: str
    market_id: str | None = None
    question: str
    outcomes: list[OddsOutcome] = Field(min_length=1)
    closed: bool | None = None
    end_date: str | None = None
    volume: float | None = None
    source: str
    source_url: str
    retrieved_at: datetime
    log_only: Literal[True] = True

    _tz = field_validator("retrieved_at")(classmethod(lambda cls, v: _aware_utc(v)))


class EventCalendar(BaseModel):
    """Typed output — event/calendar risk for one ET session date (premarket)."""

    model_config = ConfigDict(frozen=True)

    session_date: str  # YYYY-MM-DD ET
    generated_at: datetime
    is_trading_day: bool
    is_early_close: bool
    session_close_et: str | None  # "16:00", "13:00", None on non-trading days
    market_events: list[MarketEvent]
    earnings: list[SymbolEarningsEvent]
    symbols_checked: list[str]
    high_importance_in_session: bool  # any HIGH event during regular hours
    high_importance_premarket: bool  # any HIGH event 04:00–09:30 ET (e.g. 08:30 CPI)
    sources: list[EventSourceStatus]
    methodology_id: str = "event-calendar-v1"
    # LOG-ONLY prediction-market odds (Polymarket) for today's FOMC decision / CPI release,
    # when configured. Not used by any decision until enough history exists to evaluate.
    event_odds: list[EventOdds] = Field(default_factory=list)

    _tz = field_validator("generated_at")(classmethod(lambda cls, v: _aware_utc(v)))


class HaltStatus(str, Enum):
    HALTED = "HALTED"
    RESUMED_TODAY = "RESUMED_TODAY"
    NOT_HALTED = "NOT_HALTED"
    UNKNOWN = "UNKNOWN"


class LiquidityTier(str, Enum):
    TIER_1 = "TIER_1"  # avg dollar volume >= $500M
    TIER_2 = "TIER_2"  # >= $100M
    TIER_3 = "TIER_3"  # >= $20M
    ILLIQUID = "ILLIQUID"  # < $20M
    UNKNOWN = "UNKNOWN"


class CorporateActionType(str, Enum):
    SPLIT = "SPLIT"
    REVERSE_SPLIT = "REVERSE_SPLIT"
    STOCK_DIVIDEND = "STOCK_DIVIDEND"
    DIVIDEND = "DIVIDEND"


class CorporateAction(BaseModel):
    model_config = ConfigDict(frozen=True)

    action_type: CorporateActionType
    ex_date: str  # YYYY-MM-DD
    ratio: str | None = None
    value: float | None = None
    sessions_from_session_date: int | None = None  # signed trading-day distance
    source: str
    retrieved_at: datetime

    _tz = field_validator("retrieved_at")(classmethod(lambda cls, v: _aware_utc(v)))


class SymbolEligibility(BaseModel):
    model_config = ConfigDict(frozen=True)

    symbol: str
    eligible: bool
    reasons: list[str]  # machine-readable codes, e.g. HALTED, SPLIT_WITHIN_2_SESSIONS
    halt_status: HaltStatus
    halt_reason_code: str | None = None
    halted_at: datetime | None = None
    resumption_trade_at: datetime | None = None
    corporate_actions: list[CorporateAction] = Field(default_factory=list)
    split_within_2_sessions: bool = False
    liquidity_tier: LiquidityTier
    avg_dollar_volume: float | None = None
    price: float | None = None
    data_complete: bool

    _tz = field_validator("halted_at", "resumption_trade_at")(classmethod(lambda cls, v: _aware_utc(v)))


class EligibilityAssessment(BaseModel):
    """Typed output — per-symbol tradability for the premarket scan universe.

    Log-only for the ORB worker until it adopts the contract (see AGENTS.md).
    """

    model_config = ConfigDict(frozen=True)

    session_date: str
    generated_at: datetime
    scan_intelligence_id: str | None = None
    symbols: list[SymbolEligibility]
    eligible_count: int
    ineligible_count: int
    sources: list[EventSourceStatus]
    policy_version: str = "eligibility-v1"

    _tz = field_validator("generated_at")(classmethod(lambda cls, v: _aware_utc(v)))


# ── Consumption and feedback ──────────────────────────────────────────────────


class ConsumptionResult(str, Enum):
    APPLIED = "APPLIED"
    SHADOW_ONLY = "SHADOW_ONLY"
    IGNORED = "IGNORED"
    FALLBACK = "FALLBACK"


class IntelligenceConsumptionEvent(BaseModel):
    """Generated by the backend consumer; not fabricated by the agent."""

    model_config = ConfigDict(frozen=True)

    decision_id: str
    candidate_snapshot_id: str
    intelligence_ids_considered: list[str]
    intelligence_ids_applied: list[str]
    policy_id: str
    policy_version: str
    decision_timestamp: datetime
    baseline_decision: dict[str, Any]
    evaluated_intelligence_decision: dict[str, Any] | None
    actual_decision: dict[str, Any]
    consumption_result: ConsumptionResult
    reason_code: str


class TradeOutcomeFeedback(BaseModel):
    """Links actual trading outcomes to intelligence decisions."""

    model_config = ConfigDict(frozen=True)

    feedback_id: str
    decision_id: str
    signal_id: str | None
    position_id: str | None
    intelligence_consumption_event_id: str | None
    execution_order_ids: list[str]
    actual_entry_price: Decimal | None
    actual_exit_price: Decimal | None
    actual_quantity: Decimal | None
    gross_pnl: Decimal | None
    net_pnl: Decimal | None
    costs_known: bool
    outcome_completeness: DataQuality


# ── Utility ───────────────────────────────────────────────────────────────────


def content_digest(obj: Any) -> str:
    """SHA-256 hex digest of JSON-serialized object (sort_keys, default=str)."""
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str, ensure_ascii=True).encode()).hexdigest()
