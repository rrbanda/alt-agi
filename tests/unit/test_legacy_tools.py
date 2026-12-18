"""Behaviour pins for code with no other test coverage that is still reachable:

- ``alt_agi/client.py`` — used by the ``alt-agi health|skills|fixture-import`` CLI commands.
- ``alt_agi/storage/migrate_sqlite.py`` / ``verify_migration.py`` — documented one-way
  legacy SQLite → DuckDB tools (``python -m alt_agi.storage.migrate_sqlite``).

Kept (not dead): each has a documented entry point. These tests pin their behaviour so
a refactor that breaks them is visible.
"""
from __future__ import annotations

import json
import sqlite3

import httpx
import pytest

from alt_agi import client as client_mod
from alt_agi.client import IntelligenceClient
from alt_agi.storage.migrate_sqlite import migrate
from alt_agi.storage.verify_migration import verify


# ── IntelligenceClient ──────────────────────────────────────────────────────

@pytest.fixture
def recorded(monkeypatch):
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"status": "ok", "path": request.url.path})

    real = httpx.AsyncClient

    def factory(*args, **kwargs):
        return real(*args, transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(client_mod.httpx, "AsyncClient", factory)
    return calls


async def test_client_methods_hit_expected_routes(recorded):
    c = IntelligenceClient(base_url="http://agi:8090/", api_token="tok")
    assert (await c.health())["status"] == "ok"
    await c.list_skills()
    await c.create_snapshot({"snapshot_id": "s"})
    await c.get_snapshot("s1")
    await c.create_intelligence({"intelligence_id": "i"})
    await c.list_intelligence(strategy_id="X", environment=None)
    await c.run_market_analytics({})
    await c.run_ranking({})
    await c.run_performance({})
    await c.create_experiment({})
    await c.add_experiment_result("e1", {})
    got = [(r.method, r.url.path) for r in recorded]
    assert got == [
        ("GET", "/health"), ("GET", "/v1/skills"), ("POST", "/v1/snapshots"),
        ("GET", "/v1/snapshots/s1"), ("POST", "/v1/intelligence"), ("GET", "/v1/intelligence"),
        ("POST", "/v1/analytics/market"), ("POST", "/v1/analytics/ranking"),
        ("POST", "/v1/analytics/performance"), ("POST", "/v1/experiments"),
        ("POST", "/v1/experiments/e1/results"),
    ]
    assert "authorization" not in recorded[0].headers            # /health is unauthenticated
    assert recorded[1].headers["authorization"] == "Bearer tok"
    assert dict(recorded[5].url.params) == {"strategy_id": "X"}  # None params dropped


async def test_client_without_token_sends_no_auth_header(recorded):
    await IntelligenceClient(base_url="http://agi", api_token="").list_skills()
    assert "authorization" not in recorded[0].headers


# ── legacy SQLite → DuckDB migration ────────────────────────────────────────

_TS = "2026-01-02T14:30:00Z"


def _legacy_sqlite(path) -> None:
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE snapshots (snapshot_id TEXT, snapshot_type TEXT, installation_id TEXT, "
        "environment TEXT, account_ref TEXT, strategy_id TEXT, strategy_version TEXT, "
        "config_digest TEXT, session_id TEXT, session_date TEXT, data_feed TEXT, source_type TEXT, "
        "quality TEXT, content_digest TEXT, observed_at TEXT, available_at TEXT, recorded_at TEXT, "
        "payload_json TEXT, limitations_json TEXT, source_ref TEXT)")
    con.execute(
        "CREATE TABLE intelligence (intelligence_id TEXT, producer_run_id TEXT, skill_name TEXT, "
        "skill_version TEXT, model_id TEXT, installation_id TEXT, environment TEXT, account_ref TEXT, "
        "strategy_id TEXT, strategy_version TEXT, config_digest TEXT, session_id TEXT, "
        "session_date TEXT, data_feed TEXT, source_type TEXT, input_snapshot_ids_json TEXT, "
        "as_of TEXT, valid_until TEXT, status TEXT, evidence_json TEXT, findings_json TEXT, "
        "metrics_json TEXT, typed_output_json TEXT, typed_output_type TEXT, summary TEXT, "
        "limitations_json TEXT, supersedes_id TEXT, recorded_at TEXT)")
    con.execute("CREATE TABLE experiments (experiment_id TEXT, hypothesis TEXT, spec_json TEXT, "
                "created_at TEXT, recorded_at TEXT)")
    con.execute("CREATE TABLE experiment_results (result_id TEXT, experiment_id TEXT, "
                "source_type TEXT, result_json TEXT, recorded_at TEXT)")
    con.execute("INSERT INTO snapshots VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", [
        "snap-1", "MARKET", "inst", "paper", "acct", "ALT-ORB-01", "1.0", "cfg", None,
        "2026-01-02", "iex", "PAPER_ACTUAL", "COMPLETE", "digest-1", _TS, _TS, _TS,
        json.dumps({"x": 1}), None, None])
    common = ["run", "market-regime", "1.0", "deterministic", "inst", "paper", "acct", "ALT-ORB-01",
              "1.0", "cfg", None, "2026-01-02", "iex", "PAPER_ACTUAL", "[]"]
    con.execute("INSERT INTO intelligence VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ["intel-ok", *common, _TS, "2026-01-02T20:00:00Z", "COMPLETE", "[]", "[]", "{}",
                 "{}", "MarketRegimeAssessment", "s", "[]", None, _TS])
    con.execute("INSERT INTO intelligence VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ["intel-bad", *common, _TS, _TS, "COMPLETE", "[]", "[]", "{}",
                 "{}", "MarketRegimeAssessment", "s", "[]", None, _TS])
    con.execute("INSERT INTO experiments VALUES (?,?,?,?,?)", ["exp-1", "h", "{}", _TS, _TS])
    con.execute("INSERT INTO experiment_results VALUES (?,?,?,?,?)",
                ["res-1", "exp-1", "HISTORICAL_REPLAY", "{}", _TS])
    con.commit()
    con.close()


def test_migrate_and_verify_round_trip(tmp_path):
    src, dst = tmp_path / "legacy.db", tmp_path / "out.duckdb"
    _legacy_sqlite(src)

    dry = migrate(str(src), str(dst), dry_run=True)
    assert dry["snapshots"]["migrated"] == 1 and dry["intelligence"]["migrated"] == 2

    report = migrate(str(src), str(dst))
    assert report["snapshots"] == {"migrated": 1, "skipped": 0, "errors": []}
    assert report["intelligence"]["migrated"] == 2 and report["intelligence"]["errors"] == []
    assert report["intelligence"]["audit_only"] == [
        "intel-bad: valid_until <= as_of (contract violation — historical audit only)"]
    assert report["experiments"] == {"migrated": 2, "skipped": 0, "errors": []}

    again = migrate(str(src), str(dst))                       # idempotent
    assert again["snapshots"]["skipped"] == 1 and again["intelligence"]["skipped"] == 2
    assert again["experiments"]["skipped"] == 1

    v = verify(str(src), str(dst))
    assert v["summary"] == {
        "snapshots_verified": 1, "snapshots_mismatches": 0, "snapshots_missing": 0,
        "intelligence_verified": 2, "intelligence_mismatches": 0, "intelligence_missing": 0,
    }


def test_migrate_and_verify_missing_inputs(tmp_path):
    assert "SQLite source not found" in migrate(str(tmp_path / "nope.db"), str(tmp_path / "x.duckdb"))["error"]
    assert "SQLite not found" in verify(str(tmp_path / "nope.db"), str(tmp_path / "x.duckdb"))["error"]
    (tmp_path / "s.db").touch()
    assert "DuckDB not found" in verify(str(tmp_path / "s.db"), str(tmp_path / "x.duckdb"))["error"]
