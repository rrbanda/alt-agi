"""Database lifecycle use cases — stats, purge, checkpoint, backup.

Purge never deletes experiments, quarantine_log or QUARANTINED_FIXTURE rows (see
``alt_agi.ops.purge``); backups are CHECKPOINT + EXPORT DATABASE (storage/backup.py).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from alt_agi.config import settings
from alt_agi.contracts.errors import OperationFailed
from alt_agi.storage.backup import create_backup, list_backups
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.duckdb_repositories import PurgeRepo

logger = logging.getLogger("alt_agi.api.backup")


async def db_stats() -> dict[str, Any]:
    db = get_duck()
    stats = await db.table_stats()
    alert_info = await PurgeRepo(db).row_count_alert_check(threshold=settings.DB_ALERT_ROW_THRESHOLD)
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


@dataclass(frozen=True)
class PurgeCommand:
    """Retention overrides (None → the configured ALT_AGI_*_RETENTION_DAYS)."""

    dry_run: bool = True
    intel_retention_days: int | None = None
    snapshot_retention_days: int | None = None
    fixture_retention_days: int | None = None
    agent_audit_retention_days: int | None = None


async def purge(cmd: PurgeCommand) -> dict[str, Any]:
    from alt_agi.ops.purge import run_purge  # noqa: PLC0415

    return await run_purge(
        get_duck(),
        dry_run=cmd.dry_run,
        intel_retention_days=cmd.intel_retention_days,
        snapshot_retention_days=cmd.snapshot_retention_days,
        fixture_retention_days=cmd.fixture_retention_days,
        agent_audit_retention_days=cmd.agent_audit_retention_days,
    )


async def checkpoint() -> dict[str, Any]:
    await get_duck().checkpoint()
    return {"status": "ok", "message": "Checkpoint completed"}


async def backup_now() -> dict[str, Any]:
    """Create a consistent backup now; 500 ``Backup failed: ...`` on any failure."""
    try:
        return await create_backup(get_duck(), settings.BACKUP_DIR, settings.BACKUP_RETENTION_COUNT)
    except Exception as exc:
        logger.error("backup failed: %s", exc, exc_info=True)
        raise OperationFailed(detail=f"Backup failed: {type(exc).__name__}: {exc}") from exc


def backups() -> dict[str, Any]:
    items = list_backups(settings.BACKUP_DIR)
    return {
        "backup_dir": settings.BACKUP_DIR,
        "retention_count": settings.BACKUP_RETENTION_COUNT,
        "items": items,
        "count": len(items),
    }
