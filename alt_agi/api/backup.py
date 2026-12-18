"""Backup endpoints (admin scope).

POST /v1/db/backup   — EXPORT DATABASE to a timestamped dir under ALT_AGI_BACKUP_DIR
GET  /v1/db/backups  — list existing backups (newest first)

Restore is an offline operation — see docs/deployment/backup-restore.md.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException

from alt_agi.api.auth import require_scope
from alt_agi.config import settings
from alt_agi.storage.backup import create_backup, list_backups
from alt_agi.storage.duckdb_database import get_duck

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/db", tags=["db-admin"])


@router.post("/backup", status_code=201)
async def backup_now(_principal=Depends(require_scope("admin"))) -> dict:
    """Create a consistent backup now (CHECKPOINT + EXPORT DATABASE, Parquet).

    Example:
        POST /v1/db/backup
        → {"name":"alt-agi-20261216T213000000000Z","path":"/data/backups/...",
           "size_bytes":123456,"tables":{"intelligence":812,...},"pruned":[]}
    """
    try:
        return await create_backup(get_duck(), settings.BACKUP_DIR, settings.BACKUP_RETENTION_COUNT)
    except Exception as exc:
        logger.error("backup failed: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail=f"Backup failed: {type(exc).__name__}: {exc}") from exc


@router.get("/backups")
async def backups(_principal=Depends(require_scope("admin"))) -> dict:
    items = list_backups(settings.BACKUP_DIR)
    return {
        "backup_dir": settings.BACKUP_DIR,
        "retention_count": settings.BACKUP_RETENTION_COUNT,
        "items": items,
        "count": len(items),
    }
