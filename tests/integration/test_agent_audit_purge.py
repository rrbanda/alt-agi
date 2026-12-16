"""agent_runs / agent_evidence / extractor_runs in /v1/db/stats, the row alert, the
altagi_db_table_rows gauge and /v1/db/purge (ALT_AGI_AGENT_AUDIT_RETENTION_DAYS)."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from alt_agi.config import settings
from alt_agi.main import app
from alt_agi.storage.agent_runs import AgentRunRepo
from alt_agi.storage.duckdb_database import DuckDatabase, set_duck
from alt_agi.storage.evidence_ledger import EvidenceLedgerRepo

AUDIT_TABLES = ("agent_runs", "agent_evidence", "extractor_runs")


@pytest_asyncio.fixture
async def db():
    database = DuckDatabase(":memory:")
    await asyncio.get_event_loop().run_in_executor(None, database.connect)
    set_duck(database)
    yield database
    database.close()


@pytest_asyncio.fixture
async def client(db):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def _run(db, run_id: str, *, age_days: int, status: str = "completed", evidence: int = 2) -> None:
    repo = AgentRunRepo(db)
    await repo.create(run_id=run_id, skill="session-debrief", trigger="test", args={},
                      session_date="2026-01-01", requested_by="test")
    if status in ("queued", "running"):
        await repo.update(run_id, status=status)
    else:
        await repo.finish(run_id, status=status)
    now = datetime.now(timezone.utc)
    for _ in range(evidence):
        await EvidenceLedgerRepo(db).record(
            run_id=run_id, tool="get_snapshot", args={}, payload={"x": 1}, source="alt-agi:snapshot",
            source_reference="s", as_of=now, known_at=now)
    await db.run_async(lambda: db._db.execute(
        "UPDATE agent_runs SET started_at = started_at - to_days(CAST(? AS INTEGER)), "
        "finished_at = finished_at - to_days(CAST(? AS INTEGER)) WHERE run_id=?", [age_days, age_days, run_id]))
    await db.run_async(lambda: db._db.execute(
        "UPDATE agent_evidence SET recorded_at = recorded_at - to_days(CAST(? AS INTEGER)) WHERE run_id=?",
        [age_days, run_id]))


async def _extractor_run(db, run_id: str, *, age_days: int, intelligence_id: str | None = None) -> None:
    await db.run_async(lambda: db._db.execute(
        "INSERT INTO extractor_runs (run_id, task, task_version, prompt_sha256, model, provider, params, "
        "input_digest, input, valid, created_at, intelligence_id, content_digest) "
        "VALUES (?, 't', '1', 'p', 'm', 'x', '{}', 'd', '{}', TRUE, "
        "now() - to_days(CAST(? AS INTEGER)), ?, 'c')", [run_id, age_days, intelligence_id]))


async def _count(db, table: str) -> int:
    return (await db.run_async(lambda: db._db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()))[0]


async def test_stats_alert_and_gauge_cover_audit_tables(db, client, monkeypatch):
    await _run(db, "agr_stats", age_days=0, evidence=3)
    await _extractor_run(db, "xr-stats", age_days=0)
    body = (await client.get("/v1/db/stats")).json()
    assert {t: body["tables"][t] for t in AUDIT_TABLES} == {
        "agent_runs": 1, "agent_evidence": 3, "extractor_runs": 1}
    assert body["retention_config"]["agent_audit_retention_days"] == 90

    monkeypatch.setattr(settings, "DB_ALERT_ROW_THRESHOLD", 2)
    body = (await client.get("/v1/db/stats")).json()
    assert body["has_alerts"] is True and body["alerts"] == {"agent_evidence": 3}

    from alt_agi import observability
    from alt_agi.ops.freshness import refresh_db_gauges
    await refresh_db_gauges(db)
    assert observability.DB_TABLE_ROWS.labels(table="agent_evidence")._value.get() == 3
    assert observability.DB_TABLE_ROWS.labels(table="extractor_runs")._value.get() == 1


async def test_purge_agent_audit_respects_retention_and_dry_run(db, client):
    await _run(db, "agr_old_done", age_days=120, evidence=2)
    await _run(db, "agr_old_running", age_days=120, status="running", evidence=1)
    await _run(db, "agr_young", age_days=10, evidence=4)
    await EvidenceLedgerRepo(db).record(   # orphan evidence (its run row is gone)
        run_id="agr_gone", tool="t", args={}, payload={}, source="s", source_reference="r",
        as_of=None, known_at=datetime.now(timezone.utc))
    await db.run_async(lambda: db._db.execute(
        "UPDATE agent_evidence SET recorded_at = recorded_at - INTERVAL 200 DAY WHERE run_id='agr_gone'"))
    await _extractor_run(db, "xr-old", age_days=100)
    await _extractor_run(db, "xr-new", age_days=5)

    dry = (await client.post("/v1/db/purge?dry_run=true")).json()
    audit = dry["agent_audit"]
    assert audit == {**audit, "dry_run": True, "agent_runs_eligible": 1, "agent_evidence_eligible": 3,
                     "extractor_runs_eligible": 1, "total_eligible": 5, "deleted": 0}
    assert dry["retention_used"]["agent_audit_retention_days"] == 90
    assert await _count(db, "agent_evidence") == 8 and await _count(db, "agent_runs") == 3

    done = (await client.post("/v1/db/purge?dry_run=false")).json()["agent_audit"]
    assert done["agent_runs_deleted"] == 1 and done["agent_evidence_deleted"] == 3
    assert done["extractor_runs_deleted"] == 1 and done["total_deleted"] == 5
    runs = {r[0] for r in await db.run_async(lambda: db._db.execute("SELECT run_id FROM agent_runs").fetchall())}
    assert runs == {"agr_old_running", "agr_young"}
    ev = await db.run_async(lambda: db._db.execute(
        "SELECT run_id, COUNT(*) FROM agent_evidence GROUP BY run_id ORDER BY run_id").fetchall())
    assert ev == [("agr_old_running", 1), ("agr_young", 4)]   # young run's evidence never purged
    xr = await db.run_async(lambda: db._db.execute("SELECT run_id FROM extractor_runs").fetchall())
    assert xr == [("xr-new",)]


async def test_purge_agent_audit_override_and_disable(db, client, monkeypatch):
    await _run(db, "agr_30d", age_days=30, evidence=1)
    assert (await client.post("/v1/db/purge?dry_run=true&agent_audit_retention_days=0")).status_code == 422
    r = (await client.post("/v1/db/purge?dry_run=true&agent_audit_retention_days=20")).json()
    assert r["agent_audit"]["agent_runs_eligible"] == 1
    monkeypatch.setattr(settings, "AGENT_AUDIT_RETENTION_DAYS", 0)
    r = (await client.post("/v1/db/purge?dry_run=false")).json()
    assert r["retention_used"]["agent_audit_retention_days"] is None
    assert r["agent_audit"]["disabled_categories"] == ["agent_audit"]
    assert await _count(db, "agent_runs") == 1 and await _count(db, "agent_evidence") == 1
