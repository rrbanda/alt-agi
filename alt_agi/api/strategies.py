"""The strategy shelf and tear sheets: which strategies exist, at what stage, and their evidence.

Read scope. A tear sheet's forward record is account data: the requested environment (default
paper) is enforced against the token's environments, like every account-scoped read.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import Field

from alt_agi.api.auth import enforce_environment, require_token
from alt_agi.api.profiles import require_person_writer
from alt_agi.contracts.errors import ValidationFailed
from alt_agi.services.principals import Principal
from alt_agi.contracts.strategy import LiveCriteria
from alt_agi.services.strategies import set_live_criteria, shelf, tear_sheet

router = APIRouter(prefix="/v1/strategies", tags=["strategies"])

StrategyPath = Annotated[str, Field(pattern=r"^[A-Za-z0-9._:-]{1,64}$")]


@router.get("")
async def list_strategies(_principal: Principal = Depends(require_token)) -> dict:
    """Every strategy on the shelf with its stage (research → backtest → paper → live) and a plain summary."""
    items = shelf()
    return {"strategies": items, "count": len(items)}


@router.get("/{strategy_id}")
async def get_strategy_tear_sheet(
    strategy_id: StrategyPath,
    environment: str = Query("paper", description="paper | live: whose forward record to read"),
    _principal: Principal = Depends(require_token),
) -> dict:
    """The strategy's tear sheet: configuration, backtest (in / out of sample, replication), forward
    record, the AI layer's measured value, the improvement loop, and what evidence is still missing.
    Every section cites its records. Information, not a recommendation."""
    if environment not in ("paper", "live"):
        raise ValidationFailed(detail="environment must be paper or live")
    enforce_environment(_principal, environment)
    return await tear_sheet(strategy_id, environment)


@router.put("/{strategy_id}/live-criteria")
async def put_live_criteria(
    strategy_id: StrategyPath, body: LiveCriteria, _principal: Principal = Depends(require_token)
) -> dict:
    """Set the person's own paper -> live criteria for this strategy (a UI principal or an admin,
    never an agent). The tear sheet's ``readiness`` section checks them against the record."""
    require_person_writer(_principal)
    created = await set_live_criteria(strategy_id, body, _principal.name)
    return {"created": created, "strategy_id": strategy_id, "criteria": body.model_dump(mode="json")}
