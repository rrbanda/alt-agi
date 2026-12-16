"""Schema migration runner: in-place upgrade of a v1 production file without data loss."""
from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timezone

import duckdb
import pytest

os.environ.setdefault("ALT_AGI_ENVIRONMENT", "test")
os.environ.setdefault("ALT_AGI_DB_PATH", ":memory:")
os.environ.setdefault("ALT_AGI_API_TOKEN", "")

from alt_agi.storage.duckdb_database import (
    LATEST_SCHEMA_VERSION,
    _SCHEMA,
    DuckDatabase,
)
from alt_agi.storage.duckdb_repositories import (
    ConflictError,
    ExperimentRepo,
    IntelligenceRepo,
    SnapshotRepo,
)

TS = datetime(2026, 12, 15, 14, 0, tzinfo=timezone.utc)
VALID = datetime(2099, 1, 1, tzinfo=timezone.utc)


def _make_v1_file(path: str) -> None:
    """Create a database exactly as the 157262e code did (schema_version '1')."""
    conn = duckdb.connect(path)
    for stmt in _SCHEMA.strip().split(";\n"):
        if stmt.strip():
            conn.execute(stmt)
    conn.execute("INSERT OR IGNORE INTO metadata VALUES ('schema_version', '1')")
    conn.execute(
        "INSERT INTO snapshots VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ["snap-v1", "CANDIDATES", "inst", "paper", "acct", "ALT-ORB-01", "1.0.0", "cd",
         None, "2026-12-15", "iex", "PAPER_ACTUAL", "COMPLETE", "backend-digest",
         TS, TS, TS, json.dumps({"candidates": [{"symbol": "NVDA"}]}), "[]", "backend"],
    )
    conn.execute(
        "INSERT INTO intelligence VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ["intel-v1", "run-1", "market-regime", "1.0.0", "deterministic", "inst", "paper",
         "acct", "ALT-ORB-01", "1.0.0", "cd", None, "2026-12-15", "iex", "PAPER_ACTUAL",
         json.dumps(["snap-v1"]), TS, VALID, "COMPLETE", "[]",
         json.dumps([{"finding": "f", "evidence_ids": []}]), json.dumps({"x": 1.5}),
         json.dumps({"direction": "BULLISH"}), "MarketRegimeAssessment", "s", "[]", None, TS],
    )
    conn.execute(
        "INSERT INTO experiments VALUES (?,?,?,?,?)",
        ["exp-v1", "h", json.dumps({"experiment_id": "exp-v1", "hypothesis": "h",
                                    "created_at": "2026-12-15T14:00:00+00:00"}), TS, TS],
    )
    conn.execute(
        "INSERT INTO experiment_results VALUES (?,?,?,?,?)",
        ["res-v1", "exp-v1", "HISTORICAL_REPLAY", json.dumps({"pnl": 1}), TS],
    )
    conn.close()


def _row_from_v1() -> dict:
    """The intelligence row the v1 file holds, as a client would re-POST it."""
    return {
        "intelligence_id": "intel-v1", "producer_run_id": "run-1", "skill_name": "market-regime",
        "skill_version": "1.0.0", "model_id": "deterministic", "installation_id": "inst",
        "environment": "paper", "account_ref": "acct", "strategy_id": "ALT-ORB-01",
        "strategy_version": "1.0.0", "config_digest": "cd", "session_id": None,
        "session_date": "2026-12-15", "data_feed": "iex", "source_type": "PAPER_ACTUAL",
        "input_snapshot_ids": ["snap-v1"], "as_of": "2026-12-15T14:00:00Z",
        "valid_until": "2099-01-01T00:00:00Z", "status": "COMPLETE", "evidence": [],
        "findings": [{"finding": "f", "evidence_ids": []}], "metrics": {"x": 1.5},
        "typed_output": {"direction": "BULLISH"}, "typed_output_type": "MarketRegimeAssessment",
        "summary": "s", "limitations": [], "supersedes_id": None,
    }


@pytest.mark.asyncio
async def test_v1_file_upgrades_in_place_without_data_loss(tmp_path):
    path = str(tmp_path / "intelligence.duckdb")
    _make_v1_file(path)

    db = DuckDatabase(path)
    await asyncio.get_running_loop().run_in_executor(None, db.connect)
    try:
        assert db.schema_version == LATEST_SCHEMA_VERSION >= 3
        assert await db.current_schema_version() == LATEST_SCHEMA_VERSION

        def _cols(table):
            return {r[0] for r in db._db.execute(f"DESCRIBE {table}").fetchall()}

        assert "content_digest" in _cols("intelligence")
        assert "produced_by" in _cols("intelligence")
        assert "canonical_digest" in _cols("snapshots")
        assert "content_digest" in _cols("experiments")
        assert "content_digest" in _cols("experiment_results")

        # Rows survive, values intact
        intel = await IntelligenceRepo(db).get_by_id("intel-v1")
        assert intel["typed_output"] == {"direction": "BULLISH"}
        assert intel["metrics"] == {"x": 1.5}
        assert intel["context"]["source_type"] == "PAPER_ACTUAL"
        assert len(intel["content_digest"]) == 64
        snap = await SnapshotRepo(db).get_by_id("snap-v1")
        assert snap["payload"] == {"candidates": [{"symbol": "NVDA"}]}
        assert snap["content_digest"] == "backend-digest"  # producer digest preserved
        assert len(snap["canonical_digest"]) == 64
        assert (await ExperimentRepo(db).get_spec("exp-v1"))["hypothesis"] == "h"
        assert (await ExperimentRepo(db).get_result("res-v1"))["result"] == {"pnl": 1}

        # Backfilled digests match what the new write path computes: a faithful
        # replay of a pre-migration record is idempotent, a changed one conflicts.
        repo = IntelligenceRepo(db)
        assert await repo.insert(_row_from_v1()) == "exists"
        with pytest.raises(ConflictError):
            await repo.insert({**_row_from_v1(), "typed_output": {"direction": "BEARISH"}})
        assert await SnapshotRepo(db).insert({
            "snapshot_id": "snap-v1", "snapshot_type": "CANDIDATES", "installation_id": "inst",
            "environment": "paper", "account_ref": "acct", "strategy_id": "ALT-ORB-01",
            "strategy_version": "1.0.0", "config_digest": "cd", "session_id": None,
            "session_date": "2026-12-15", "data_feed": "iex", "source_type": "PAPER_ACTUAL",
            "quality": "COMPLETE", "content_digest": "backend-digest",
            "observed_at": "2026-12-15T14:00:00Z", "available_at": "2026-12-15T14:00:00Z",
            "payload": {"candidates": [{"symbol": "NVDA"}]}, "limitations": [], "source_ref": "backend",
        }) == "exists"
        # New writes work against the migrated table (named-column insert)
        assert await repo.insert({**_row_from_v1(), "intelligence_id": "intel-v2"}) == "created"
    finally:
        db.close()

    # Re-opening is a no-op (idempotent runner); data still present
    db2 = DuckDatabase(path)
    db2.connect()
    try:
        assert db2.schema_version == LATEST_SCHEMA_VERSION
        count = db2._db.execute("SELECT COUNT(*) FROM intelligence").fetchone()[0]
        assert count == 2
    finally:
        db2.close()


def test_fresh_database_starts_at_latest_version(tmp_path):
    db = DuckDatabase(str(tmp_path / "fresh.duckdb"))
    db.connect()
    try:
        assert db.schema_version == LATEST_SCHEMA_VERSION
        row = db._db.execute("SELECT value FROM metadata WHERE key='schema_version'").fetchone()
        assert row[0] == str(LATEST_SCHEMA_VERSION)
    finally:
        db.close()


def test_newer_schema_refuses_to_start(tmp_path):
    path = str(tmp_path / "future.duckdb")
    db = DuckDatabase(path)
    db.connect()
    db._db.execute("UPDATE metadata SET value='999' WHERE key='schema_version'")
    db.close()
    with pytest.raises(RuntimeError, match="newer than this build"):
        DuckDatabase(path).connect()


@pytest.mark.asyncio
async def test_health_reports_real_schema_version(tmp_path):
    from httpx import ASGITransport, AsyncClient

    from alt_agi.main import app
    from alt_agi.storage.duckdb_database import set_duck

    db = DuckDatabase(":memory:")
    db.connect()
    set_duck(db)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            body = (await c.get("/health")).json()
        assert body["schema_version"] == LATEST_SCHEMA_VERSION
        assert body["contract_version"] == "v1"
    finally:
        db.close()


def _insert_v1_public(conn, iid: str, typed_output_type: str, typed_output: dict, skill: str) -> None:
    conn.execute(
        "INSERT INTO intelligence VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [iid, "run-1", skill, "1.0.0", "deterministic", "pipeline-runner-01", "public",
         "", "ALT-ORB-01", "1.1.0", "", None, "2026-12-15", "public", "PUBLIC_OBSERVATION",
         "[]", TS, VALID, "COMPLETE", "[]", "[]", "{}", json.dumps(typed_output),
         typed_output_type, "s", "[]", None, TS],
    )


def _v1_public_body(iid: str, typed_output_type: str, typed_output: dict, skill: str) -> dict:
    """The POST body that produced a pre-migration public row (stamped ALT-ORB-01)."""
    return {
        "intelligence_id": iid, "producer_run_id": "run-1", "skill_name": skill,
        "skill_version": "1.0.0", "model_id": "deterministic",
        "context": {"installation_id": "pipeline-runner-01", "environment": "public",
                    "account_ref": "", "strategy_id": "ALT-ORB-01", "strategy_version": "1.1.0",
                    "config_digest": "", "session_id": None, "session_date": "2026-12-15",
                    "data_feed": "public", "source_type": "PUBLIC_OBSERVATION"},
        "input_snapshot_ids": [], "as_of": "2026-12-15T14:00:00Z",
        "valid_until": "2099-01-01T00:00:00Z", "status": "COMPLETE", "evidence": [],
        "findings": [], "metrics": {}, "typed_output": typed_output,
        "typed_output_type": typed_output_type, "summary": "s", "limitations": [],
    }


_V1_REGIME = {"direction": "BULLISH", "structure": "TRENDING", "volatility": "NORMAL",
              "methodology_id": "m", "methodology_version": "1", "observation_window_days": 10,
              "quantitative_features": {}, "evidence_ids": []}
_V1_SCAN = {"session_date": "2026-12-15", "scan_time": "2026-12-15T13:00:00Z", "total_scanned": 1,
            "candidates": [{"symbol": "PLAY", "close": 6.0, "gap_pct": 7.0, "rank": 1,
                            "static_eligible": True}]}


@pytest.mark.asyncio
async def test_migration_4_makes_existing_public_market_records_strategy_neutral(tmp_path):
    """Deploy day: rows stamped ALT-ORB-01 before migration 4 are re-stamped __market__
    with recomputed digests, so the ORB worker still finds them, the pipeline's replay is
    idempotent (no 409) and its open-time refresh can supersede them."""
    from httpx import ASGITransport, AsyncClient

    from alt_agi.main import app
    from alt_agi.storage.duckdb_database import set_duck

    path = str(tmp_path / "intelligence.duckdb")
    _make_v1_file(path)
    conn = duckdb.connect(path)
    _insert_v1_public(conn, "market-regime-2026-12-15", "MarketRegimeAssessment", _V1_REGIME, "market-regime")
    _insert_v1_public(conn, "premarket-scan-2026-12-15", "PremktScanResult", _V1_SCAN, "premarket-scan")
    _insert_v1_public(conn, "catalyst-research-2026-12-15-x", "CatalystAssessment",
                      {"catalysts": []}, "catalyst-research")
    conn.close()

    db = DuckDatabase(path)
    db.connect()
    set_duck(db)
    try:
        assert db.schema_version == LATEST_SCHEMA_VERSION >= 4
        strat = dict(db._db.execute("SELECT intelligence_id, strategy_id FROM intelligence").fetchall())
        assert strat == {
            "intel-v1": "ALT-ORB-01",                        # PAPER_ACTUAL: strategy-scoped, untouched
            "market-regime-2026-12-15": "__market__",
            "premarket-scan-2026-12-15": "__market__",
            "catalyst-research-2026-12-15-x": "ALT-ORB-01",  # strategy-specific type, untouched
        }
        idx = {r[0] for r in db._db.execute("SELECT index_name FROM duckdb_indexes()").fetchall()}
        assert {"idx_quarantine_type_id", "idx_intel_strategy_type_recorded"} <= idx

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            # ORB worker's unchanged queries
            r = await c.get("/v1/intelligence", params={
                "typed_output_type": "MarketRegimeAssessment", "strategy_id": "ALT-ORB-01",
                "environment": "paper", "exclude_expired": "true", "exclude_fixtures": "true"})
            assert r.status_code == 200, r.text
            assert sorted(i["intelligence_id"] for i in r.json()["items"]) == [
                "intel-v1", "market-regime-2026-12-15"]
            r = await c.get("/v1/intelligence", params={
                "typed_output_type": "MarketRegimeAssessment", "strategy_id": "ALT-ORB-02",
                "environment": "paper"})
            assert [i["intelligence_id"] for i in r.json()["items"]] == ["market-regime-2026-12-15"]
            r = await c.get("/v1/premarket-scan", params={"session_date": "2026-12-15"})
            assert [x["symbol"] for x in r.json()["candidates"]] == ["PLAY"]
            # Replaying the original body (still stamped ALT-ORB-01) is idempotent, not a 409.
            for args in (("market-regime-2026-12-15", "MarketRegimeAssessment", _V1_REGIME, "market-regime"),
                         ("premarket-scan-2026-12-15", "PremktScanResult", _V1_SCAN, "premarket-scan")):
                r = await c.post("/v1/intelligence", json=_v1_public_body(*args))
                assert r.status_code == 201 and r.json()["created"] is False, r.text
            # The open-time refresh supersedes the migrated record.
            refresh = {**_v1_public_body("market-regime-2026-12-15-open", "MarketRegimeAssessment",
                                         _V1_REGIME, "market-regime"),
                       "supersedes_id": "market-regime-2026-12-15"}
            refresh["context"] = {**refresh["context"], "strategy_id": "__market__"}
            assert (await c.post("/v1/intelligence", json=refresh)).status_code == 201
            r = await c.get("/v1/intelligence", params={
                "typed_output_type": "MarketRegimeAssessment", "strategy_id": "ALT-ORB-02",
                "environment": "paper"})
            assert [i["intelligence_id"] for i in r.json()["items"]] == ["market-regime-2026-12-15-open"]
    finally:
        db.close()

    # Re-running migration 4 is a no-op (idempotent)
    from alt_agi.storage.duckdb_database import _migration_4_market_wide_and_pit
    conn = duckdb.connect(path)
    before = conn.execute("SELECT intelligence_id, strategy_id, content_digest FROM intelligence ORDER BY 1").fetchall()
    _migration_4_market_wide_and_pit(conn)
    assert conn.execute(
        "SELECT intelligence_id, strategy_id, content_digest FROM intelligence ORDER BY 1").fetchall() == before
    conn.close()


@pytest.mark.asyncio
async def test_migration_8_makes_event_risk_records_market_wide(tmp_path):
    """EventCalendar / EligibilityAssessment rows stamped with a concrete strategy are
    re-stamped __market__ (with recomputed digests) by migration 8."""
    from alt_agi.storage.digests import intelligence_digest

    path = str(tmp_path / "intelligence.duckdb")
    _make_v1_file(path)
    conn = duckdb.connect(path)
    _insert_v1_public(conn, "event-calendar-2026-12-15", "EventCalendar", {}, "event-calendar")
    _insert_v1_public(conn, "eligibility-2026-12-15", "EligibilityAssessment", {}, "eligibility")
    conn.close()

    db = DuckDatabase(path)
    db.connect()
    try:
        assert db.schema_version == LATEST_SCHEMA_VERSION >= 8
        cur = db._db.execute("SELECT * FROM intelligence WHERE intelligence_id LIKE 'e%-2026-12-15'")
        cols = [d[0] for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
        assert {r["intelligence_id"]: r["strategy_id"] for r in rows} == {
            "event-calendar-2026-12-15": "__market__", "eligibility-2026-12-15": "__market__"}
        for r in rows:
            assert r["content_digest"] == intelligence_digest(r)
    finally:
        db.close()
