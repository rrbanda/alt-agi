"""The onboarding menu: the same approaches, questions and notice for everyone (read scope)."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from alt_agi.api.auth import require_token
from alt_agi.contracts.approach_menu import NOTICE, QUESTIONS, approaches
from alt_agi.services.principals import Principal

router = APIRouter(prefix="/v1/onboarding", tags=["persons"])


@router.get("")
async def get_onboarding(_principal: Principal = Depends(require_token)) -> dict:
    """What alt-agi does and never does, the interview questions, and every approach — in a fixed
    order, never ranked or filtered for a person. A pot is created from the person's own answers
    (POST /v1/persons/me/changes/pot)."""
    return {
        "notice": NOTICE,
        "questions": [q.model_dump() for q in QUESTIONS],
        "approaches": [a.model_dump() for a in approaches()],
    }
