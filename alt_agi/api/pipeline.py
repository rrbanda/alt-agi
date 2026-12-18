"""Pipeline management endpoints — autonomous pre-session intelligence pipeline."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from alt_agi.api.auth import require_token
from alt_agi.config import settings
from alt_agi.pipeline import runner

router = APIRouter(prefix="/v1/pipeline", tags=["pipeline"])


@router.get("/status")
async def pipeline_status(_auth=Depends(require_token)) -> dict:
    """Current pipeline status and recent run history.

    Example:
        GET /v1/pipeline/status
        → {"enabled":false,"running":false,"total_runs":0,"config":{...},"recent_runs":[]}
    """
    status = runner.get_status()
    status["config"] = {
        "pipeline_enabled": settings.PIPELINE_ENABLED,
        "poll_interval_seconds": settings.PIPELINE_POLL_INTERVAL_SECONDS,
        "max_runtime_seconds": settings.PIPELINE_MAX_RUNTIME_SECONDS,
        "agent_tier_enabled": bool(settings.AGENT_URL),
        "installation_id": settings.PIPELINE_INSTALLATION_ID,
    }
    return status


@router.post("/trigger")
async def trigger_pipeline(
    session_date: str | None = Query(
        None,
        description="Session date YYYY-MM-DD (defaults to today's US/Eastern session date)",
    ),
    _auth=Depends(require_token),
) -> dict:
    """Manually trigger the pipeline for a session date.

    Safe to call multiple times — the pipeline is idempotent per candidate_content_digest.
    Use when PIPELINE_ENABLED=false or to force re-run after a failure.

    Example:
        POST /v1/pipeline/trigger
        → {"triggered":true,"session_date":"2026-11-28","snapshots_found":1,...}
    """
    return await runner.trigger_now(session_date)


@router.get("/runs")
async def pipeline_runs(
    limit: int = Query(20, ge=1, le=100),
    _auth=Depends(require_token),
) -> dict:
    """Full run history (last 100 runs, in-memory — resets on restart).

    Example:
        GET /v1/pipeline/runs?limit=10
        → {"runs":[{"session_date":"2026-11-28","elapsed_seconds":23.4,"status":"complete",...}],...}
    """
    all_runs = list(runner.state().run_log)
    runs = list(reversed(all_runs[-limit:]))  # most recent first
    return {
        "runs": runs,
        "total_recorded": len(all_runs),
        "showing": len(runs),
    }
