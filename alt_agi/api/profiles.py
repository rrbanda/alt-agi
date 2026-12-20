"""Read persona profiles.

A profile says who a strategy_id is. It does not accept an order. The opening-range
chain runs only for the seeded ALT-ORB-01 profile.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from alt_agi.api.auth import require_token
from alt_agi.contracts.errors import NotFound
from alt_agi.services.profiles import get_profile, list_profiles
from alt_agi.services.principals import Principal

router = APIRouter(prefix="/v1/profiles", tags=["profiles"])

_MAX_STRATEGY_ID = 64  # PersonaProfile.strategy_id max length


@router.get("")
async def list_persona_profiles(_principal: Principal = Depends(require_token)) -> dict:
    """Personas stored for this deployment. ALT-ORB-01 is always present after connect."""
    profiles = await list_profiles()
    return {"profiles": [profile.model_dump(mode="json") for profile in profiles], "count": len(profiles)}


@router.get("/{strategy_id}")
async def get_persona_profile(
    strategy_id: str,
    _principal: Principal = Depends(require_token),
) -> dict:
    """The persona for one strategy_id. Unknown ids are 404. This read changes nothing."""
    if not strategy_id or len(strategy_id) > _MAX_STRATEGY_ID:
        raise NotFound(detail=f"No persona profile for strategy_id {strategy_id!r}")
    profile = await get_profile(strategy_id)
    if profile is None:
        raise NotFound(detail=f"No persona profile for strategy_id {strategy_id!r}")
    return profile.model_dump(mode="json")
