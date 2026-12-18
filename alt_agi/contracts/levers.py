"""AI lever registry report — ``GET /v1/analytics/levers`` (schema v1).

Produced by ``alt_agi.analytics.lever_value.evaluate`` (deterministic, no LLM).
See docs/reference/api/analytics.md.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from alt_agi.contracts.intel_gate import GateBootstrap, GateWindow

LeverVerdict = Literal["COLLECTING", "HELPS", "HURTS", "NO_DETECTABLE_EFFECT", "NOT_MEASURABLE"]


class _M(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class LeverConfigEcho(_M):
    min_sessions: int
    min_applied_trades: int
    min_nonzero_sessions: int = 10
    bootstrap_resamples: int
    confidence: float
    seed: int


class LeverValue(_M):
    verdict: LeverVerdict
    reason: str
    evaluable_sessions: int
    applied_trades: int
    sessions_helped: int
    sessions_hurt: int
    significance: GateBootstrap | None


class Lever(_M):
    lever_id: str
    source: Literal["alt-agi", "rule", "unknown"]
    kind: Literal["size", "skip"]
    order: int
    bound: str
    description: str
    observed_mode: str  # active | off | shadow | never_seen
    last_seen_session: str | None
    n_trades: int
    n_applied_trades: int
    shares_removed: int
    n_blocked_entries: int = 0     # entries this lever took below the minimum size (SIGNALS)
    n_skipped_signals: int = 0     # breakouts this skip lever vetoed (SIGNALS)
    total_effect: float | None
    value_source: Literal["realized", "replay", "none"] = "realized"   # replay = BAR_MODELED counterfactual
    value: LeverValue


class LeverTrade(_M):
    environment: str
    session_date: str
    symbol: str
    lever_id: str
    mode: str
    applied: bool
    qty_before: int
    qty_after: int
    factor: str | None
    traded_quantity: int
    gross_pnl: float | None
    lever_effect: float | None


class LeverDataAvailability(_M):
    signal_sessions: int = 0
    trades_total: int
    trades_with_lever_effects: int
    complete_sessions: int
    sessions: int
    skipped_trade_rows: list[str]


class LeverRegistry(_M):
    method_version: str
    environment: str | None
    strategy_id: str | None
    window: GateWindow
    config: LeverConfigEcho
    levers: list[Lever]
    trades: list[LeverTrade]
    data_availability: LeverDataAvailability
    missing: list[str]
    definitions: dict[str, str]
    caveats: list[str]
    trades_omitted: int | None = None
