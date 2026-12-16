"""Backup (EXPORT DATABASE) → restore (IMPORT DATABASE) round trip + endpoint + schedule."""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timezone

import duckdb
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

os.environ.setdefault("ALT_AGI_ENVIRONMENT", "test")
os.environ.setdefault("ALT_AGI_DB_PATH", ":memory:")

from alt_agi.config import settings  # noqa: E402
from alt_agi.main import app  # noqa: E402
from alt_agi.storage.backup import (  # noqa: E402
    BackupError, create_backup, list_backups, next_backup_at, restore_backup,
)
from alt_agi.storage.duckdb_database import DuckDatabase, set_duck  # noqa: E402
from alt_agi.storage.ops_store import OpsRepo  # noqa: E402

_NOW = datetime.now(timezone.utc).isoformat()


async def _seed(db: DuckDatabase) -> None:
    def _do():
        c = db._db
        for i in range(3):
            c.execute(
                "INSERT INTO snapshots (snapshot_id, snapshot_type, installation_id, environment, "
                "account_ref, strategy_id, strategy_version, config_digest, session_date, data_feed, "
                "source_type, quality, content_digest, observed_at, available_at, recorded_at, payload) "
                "VALUES (?, 'MARKET', 'i', 'paper', 'a', 'ALT-ORB-01', '1', 'd', '2026-12-16', 'iex', "
                "'PUBLIC_OBSERVATION', 'COMPLETE', ?, now(), now(), now(), '{\"k\": 1}')",
                [f"snap-{i}", f"dig-{i}"],
            )
        c.execute("INSERT INTO experiments (experiment_id, hypothesis, spec, created_at, recorded_at) VALUES ('exp-1', 'h', '{}', now(), now())")
    await db.run_async(_do)
    await OpsRepo(db).set_halt(halt=True, reason="backup test", actor="operator")


@pytest_asyncio.fixture
async def db():
    d = DuckDatabase(":memory:")
    await asyncio.get_event_loop().run_in_executor(None, d.connect)
    set_duck(d)
    yield d
    d.close()


async def test_export_then_restore_row_counts_match(db, tmp_path):
    await _seed(db)
    result = await create_backup(db, str(tmp_path / "backups"), retention=7)
    assert result["tables"]["snapshots"] == 3
    assert result["tables"]["experiments"] == 1
    assert result["tables"]["risk_halt_events"] == 1

    target = str(tmp_path / "restored.duckdb")
    restored = restore_backup(result["path"], target)
    assert restored["verified"] is True
    assert restored["tables"] == result["tables"]

    conn = duckdb.connect(target, read_only=True)
    try:
        assert conn.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0] == 3
        assert conn.execute(
            "SELECT trading_allowed, halt_reason FROM risk_halt_state"
        ).fetchone() == (False, "backup test")
    finally:
        conn.close()

    # Restored file opens cleanly with the application schema initialiser.
    app_db = DuckDatabase(target)
    app_db.connect()
    app_db.close()

    # Restore refuses to overwrite an existing database.
    with pytest.raises(BackupError, match="refusing to overwrite"):
        restore_backup(result["path"], target)


async def test_restore_detects_count_mismatch(db, tmp_path):
    await _seed(db)
    result = await create_backup(db, str(tmp_path), retention=7)
    manifest = os.path.join(result["path"], "manifest.json")
    text = open(manifest).read().replace('"snapshots": 3', '"snapshots": 4')
    open(manifest, "w").write(text)
    with pytest.raises(BackupError, match="row-count mismatch"):
        restore_backup(result["path"], ":memory:")


async def test_retention_prunes_oldest(db, tmp_path):
    names = []
    for _ in range(4):
        names.append((await create_backup(db, str(tmp_path), retention=2))["name"])
    remaining = [b["name"] for b in list_backups(tmp_path)]
    assert remaining == sorted(names, reverse=True)[:2]
    (tmp_path / "unrelated-dir").mkdir()
    await create_backup(db, str(tmp_path), retention=2)
    assert (tmp_path / "unrelated-dir").exists()   # never touches foreign dirs


async def test_backup_endpoint(db, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "BACKUP_DIR", str(tmp_path / "b"))
    monkeypatch.setattr(settings, "BACKUP_RETENTION_COUNT", 3)
    await _seed(db)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post("/v1/db/backup")
        assert r.status_code == 201
        body = r.json()
        assert body["tables"]["snapshots"] == 3
        assert body["path"].startswith(str(tmp_path / "b"))
        listing = (await c.get("/v1/db/backups")).json()
        assert listing["count"] == 1 and listing["items"][0]["name"] == body["name"]


def test_next_backup_time_skips_non_trading_days():
    # Wed 2026-12-16 10:00 ET -> same day 16:30 ET (21:30 UTC)
    assert next_backup_at(datetime(2026, 12, 16, 15, 0, tzinfo=timezone.utc), "16:30") == \
        datetime(2026, 12, 16, 21, 30, tzinfo=timezone.utc)
    # Thu 2026-12-24 17:00 ET (after time) -> skip Christmas + weekend -> Mon 12-28
    assert next_backup_at(datetime(2026, 12, 24, 22, 0, tzinfo=timezone.utc), "16:30") == \
        datetime(2026, 12, 28, 21, 30, tzinfo=timezone.utc)


async def test_cli_db_restore(db, tmp_path):
    from click.testing import CliRunner
    from alt_agi.cli import cli

    await _seed(db)
    result = await create_backup(db, str(tmp_path / "b"), retention=7)
    target = str(tmp_path / "cli.duckdb")
    out = CliRunner().invoke(cli, ["db-restore", "--from", result["path"], "--to", target])
    assert out.exit_code == 0, out.output
    assert '"verified": true' in out.output
    again = CliRunner().invoke(cli, ["db-restore", "--from", result["path"], "--to", target])
    assert again.exit_code == 1
    assert "refusing to overwrite" in again.output
