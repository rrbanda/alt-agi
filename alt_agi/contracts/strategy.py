"""Strategies: what alt-agi offers, at which stage of its life, and how it is executed.

A strategy is an implementation alt-backend runs (``executed_by="alt-backend"``, autonomous)
or a written approach a person follows themselves (``mode="manual"``). Its **stage** says how
much evidence it has earned: research → backtest → paper → live (or retired). Nothing here
trades; the tear sheet (``services.strategies``) assembles the evidence alt-agi already holds.

The registry is code (reviewed), never user data: a strategy that can be traded autonomously
must exist in alt-backend, so an entry here mirrors it (later: alt-backend's strategy registry
contract). Plain-language fields are written for someone with no trading background.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

StrategyStage = Literal["research", "backtest", "paper", "live", "retired"]
ExecutionMode = Literal["autonomous", "manual"]

STAGE_MEANING: dict[str, str] = {
    "research": "An idea with a written hypothesis; not tested yet.",
    "backtest": "Tested on historical data only; no forward record yet.",
    "paper": "Trading on a paper (simulated-money) account to build a forward record.",
    "live": "Trading real money after the person decided its paper record met their own criteria.",
    "retired": "No longer run; kept for its record.",
}


class StrategyEntry(BaseModel):
    """One strategy on the shelf."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    strategy_id: str = Field(pattern=r"^[A-Za-z0-9._:-]{1,64}$")
    name: str = Field(min_length=1, max_length=120)
    stage: StrategyStage
    mode: ExecutionMode
    executed_by: Literal["alt-backend", "person"]
    # Plain language, for someone with no trading background.
    summary: str = Field(min_length=1, max_length=400)
    how_it_works: tuple[str, ...] = Field(min_length=1, max_length=12)
    what_it_trades: str
    holding_period: str
    time_needed: str
    risks: tuple[str, ...] = Field(min_length=1, max_length=10)
    # An honest base rate for the style, with its source (shown once, not moralising).
    base_rate: str
    # The experiment catalog (parameters, bounds, data window, engine fidelity) applies when true.
    uses_experiment_catalog: bool = False


ORB = StrategyEntry(
    strategy_id="ALT-ORB-01",
    name="Opening-range breakout (ALT-ORB-01)",
    stage="paper",
    mode="autonomous",
    executed_by="alt-backend",
    summary=(
        "A rules-based day-trading strategy for US stocks: after the market opens it watches a short "
        "list of stocks that are moving with unusual volume, buys one when its price breaks above the "
        "range it traded in during the first minutes, and closes every position before the market "
        "closes, so nothing is held overnight."
    ),
    how_it_works=(
        "Before the open, alt-agi scans for stocks gapping on unusual volume and checks them for trading "
        "halts, stock splits, liquidity and upcoming events.",
        "alt-agi ranks the candidates (approved / doubtful) from public facts — this ranking is what the "
        "trading worker reads; if it is missing the worker trades its plain rules (fail-open).",
        "After the opening range forms, alt-backend's worker enters a long position when price breaks "
        "above it, with a protective stop below.",
        "Doubtful candidates are traded at half size; everything is closed by the end of the session.",
        "Every trade, skip and outcome is recorded and explained after the close.",
    ),
    what_it_trades="US-listed stocks, long only, during the regular session.",
    holding_period="Minutes to hours; always flat by the close (no overnight positions).",
    time_needed="None day to day: it runs autonomously; you read the daily review if you want to.",
    risks=(
        "Intraday results depend heavily on fills and costs; a backtest can overstate them.",
        "Breakout strategies have long losing streaks; drawdowns are normal and can last weeks.",
        "News and halts can move a stock past the stop.",
        "The backtest engine does not model every live rule — see the fidelity gaps.",
    ),
    base_rate=(
        "Most individual day traders lose money — 97% of persistent day traders in a large study of "
        "Brazilian futures traders (Chague, De-Losso & Giovannetti, 2020). A systematic, tested strategy "
        "is not discretionary day trading, but only a forward record shows whether its edge is real."
    ),
    uses_experiment_catalog=True,
)

STRATEGIES: dict[str, StrategyEntry] = {s.strategy_id: s for s in (ORB,)}


class LiveCriteria(BaseModel):
    """The person's own bar for trading a strategy with real money, checked against its record.

    Every field is optional except the forward minimum: a criterion left unset is not checked.
    Meeting them all is a fact on the readiness card, never an instruction — the person decides.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    min_forward_sessions: int = Field(ge=1, le=2000)
    min_forward_trades: int | None = Field(default=None, ge=1, le=100000)
    min_expectancy_gross: float | None = Field(default=None, description="gross P&L per trade on the forward record")
    max_drawdown_gross: float | None = Field(
        default=None, gt=0, description="worst peak-to-trough gross P&L, as a positive amount"
    )
    min_win_rate: float | None = Field(default=None, ge=0, le=1)
    require_replication: bool = True
    require_fidelity_matched: bool = False
    note: str | None = Field(default=None, max_length=500)
