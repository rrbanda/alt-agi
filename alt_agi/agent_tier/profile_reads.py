"""Advise-profile runs read their own strategy.

A systematic-day-trader run is unchanged. An advise profile cannot pass another
strategy_id and receive that profile's rankings, levers or vetoes as its own records.
The investment advisor may also name an investor profile linked on a stored household.
Market-wide public records (strategy ``__market__``) stay readable.
"""

from __future__ import annotations

from alt_agi.agent_tier.scope import CALLER, AgentToolRefused
from alt_agi.contracts.core import MARKET_WIDE_STRATEGY_ID
from alt_agi.contracts.profile import ADV_STRATEGY_ID
from alt_agi.services.agent_runs import ActiveRun
from alt_agi.services.profiles import get_profile


async def _advise_run() -> ActiveRun | None:
    from alt_agi.agent_tier.service import ledger_run_for  # noqa: PLC0415

    run = ledger_run_for(CALLER.get())
    if run is None:
        return None
    profile = await get_profile(run.strategy_id)
    if profile is None or profile.decision_right != "advise":
        return None
    return run


async def _allowed(run: ActiveRun) -> set[str]:
    allowed = {run.strategy_id}
    if run.strategy_id == ADV_STRATEGY_ID:
        from alt_agi.services.household import linked_investor_ids  # noqa: PLC0415

        allowed |= await linked_investor_ids(run.environment)
    return allowed


def _refuse(own: str, other: str | None) -> None:
    msg = (
        f"This profile is {own}. A read of {other or 'another strategy'} is outside it. "
        "Rankings, levers and vetoes stay with the systematic day trader."
    )
    raise AgentToolRefused(msg)


async def bound_strategy(requested: str | None) -> str | None:
    """The strategy_id a list read may use. Advise runs stay inside their allow set."""
    run = await _advise_run()
    if run is None:
        return requested
    if requested in (None, run.strategy_id):
        return run.strategy_id
    if requested not in await _allowed(run):
        _refuse(run.strategy_id, requested)
    return requested


async def refuse_foreign_strategy(strategy_id: str | None) -> None:
    """Refuse a fetched record that belongs to another profile."""
    run = await _advise_run()
    if run is None or strategy_id in (run.strategy_id, MARKET_WIDE_STRATEGY_ID):
        return
    if strategy_id not in await _allowed(run):
        _refuse(run.strategy_id, strategy_id)
