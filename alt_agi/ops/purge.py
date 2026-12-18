"""Data-retention purge: shared by POST /v1/db/purge and the daily scheduled purge.

The scheduled purge (``ALT_AGI_PURGE_SCHEDULE_ENABLED``, default on) runs
``dry_run=false`` with the configured ``*_RETENTION_DAYS`` once per NYSE trading day at
``ALT_AGI_PURGE_SCHEDULE_TIME_ET`` (16:45 ET, after the 16:30 backup). A retention of 0
disables that category. Safeguards of the automatic purge:
- it runs only when a backup completed today (ET); otherwise it is skipped
  (``altagi_purge_runs_total{outcome="skipped_no_backup"}``) and retried every
  ``RETRY_SECONDS`` up to ``MAX_RETRIES`` times;
- PAPER_ACTUAL / LIVE_ACTUAL snapshots and intelligence are never deleted (``protect_actual``);
  the manual POST /v1/db/purge keeps its behaviour;
- (both paths) snapshots cited by an intelligence record and agent runs/evidence cited by
  an open or escalated finding are kept. Experiments, quarantine_log, QUARANTINED_FIXTURE rows and the
append-only ops tables are never purged (see PurgeRepo). Ops alerts: notification-log rows
(``ops_alert_events``) older than ALERT_EVENT_RETENTION_DAYS and resolved ``ops_alerts`` older
than ALERT_RESOLVED_RETENTION_DAYS are deleted; firing alerts and the heartbeat never are.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, UTC
from typing import Any
from collections.abc import Callable

from alt_agi import observability
from alt_agi.config import settings
from alt_agi.storage.duckdb_repositories import PurgeRepo

logger = logging.getLogger(__name__)


def _resolve(override: int | None, configured: int) -> int | None:
    if override is not None:
        return override
    # Config 0 (or a negative misconfiguration) disables the category rather
    # than meaning "delete everything older than now".
    return configured if configured and configured > 0 else None


async def run_purge(
    db,
    *,
    dry_run: bool,
    intel_retention_days: int | None = None,
    snapshot_retention_days: int | None = None,
    fixture_retention_days: int | None = None,
    agent_audit_retention_days: int | None = None,
    protect_actual: bool = False,
) -> dict[str, Any]:
    purge_repo = PurgeRepo(db)
    i_ret = _resolve(intel_retention_days, settings.INTEL_RETENTION_DAYS)
    s_ret = _resolve(snapshot_retention_days, settings.SNAPSHOT_RETENTION_DAYS)
    f_ret = _resolve(fixture_retention_days, settings.FIXTURE_RETENTION_DAYS)
    a_ret = _resolve(agent_audit_retention_days, settings.AGENT_AUDIT_RETENTION_DAYS)

    intel_result = await purge_repo.purge_expired_intelligence(
        intel_retention_days=i_ret, fixture_retention_days=f_ret, dry_run=dry_run, protect_actual=protect_actual
    )
    snap_result = await purge_repo.purge_old_snapshots(
        snapshot_retention_days=s_ret, fixture_retention_days=f_ret, dry_run=dry_run, protect_actual=protect_actual
    )
    audit_result = await purge_repo.purge_agent_audit(retention_days=a_ret, dry_run=dry_run)
    learning_result = await purge_repo.purge_agent_learning(retention_days=a_ret, dry_run=dry_run)
    from alt_agi.storage.ops_alerts import OpsAlertRepo  # noqa: PLC0415

    ev_ret = _resolve(None, settings.ALERT_EVENT_RETENTION_DAYS)
    res_ret = _resolve(None, settings.ALERT_RESOLVED_RETENTION_DAYS)
    alerts_result = await OpsAlertRepo(db).purge(
        event_retention_days=ev_ret, resolved_retention_days=res_ret, dry_run=dry_run
    )

    if not dry_run:
        # Checkpoint after a real purge so freed pages are reclaimed from disk
        await db.checkpoint()

    total_key = "total_eligible" if dry_run else "total_deleted"
    return {
        "dry_run": dry_run,
        "protect_actual": protect_actual,
        "intelligence": intel_result,
        "snapshots": snap_result,
        "agent_audit": audit_result,
        "agent_learning": learning_result,
        "ops_alerts": alerts_result,
        total_key: sum(
            r.get(total_key, 0) for r in (intel_result, snap_result, audit_result, learning_result, alerts_result)
        ),
        "retention_used": {
            "intel_retention_days": i_ret,
            "snapshot_retention_days": s_ret,
            "fixture_retention_days": f_ret,
            "agent_audit_retention_days": a_ret,
            "alert_event_retention_days": ev_ret,
            "alert_resolved_retention_days": res_ret,
        },
    }


RETRY_SECONDS = 600
MAX_RETRIES = 6


def backup_completed_today(now: datetime | None = None) -> bool:
    """True when the newest completed backup was created on today's ET date."""
    from alt_agi.market_calendar import ET  # noqa: PLC0415
    from alt_agi.observability import newest_backup_timestamp  # noqa: PLC0415

    now = now or datetime.now(UTC)
    newest = newest_backup_timestamp(settings.BACKUP_DIR)
    if newest is None:
        return False
    return datetime.fromtimestamp(newest, UTC).astimezone(ET).date() == now.astimezone(ET).date()


async def scheduled_purge(db) -> dict[str, Any]:
    """One scheduled purge (dry_run=false, *_ACTUAL protected), only after today's backup.
    Logs the counts and updates the metrics; returns {"skipped": reason} when skipped."""
    if not backup_completed_today():
        observability.PURGE_RUNS.labels(outcome="skipped_no_backup").inc()
        logger.warning("purge: scheduled purge skipped — no backup completed today in %s", settings.BACKUP_DIR)
        return {"skipped": "no_backup_today"}
    try:
        result = await run_purge(db, dry_run=False, protect_actual=True)
    except Exception:
        observability.PURGE_RUNS.labels(outcome="error").inc()
        raise
    for category in ("intelligence", "snapshots", "agent_audit", "ops_alerts"):
        n = int((result.get(category) or {}).get("total_deleted", 0) or 0)
        if n:
            observability.PURGE_DELETED.labels(category=category).inc(n)
    observability.PURGE_RUNS.labels(outcome="success").inc()
    observability.PURGE_LAST_SUCCESS.set(time.time())
    logger.info(
        "purge: scheduled purge deleted %d rows (intelligence=%s snapshots=%s agent_audit=%s) retention=%s",
        result.get("total_deleted", 0),
        (result["intelligence"] or {}).get("total_deleted"),
        (result["snapshots"] or {}).get("total_deleted"),
        (result["agent_audit"] or {}).get("total_deleted"),
        result["retention_used"],
    )
    return result


def announce_next_purge(target: datetime) -> None:
    logger.info("purge: next scheduled purge at %s", target.isoformat())


class PurgeJob:
    """Scheduler job ``purge`` (after the close and the backup, each trading day).

    A run that finds no backup for today is retried every RETRY_SECONDS (the backup may
    still be running), at most MAX_RETRIES times; an error is logged and not retried.
    ``run`` returns the seconds until the retry, or None when the day's purge is done.
    The attempt counter lives on this object (one per scheduler)."""

    def __init__(self, get_db: Callable[[], Any]) -> None:
        self._get_db = get_db
        self.attempt = 0

    async def run(self) -> float | None:
        try:
            result = await scheduled_purge(self._get_db())
        except Exception as exc:
            logger.error("purge: scheduled purge failed: %s", exc, exc_info=True)
            self.attempt = 0
            return None
        if result.get("skipped") and self.attempt < MAX_RETRIES:
            self.attempt += 1
            return float(RETRY_SECONDS)
        self.attempt = 0
        return None
