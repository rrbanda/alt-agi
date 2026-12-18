"""Schema upgrade characterization.

``tests/fixtures/schema/schema_v18.json`` is the schema (tables, columns, defaults,
nullability, indexes, constraints, metadata keys) that the pre-refactor migration code
(origin/main e71597e, in-module migrations) produced at version 18;
``v1_upgrade_rows_v18.json`` is every row of a populated schema-1 file after that code
upgraded it to 18. The frozen ``storage/migrations`` chain must produce exactly the same —
from a fresh file, from a schema-1 file, and when an existing version-18 file is reopened.
Only migrations <= 18 are applied, so later migrations do not invalidate the reference.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import pytest

from alt_agi.storage import duckdb_database as dd
from tests.integration.test_migrations import TS, VALID, _make_v1_file

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "schema"
REFERENCE_VERSION = 18


def _schema(conn: duckdb.DuckDBPyConnection) -> dict:
    q = conn.execute
    return {
        "tables": [
            r[0]
            for r in q("SELECT table_name FROM duckdb_tables() WHERE schema_name='main' ORDER BY table_name").fetchall()
        ],
        "columns": [
            list(map(str, r))
            for r in q(
                "SELECT table_name, column_index, column_name, data_type, column_default, is_nullable "
                "FROM duckdb_columns() WHERE schema_name='main' ORDER BY table_name, column_index"
            ).fetchall()
        ],
        "indexes": [
            list(map(str, r))
            for r in q(
                "SELECT table_name, index_name, is_unique, sql FROM duckdb_indexes() "
                "WHERE schema_name='main' ORDER BY table_name, index_name"
            ).fetchall()
        ],
        "constraints": [
            list(map(str, r))
            for r in q(
                "SELECT table_name, constraint_type, constraint_column_names FROM duckdb_constraints() "
                "WHERE schema_name='main' ORDER BY table_name, constraint_type, constraint_column_names::VARCHAR"
            ).fetchall()
        ],
        "metadata": [
            list(r)
            for r in q(
                "SELECT key, CASE WHEN key LIKE '%_at' OR key LIKE '%_since' THEN '<ts>' ELSE value END "
                "FROM metadata ORDER BY key"
            ).fetchall()
        ],
    }


def _rows(conn: duckdb.DuckDBPyConnection) -> dict:
    out = {}
    for (t,) in conn.execute("SELECT table_name FROM duckdb_tables() WHERE schema_name='main' ORDER BY 1").fetchall():
        rows = [
            [v.astimezone(UTC).isoformat() if isinstance(v, datetime) else str(v) for v in r]
            for r in conn.execute(f"SELECT * FROM {t}").fetchall()
        ]
        if t == "metadata":
            rows = [[r[0], "<ts>"] if r[0].endswith(("_at", "_since")) else r for r in rows]
        out[t] = sorted(rows)
    return out


@pytest.fixture
def chain_to_reference(monkeypatch):
    monkeypatch.setattr(dd, "MIGRATIONS", [m for m in dd.MIGRATIONS if m[0] <= REFERENCE_VERSION])


def _open(path: str) -> dd.DuckDatabase:
    db = dd.DuckDatabase(path)
    db.connect()
    assert db.schema_version == REFERENCE_VERSION
    return db


def _reference(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text())


def test_fresh_file_matches_reference_schema(tmp_path, chain_to_reference):
    db = _open(str(tmp_path / "fresh.duckdb"))
    try:
        assert _schema(db._db) == _reference("schema_v18.json")
    finally:
        db.close()


def test_schema_1_file_upgrades_to_reference_schema_and_rows(tmp_path, chain_to_reference):
    path = str(tmp_path / "v1.duckdb")
    _make_v1_file(path)
    conn = duckdb.connect(path)
    # rows that exercise the data migrations (4 / 8 re-stamp + re-digest, 11 session_date)
    for iid, tot, st in (
        ("pub-regime", "MarketRegimeAssessment", "PUBLIC_OBSERVATION"),
        ("pub-cal", "EventCalendar", "PUBLIC_OBSERVATION"),
        ("quar", "MarketRegimeAssessment", "QUARANTINED_FIXTURE"),
    ):
        conn.execute(
            "INSERT INTO intelligence VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [iid, "", "market-regime", "1", "deterministic", "inst", "public", "acct", "ALT-ORB-01", "1", "cd",
             None, "2026-12-15", "iex", st, "[]", TS, VALID, "COMPLETE", "[]", "[]", "{}",
             json.dumps({"k": iid}), tot, "s", "[]", None, TS],
        )  # fmt: skip
    conn.execute(
        "INSERT INTO snapshots VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ["snap-to", "TRADE_OUTCOME", "inst", "paper", "acct", "ALT-ORB-01", "1", "cd", None, None, "iex",
         "PAPER_ACTUAL", "COMPLETE", "d", TS, TS, TS, json.dumps({"session_date": "2026-12-14"}), "[]", ""],
    )  # fmt: skip
    conn.close()
    db = _open(path)
    try:
        assert _schema(db._db) == _reference("schema_v18.json")
        assert _rows(db._db) == _reference("v1_upgrade_rows_v18.json")
    finally:
        db.close()


def test_existing_version_18_file_reopens_unchanged(tmp_path, chain_to_reference):
    path = str(tmp_path / "v18.duckdb")
    _open(path).close()
    db = _open(path)  # reopen: every migration is skipped, ops schema re-applied idempotently
    try:
        assert _schema(db._db) == _reference("schema_v18.json")
    finally:
        db.close()
