"""Operational endpoints — GET /v1/ops/freshness."""
from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query

from alt_agi.api.auth import require_token
from alt_agi.ops.freshness import compute_freshness
from alt_agi.storage.duckdb_database import get_duck

router = APIRouter(prefix="/v1/ops", tags=["ops"])


@router.get("/freshness")
async def freshness(
    session_date: str | None = Query(None, description="YYYY-MM-DD ET; default = today's ET session"),
    _auth=Depends(require_token),
) -> dict:
    """Which expected premarket records exist for the session and whether they met their deadlines.

    Deadlines (ET): premarket regime 08:55, event calendar 09:00, premarket scan and
    late re-scan 09:28, eligibility 09:28, ranking within 5 min of each CANDIDATES
    snapshot. Status per check: OK | LATE | DEGRADED | MISSING | PENDING |
    NOT_EXPECTED (ranking without a snapshot) | NOT_A_SESSION (weekend/holiday).
    """
    if session_date is not None:
        try:
            date.fromisoformat(session_date)
        except ValueError:
            raise HTTPException(status_code=422, detail="session_date must be YYYY-MM-DD") from None
    return await compute_freshness(get_duck(), session_date)
