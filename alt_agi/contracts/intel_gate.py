"""Intelligence-gate value report — ``GET /v1/analytics/intelligence-gate`` (schema v1).

Produced by ``alt_agi.analytics.intel_gate_value.evaluate`` (deterministic, no LLM).
See docs/reference/api/analytics.md for the definitions and caveats.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

GateVerdict = Literal["COLLECTING", "HELPS", "HURTS", "NO_DETECTABLE_EFFECT"]
Tier = Literal["approved", "doubtful", "unranked", "unknown"]


class _M(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class GateWindow(_M):
    start: str | None
    end: str | None
    first_session: str | None
    last_session: str | None


class GateConfigEcho(_M):
    min_sessions: int
    min_gated_trades: int
    min_doubtful_trades: int = 30
    min_nonzero_sessions: int = 10
    bootstrap_resamples: int
    confidence: float
    seed: int
    doubtful_factor: float
    allow_rule_derived: bool
    doubtful_sizing_applied: bool


class GateBootstrap(_M):
    method: str
    n: int
    resamples: int
    confidence: float
    seed: int
    mean: float | None
    ci_low: float | None
    ci_high: float | None


class GateVerdictBlock(_M):
    verdict: GateVerdict
    reason: str
    evaluable_sessions: int
    gated_trades: int
    doubtful_trades: int = 0      # the only trades the gate can change (approved effect is 0)
    nonzero_sessions: int = 0     # complete sessions whose gate effect is not 0
    sessions_helped: int
    sessions_hurt: int
    sessions_neutral: int
    significance: GateBootstrap


class TierStats(_M):
    n_trades: int
    total_pnl: float | None
    mean_pnl: float | None
    wins: int
    win_rate: float | None


class GateEffectTotals(_M):
    n_evaluable_trades: int
    n_gated_trades: int
    n_size_changed_trades: int
    n_not_evaluable_trades: int
    total_pnl_with_gate: float | None
    total_pnl_without_gate: float | None
    total_gate_effect: float | None
    counterfactual_sources: dict[str, int]


class EnvironmentSplit(_M):
    per_tier: dict[Tier, TierStats]
    gate_effect: GateEffectTotals
    n_sessions: int


class GateSession(_M):
    environment: str
    session_date: str
    n_trades: int
    n_evaluable_trades: int
    complete: bool
    n_gated_trades: int
    actual_pnl: float | None
    gate_effect: float | None


class GateTrade(_M):
    environment: str
    session_date: str
    symbol: str
    tier: Tier
    tier_source: Literal["decision", "ranking", "none"]
    quantity: int
    gross_pnl: float | None
    qty_with_gate: int | None
    qty_without_gate: int | None
    counterfactual_source: Literal["recorded", "rule_derived", "not_applicable", "missing"]
    traded_arm: Literal["with_gate", "without_gate", "same"] | None
    pnl_with_gate: float | None
    pnl_without_gate: float | None
    gate_effect: float | None
    evaluable: bool
    note: str | None


class GateDataAvailability(_M):
    trade_outcome_sessions: int
    decision_sessions: int
    ranking_sessions: int
    trades_total: int
    trades_tier_from_decision: int
    trades_tier_from_ranking: int
    trades_tier_unknown: int
    decisions_without_outcome: int
    gate_rejections_counted: int
    skipped_trade_rows: list[str]


class IntelligenceGateValue(_M):
    """Does the AI intelligence gate improve results versus trading without it?"""
    method_version: str
    environment: str | None
    strategy_id: str | None
    window: GateWindow
    config: GateConfigEcho
    verdict: GateVerdictBlock
    per_tier: dict[Tier, TierStats]
    gate_effect: GateEffectTotals
    by_environment: dict[str, EnvironmentSplit]
    sessions: list[GateSession]
    trades: list[GateTrade]
    data_availability: GateDataAvailability
    missing: list[str]
    definitions: dict[str, str]
    caveats: list[str]
