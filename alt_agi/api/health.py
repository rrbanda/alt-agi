import asyncio
from datetime import datetime, UTC

from fastapi import APIRouter, Depends, Query

from alt_agi.api.auth import enforce_environment, require_token
from alt_agi.config import settings
from alt_agi.market_calendar import session_date_et
from alt_agi.pipeline import runner as pipeline_runner
from alt_agi.contracts.core import SCHEMA_VERSION as CONTRACT_SCHEMA_VERSION
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.services.trading_ready import ReadinessScope, trading_readiness

router = APIRouter()


@router.get("/health")
async def health() -> dict:
    """Unauthenticated liveness check — cheap: a SELECT 1 bounded to 2 seconds.

    If the DuckDB writer thread is busy (e.g. a large backup export) the probe still
    answers promptly with status=degraded instead of hanging the liveness probe.
    """
    db = get_duck()
    try:
        db_ok = await asyncio.wait_for(db.ready(), timeout=2.0)
    except TimeoutError:
        db_ok = False
    schema_version = None
    if db_ok:
        try:
            schema_version = await asyncio.wait_for(db.current_schema_version(), timeout=2.0)
        except TimeoutError:
            db_ok = False
    # Agent tier: cached gateway probe only — /health never calls the gateway, and the
    # tier's state never changes alt-agi's own status.
    from alt_agi.agent_tier import gateway  # noqa: PLC0415

    gw = gateway.cached()
    agent_tier = {
        "required": settings.agent_required,
        "configured": bool(settings.AGENT_URL),
        "gateway_up": gw.get("up") if gw else None,
        "gateway_checked_at": gw.get("checked_at") if gw else None,
    }
    return {
        "status": "ok" if db_ok else "degraded",
        "database": "ready" if db_ok else "unavailable",
        "schema_version": schema_version,  # DuckDB metadata.schema_version (migrations applied)
        "contract_version": CONTRACT_SCHEMA_VERSION,
        "db_engine": "duckdb",
        "agent_tier": agent_tier,
    }


@router.get("/health/trading-ready")
async def trading_ready(
    strategy_id: str = Query("ALT-ORB-01", description="Strategy identifier"),
    environment: str = Query("paper", description="Environment: paper or live"),
    _auth=Depends(require_token),
) -> dict:
    """Deep trading-readiness check for autonomous paper execution.

    Verifies that alt-agi has everything the ORB worker needs to gate candidates:
    - DuckDB live
    - Pipeline enabled and error-free
    - Today's CANDIDATES snapshot received from alt-backend
    - Today's CandidateRanking published (COMPLETE, not expired, not a fixture)

    Does NOT check the ORB worker side (ALTOGUARDA_PAPER_AUTONOMOUS_APPROVED,
    Alpaca keys, PostgreSQL). Use alt-backend's GET /api/v1/health/ready for those.

    Returns HTTP 200 with ready=false when blocked — not a 503 — so callers can
    read the blockers list rather than handling an exception.
    """
    enforce_environment(_auth, environment)
    now = datetime.now(UTC)
    scope = ReadinessScope(strategy_id, environment, session_date_et(now), now)
    return await trading_readiness(get_duck(), scope, pipeline_runner.get_status())
