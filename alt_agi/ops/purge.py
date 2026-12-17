"""Data-retention purge: shared by POST /v1/db/purge and the daily scheduled purge.

The scheduled purge (``ALT_AGI_PURGE_SCHEDULE_ENABLED``, default on) runs
``dry_run=false`` with the configured ``*_RETENTION_DAYS`` once per NYSE trading day at
``ALT_AGI_PURGE_SCHEDULE_TIME_ET`` (16:45 ET, after the 16:30 backup). A retention of 0
disables that category. Experiments, quarantine_log, QUARANTINED_FIXTURE rows and the
append-only ops tables are never purged (see PurgeRepo).
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Any, Callable

from alt_agi import observability
from alt_agi.config import settings
from alt_agi.storage.backup import next_backup_at
from alt_agi.storage.duckdb_repositories import PurgeRepo

logger = logging.getLogger(__name__)


def _resolve(override: int | None, configured: int) -> int | None:
    if override is not None:
        return override
    # Config 0 (or a negative misconfiguration) disables the category rather
    # than meaning "delete everything older than now".
    return configured if configured and configured > 0 else None


async def run_purge(db, *, dry_run: bool, intel_retention_days: int | None = None,
                    snapshot_retention_days: int | None = None,
                    fixture_retention_days: int | None = None,
                    agent_audit_retention_days: int | None = None) -> dict[str, Any]:
    purge_repo = PurgeRepo(db)
    i_ret = _resolve(intel_retention_days, settings.INTEL_RETENTION_DAYS)
    s_ret = _resolve(snapshot_retention_days, settings.SNAPSHOT_RETENTION_DAYS)
    f_ret = _resolve(fixture_retention_days, settings.FIXTURE_RETENTION_DAYS)
    a_ret = _resolve(agent_audit_retention_days, settings.AGENT_AUDIT_RETENTION_DAYS)

    intel_result = await purge_repo.purge_expired_intelligence(
        intel_retention_days=i_ret, fixture_retention_days=f_ret, dry_run=dry_run)
    snap_result = await purge_repo.purge_old_snapshots(
        snapshot_retention_days=s_ret, fixture_retention_days=f_ret, dry_run=dry_run)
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


async def scheduled_purge(db) -> dict[str, Any]:
    """One scheduled purge (dry_run=false): logs the counts and updates the metrics."""
    try:
        result = await run_purge(db, dry_run=False)
    except Exception:
        observability.PURGE_RUNS.labels(outcome="error").inc()
        raise
    for category in ("intelligence", "snapshots", "agent_audit"):
        n = int((result.get(category) or {}).get("total_deleted", 0) or 0)
        if n:
            observability.PURGE_DELETED.labels(category=category).inc(n)
    observability.PURGE_RUNS.labels(outcome="success").inc()
    observability.PURGE_LAST_SUCCESS.set(time.time())
    logger.info("purge: scheduled purge deleted %d rows (intelligence=%s snapshots=%s agent_audit=%s) "
                "retention=%s", result.get("total_deleted", 0),
                (result["intelligence"] or {}).get("total_deleted"),
                (result["snapshots"] or {}).get("total_deleted"),
                (result["agent_audit"] or {}).get("total_deleted"), result["retention_used"])
    return result


async def run_purge_schedule(get_db: Callable[[], Any], at_et: str) -> None:
    """Background loop: purge after the close (and the backup) on each NYSE trading day."""
    while True:
        target = next_backup_at(datetime.now(timezone.utc), at_et)
        logger.info("purge: next scheduled purge at %s", target.isoformat())
        await asyncio.sleep(max((target - datetime.now(timezone.utc)).total_seconds(), 1.0))
        try:
            await scheduled_purge(get_db())
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error("purge: scheduled purge failed: %s", exc, exc_info=True)
