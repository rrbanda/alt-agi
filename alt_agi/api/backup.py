"""Backup endpoints (admin scope).

POST /v1/db/backup   — EXPORT DATABASE to a timestamped dir under ALT_AGI_BACKUP_DIR
GET  /v1/db/backups  — list existing backups (newest first)

Restore is an offline operation — see docs/reference/backup-and-restore.md.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from alt_agi.api.auth import require_scope
from alt_agi.services import db_admin

router = APIRouter(prefix="/v1/db", tags=["db-admin"])


@router.post("/backup", status_code=201)
async def backup_now(_principal=Depends(require_scope("admin"))) -> dict:
    """Create a consistent backup now (CHECKPOINT + EXPORT DATABASE, Parquet).

    Example:
        POST /v1/db/backup
        → {"name":"alt-agi-20261216T213000000000Z","path":"/data/backups/...",
           "size_bytes":123456,"tables":{"intelligence":812,...},"pruned":[]}
    """
    return await db_admin.backup_now()


@router.get("/backups")
async def backups(_principal=Depends(require_scope("admin"))) -> dict:
    return db_admin.backups()
