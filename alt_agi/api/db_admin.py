"""Database administration endpoints — stats, purge, checkpoint.

Operator-only endpoints. All require authentication.
Purge defaults to dry_run=true to prevent accidental deletion.
Experiment records, quarantine_log and QUARANTINED_FIXTURE rows are never purged.
Agent-tier audit (agent_runs + agent_evidence) and extractor_runs are purged on
ALT_AGI_AGENT_AUDIT_RETENTION_DAYS.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from alt_agi.api.auth import require_token
from alt_agi.config import settings
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.duckdb_repositories import PurgeRepo

router = APIRouter(prefix="/v1/db", tags=["db-admin"])


@router.get("/stats")
async def db_stats(_auth=Depends(require_token)) -> dict:
    """Database health statistics — row counts, file size, alert status, retention config.

    Use to monitor database growth and decide when to run POST /v1/db/purge.

    Example:
        GET /v1/db/stats
        → {"tables":{"intelligence":1240,"snapshots":980,...},
           "total_rows":2300,"file_size_mb":4.2,"has_alerts":false,
           "retention_config":{"intel_retention_days":90,...}}
    """
    db = get_duck()
    stats = await db.table_stats()
    purge_repo = PurgeRepo(db)
    alert_info = await purge_repo.row_count_alert_check(threshold=settings.DB_ALERT_ROW_THRESHOLD)
    return {
        **stats,
        "alert_threshold": settings.DB_ALERT_ROW_THRESHOLD,
        "has_alerts": alert_info["has_alerts"],
        "alerts": alert_info["alerts"],
        "retention_config": {
            "intel_retention_days": settings.INTEL_RETENTION_DAYS,
            "snapshot_retention_days": settings.SNAPSHOT_RETENTION_DAYS,
            "fixture_retention_days": settings.FIXTURE_RETENTION_DAYS,
            "agent_audit_retention_days": settings.AGENT_AUDIT_RETENTION_DAYS,
        },
    }


@router.post("/purge")
async def purge_old_data(
    dry_run: bool = Query(True, description="Preview deletions without committing (default: true — always preview first)"),
    intel_retention_days: int | None = Query(None, ge=1, description="Override intel retention days (>=1). Omit to use ALT_AGI_INTEL_RETENTION_DAYS."),
    snapshot_retention_days: int | None = Query(None, ge=1, description="Override snapshot retention days (>=1). Omit to use ALT_AGI_SNAPSHOT_RETENTION_DAYS."),
    fixture_retention_days: int | None = Query(None, ge=1, description="Override fixture retention days (>=1). Omit to use ALT_AGI_FIXTURE_RETENTION_DAYS."),
    agent_audit_retention_days: int | None = Query(None, ge=1, description="Override agent/extractor audit retention days (>=1). Omit to use ALT_AGI_AGENT_AUDIT_RETENTION_DAYS."),
    _auth=Depends(require_token),
) -> dict:
    """Purge expired and fixture data beyond retention windows.

    Eligibility:
    - SYNTHETIC_FIXTURE older than fixture_retention_days
    - Intelligence records where valid_until < NOW() - intel_retention_days
    - Snapshots with recorded_at < NOW() - snapshot_retention_days
    - Finished agent_runs (and their agent_evidence) started and finished before
      NOW() - agent_audit_retention_days; evidence of a younger run is never purged
    - extractor_runs with created_at < NOW() - agent_audit_retention_days

    Experiment records, quarantine_log and QUARANTINED_FIXTURE rows are NEVER purged
    (permanent audit trail). A configured retention of 0 disables that category;
    query overrides must be >= 1.

    ALWAYS run with dry_run=true first to preview what will be deleted.
    Set dry_run=false to commit. A checkpoint runs automatically after a real purge.

    Example (preview):
        POST /v1/db/purge?dry_run=true
        → {"dry_run":true,"total_eligible":142,"intelligence":{...},"snapshots":{...}}

    Example (commit):
        POST /v1/db/purge?dry_run=false
        → {"dry_run":false,"total_deleted":142,...}
    """
    db = get_duck()
    purge_repo = PurgeRepo(db)

    def _resolve(override: int | None, configured: int) -> int | None:
        if override is not None:
            return override
        # Config 0 (or a negative misconfiguration) disables the category rather
        # than meaning "delete everything older than now".
        return configured if configured and configured > 0 else None

    i_ret = _resolve(intel_retention_days, settings.INTEL_RETENTION_DAYS)
    s_ret = _resolve(snapshot_retention_days, settings.SNAPSHOT_RETENTION_DAYS)
    f_ret = _resolve(fixture_retention_days, settings.FIXTURE_RETENTION_DAYS)
    a_ret = _resolve(agent_audit_retention_days, settings.AGENT_AUDIT_RETENTION_DAYS)

    intel_result = await purge_repo.purge_expired_intelligence(
        intel_retention_days=i_ret,
        fixture_retention_days=f_ret,
        dry_run=dry_run,
    )
    snap_result = await purge_repo.purge_old_snapshots(
        snapshot_retention_days=s_ret,
        fixture_retention_days=f_ret,
        dry_run=dry_run,
    )

    audit_result = await purge_repo.purge_agent_audit(retention_days=a_ret, dry_run=dry_run)

    if not dry_run:
        # Checkpoint after a real purge so freed pages are reclaimed from disk
        await db.checkpoint()

    total_key = "total_eligible" if dry_run else "total_deleted"
    return {
        "dry_run": dry_run,
        "intelligence": intel_result,
        "snapshots": snap_result,
        "agent_audit": audit_result,
        total_key: sum(r.get(total_key, 0) for r in (intel_result, snap_result, audit_result)),
        "retention_used": {
            "intel_retention_days": i_ret,
            "snapshot_retention_days": s_ret,
            "fixture_retention_days": f_ret,
            "agent_audit_retention_days": a_ret,
        },
    }


@router.post("/checkpoint")
async def checkpoint(_auth=Depends(require_token)) -> dict:
    """Force DuckDB checkpoint — flush and write a fully consistent checkpoint file.

    Call after bulk imports or large purges to reclaim disk space.
    The import endpoint calls this automatically; use this for manual maintenance.

    Example:
        POST /v1/db/checkpoint
        → {"status":"ok","message":"Checkpoint completed"}
    """
    db = get_duck()
    await db.checkpoint()
    return {"status": "ok", "message": "Checkpoint completed"}
