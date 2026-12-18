"""DuckDB backup / restore.

DuckDB allows exactly one process to open the database file, so backups must be
taken by the owning alt-agi process. ``create_backup`` runs on the DuckDB writer
thread (serialised with all other DB work): CHECKPOINT, then
``EXPORT DATABASE ... (FORMAT PARQUET)`` into ``<BACKUP_DIR>/.partial-<name>``,
writes ``manifest.json`` (row counts, engine version), and atomically renames the
directory to ``<BACKUP_DIR>/alt-agi-<UTC timestamp>``. Old backups beyond
``BACKUP_RETENTION_COUNT`` are pruned (only directories matching our pattern).

``restore_backup`` runs ``IMPORT DATABASE`` into a NEW database file (it refuses
to overwrite an existing one) and verifies row counts against the manifest. It is
used offline, with alt-agi stopped — see docs/deployment/backup-restore.md.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
from datetime import datetime, time as dtime, timedelta, UTC
from pathlib import Path
from typing import Any, cast

import duckdb

from alt_agi.market_calendar import ET, is_trading_day

logger = logging.getLogger(__name__)

BACKUP_PREFIX = "alt-agi-"
_NAME_RE = re.compile(r"^alt-agi-\d{8}T\d{6}(\d{6})?Z$")
MANIFEST = "manifest.json"


class BackupError(RuntimeError):
    pass


def _sql_path(p: Path) -> str:
    s = str(p)
    if "'" in s or "\x00" in s:
        raise BackupError(f"unsupported character in backup path: {s!r}")
    return s


def _table_counts(conn: duckdb.DuckDBPyConnection) -> dict[str, int]:
    tables = [
        r[0]
        for r in conn.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'main' AND table_type = 'BASE TABLE' ORDER BY table_name"
        ).fetchall()
    ]
    # S608: table name from an internal constant list.
    return {t: cast(tuple, conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone())[0] for t in tables}  # noqa: S608


def list_backups(backup_dir: str | Path) -> list[dict[str, Any]]:
    root = Path(backup_dir)
    if not root.is_dir():
        return []
    out = []
    for d in sorted(
        (p for p in root.iterdir() if p.is_dir() and _NAME_RE.match(p.name)), key=lambda p: p.name, reverse=True
    ):
        manifest: dict[str, Any] = {}
        try:
            manifest = json.loads((d / MANIFEST).read_text())
        except (OSError, ValueError):
            pass
        size = sum(f.stat().st_size for f in d.rglob("*") if f.is_file())
        out.append(
            {
                "name": d.name,
                "path": str(d),
                "size_bytes": size,
                "created_at": manifest.get("created_at"),
                "tables": manifest.get("tables"),
            }
        )
    return out


def prune_backups(backup_dir: str | Path, keep: int) -> list[str]:
    """Delete our backup dirs beyond the newest ``keep``. Returns removed names."""
    if keep < 1:
        return []
    removed = []
    for b in list_backups(backup_dir)[keep:]:
        shutil.rmtree(b["path"], ignore_errors=True)
        removed.append(b["name"])
    return removed


def create_backup_sync(
    conn: duckdb.DuckDBPyConnection,
    backup_dir: str | Path,
    *,
    now: datetime | None = None,
    retention: int = 7,
) -> dict[str, Any]:
    """Export the open connection's database. Must run on the DuckDB writer thread."""
    now = now or datetime.now(UTC)
    root = Path(backup_dir)
    root.mkdir(parents=True, exist_ok=True)
    name = f"{BACKUP_PREFIX}{now.strftime('%Y%m%dT%H%M%S%fZ')}"
    final = root / name
    if final.exists():
        raise BackupError(f"backup {name} already exists")
    partial = root / f".partial-{name}"
    shutil.rmtree(partial, ignore_errors=True)

    try:
        conn.execute("CHECKPOINT")
    except duckdb.Error as exc:  # in-memory or read-only — export still consistent
        logger.debug("backup: checkpoint skipped: %s", exc)
    counts = _table_counts(conn)
    try:
        conn.execute(f"EXPORT DATABASE '{_sql_path(partial)}' (FORMAT PARQUET)")
        manifest = {
            "name": name,
            "created_at": now.isoformat(),
            "duckdb_version": duckdb.__version__,
            "format": "duckdb-export-parquet",
            "tables": counts,
        }
        (partial / MANIFEST).write_text(json.dumps(manifest, indent=2, sort_keys=True))
        os.replace(partial, final)
    except Exception:
        shutil.rmtree(partial, ignore_errors=True)
        raise
    removed = prune_backups(root, retention)
    size = sum(f.stat().st_size for f in final.rglob("*") if f.is_file())
    logger.info("backup: created %s size=%d pruned=%s", final, size, removed)
    return {
        "name": name,
        "path": str(final),
        "size_bytes": size,
        "tables": counts,
        "pruned": removed,
        "created_at": now.isoformat(),
    }


def restore_backup(backup_path: str | Path, target_db: str) -> dict[str, Any]:
    """IMPORT a backup into a NEW database (file path or ':memory:'), verify counts.

    Returns {"tables": {...}, "verified": True}. Raises BackupError on mismatch.
    """
    src = Path(backup_path)
    manifest = json.loads((src / MANIFEST).read_text())
    if target_db != ":memory:" and Path(target_db).exists():
        raise BackupError(f"refusing to overwrite existing database {target_db}")
    conn = duckdb.connect(target_db)
    try:
        conn.execute(f"IMPORT DATABASE '{_sql_path(src)}'")
        counts = _table_counts(conn)
        expected = manifest.get("tables", {})
        mismatched = {t: (n, counts.get(t)) for t, n in expected.items() if counts.get(t) != n}
        if mismatched:
            raise BackupError(f"row-count mismatch after restore (expected, actual): {mismatched}")
        conn.execute("CHECKPOINT")
        return {"tables": counts, "verified": True, "manifest": manifest}
    finally:
        conn.close()


async def create_backup(db, backup_dir: str, retention: int) -> dict[str, Any]:
    """Async wrapper — runs on the DuckDatabase writer thread."""
    return await db.run_async(lambda: create_backup_sync(db._db, backup_dir, retention=retention))


def next_backup_at(now: datetime, at_et: str) -> datetime:
    """Next scheduled backup instant (UTC): ``at_et`` on the next trading day."""
    hh, mm = (int(x) for x in at_et.split(":", 1))
    local = now.astimezone(ET)
    candidate = datetime.combine(local.date(), dtime(hh, mm), tzinfo=ET)
    if candidate <= local or not is_trading_day(candidate.date()):
        d = local.date() + timedelta(days=1)
        while not is_trading_day(d):
            d += timedelta(days=1)
        candidate = datetime.combine(d, dtime(hh, mm), tzinfo=ET)
    return candidate.astimezone(UTC)


async def run_backup_schedule(get_db, backup_dir: str, retention: int, at_et: str) -> None:
    """Background loop: back up after the close on each trading day."""
    while True:
        target = next_backup_at(datetime.now(UTC), at_et)
        delay = (target - datetime.now(UTC)).total_seconds()
        logger.info("backup: next scheduled backup at %s", target.isoformat())
        await asyncio.sleep(max(delay, 1.0))
        try:
            await create_backup(get_db(), backup_dir, retention)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error("backup: scheduled backup failed: %s", exc, exc_info=True)
