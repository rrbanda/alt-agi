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
used offline, with alt-agi stopped — see docs/reference/backup-and-restore.md.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
from datetime import datetime, UTC
from pathlib import Path
from typing import Any, cast

import duckdb

from alt_agi.market_calendar import next_trading_day_at
import contextlib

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
        with contextlib.suppress(OSError, ValueError):
            manifest = json.loads((d / MANIFEST).read_text())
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
    return next_trading_day_at(now, at_et)


def announce_next_backup(target: datetime) -> None:
    logger.info("backup: next scheduled backup at %s", target.isoformat())


def missed_backup_slot(now: datetime, backup_dir: str, at_et: str) -> bool:
    """True when the most recent scheduled slot (a trading day, ``at_et``) has no completed backup at or
    after it — e.g. alt-agi was restarted across the slot. Logged when true (the catch-up)."""
    from alt_agi.observability import last_scheduled_backup, newest_backup_timestamp  # noqa: PLC0415

    slot = last_scheduled_backup(now, at_et)
    newest = newest_backup_timestamp(backup_dir)
    missed = slot is not None and (newest is None or newest < slot)
    if missed:
        logger.warning("backup: the %s slot has no completed backup — running a catch-up backup", at_et)
    return missed


async def scheduled_backup(get_db, backup_dir: str, retention: int) -> None:
    """Scheduler job ``backup`` (after the close on each trading day): one backup;
    failures are logged, the next trading day's backup is still scheduled."""
    try:
        await create_backup(get_db(), backup_dir, retention)
    except Exception as exc:
        logger.error("backup: scheduled backup failed: %s", exc, exc_info=True)
