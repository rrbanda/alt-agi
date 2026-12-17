"""Security/ops hardening: role-principal confinement, CANDIDATES snapshot provenance
(snapshots.produced_by, migration 17), /mcp agent-only in production, request body limits,
the scheduled retention purge and DB volume gauges."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone

import httpx
import pytest
import pytest_asyncio

from alt_agi.config import settings
from alt_agi.main import app
from alt_agi.storage.duckdb_database import DuckDatabase, set_duck

RUNNER_TOK = "runner-token-0123456789abcdef"
PROMOTER_TOK = "promoter-token-0123456789abcdef"
FILER_TOK = "issue-filer-token-0123456789abcdef"
WRITER_TOK = "writer-token-0123456789abcdef"
PIPE_TOK = "pipeline-token-0123456789abcdef"
READ_TOK = "dashboard-token-0123456789abcdef"
HERMES_TOK = "hermes-token-0123456789abcdef"
ADMIN_TOK = "operator-token-0123456789abcdef"
TOKENS = [
    {"name": "experiment-runner", "token": RUNNER_TOK, "scopes": ["write"]},
    {"name": "experiment-promoter", "token": PROMOTER_TOK, "scopes": ["write"]},
    {"name": "issue-filer", "token": FILER_TOK, "scopes": ["write"]},
    {"name": "writer", "token": WRITER_TOK, "scopes": ["write"]},
    {"name": "pipeline", "token": PIPE_TOK, "scopes": ["write"]},
    {"name": "dashboard", "token": READ_TOK, "scopes": ["read"]},
    {"name": "hermes", "token": HERMES_TOK, "scopes": ["write"]},
    {"name": "operator", "token": ADMIN_TOK, "scopes": ["admin"]},
]


def H(tok: str) -> dict:
    return {"Authorization": f"Bearer {tok}"}


@pytest.fixture(autouse=True)
def auth_on(monkeypatch):
    monkeypatch.setattr(settings, "ENVIRONMENT", "development")
    monkeypatch.setattr(settings, "API_TOKENS", json.dumps(TOKENS))
    monkeypatch.setattr(settings, "API_TOKEN", "")
    monkeypatch.setattr(settings, "PIPELINE_API_TOKEN", PIPE_TOK)
    monkeypatch.setattr(settings, "DETERMINISTIC_PRODUCERS", "pipeline")
    monkeypatch.setattr(settings, "AGENT_PRINCIPALS", "hermes")
    monkeypatch.setattr(settings, "EXPERIMENT_RUNNER_PRINCIPALS", "experiment-runner")
    monkeypatch.setattr(settings, "EXPERIMENT_PROMOTER_PRINCIPALS", "experiment-promoter")
    monkeypatch.setattr(settings, "ISSUE_FILER_PRINCIPALS", "issue-filer")
    monkeypatch.setattr(settings, "CANDIDATE_SNAPSHOT_PRODUCERS", "pipeline,legacy-api-token,anonymous-test")
    monkeypatch.setattr(settings, "BACKEND_BASE_URL", "")
    monkeypatch.setattr(settings, "MCP_ENABLED", True)
    from alt_agi.api import ratelimit
    ratelimit.reset()


@pytest_asyncio.fixture
async def db():
    database = DuckDatabase(":memory:")
    await asyncio.get_event_loop().run_in_executor(None, database.connect)
    set_duck(database)
    yield database
    database.close()


@pytest_asyncio.fixture
async def client(db):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c


def _snap(snap_id: str, snapshot_type: str = "CANDIDATES") -> dict:
    return {
        "snapshot_id": snap_id, "snapshot_type": snapshot_type,
        "context": {"installation_id": "it", "environment": "paper", "account_ref": "acct",
                    "strategy_id": "ALT-ORB-01", "strategy_version": "1.0.0", "config_digest": "cd",
                    "data_feed": "iex", "source_type": "PAPER_ACTUAL", "session_date": "2026-12-16"},
        "source_ref": "it", "observed_at": "2026-12-16T14:35:00Z", "available_at": "2026-12-16T14:35:00Z",
        "quality": "COMPLETE", "payload": {"candidates": [{"symbol": "NVDA"}]},
    }


def _forbidden_role(r: httpx.Response) -> bool:
    return r.status_code == 403 and r.json()["detail"]["error"] == "ROLE_PRINCIPAL_FORBIDDEN"


# ── H1: role confinement ──────────────────────────────────────────────────────

def test_role_allowlists():
    from alt_agi.api.auth import role_allows
    runner, promoter, filer = (frozenset({r}) for r in ("experiment-runner", "experiment-promoter", "issue-filer"))
    assert role_allows(runner, "PUT", "/v1/experiments/catalog")
    assert role_allows(runner, "POST", "/v1/experiments/claim")
    assert role_allows(runner, "POST", "/v1/experiments/exp-1/runner-result")
    assert role_allows(runner, "POST", "/v1/experiments/exp-1/runner-failure/")
    assert role_allows(runner, "GET", "/v1/experiments/exp-1")
    assert role_allows(runner, "GET", "/v1/experiments")
    assert not role_allows(runner, "POST", "/v1/experiments")
    assert not role_allows(runner, "POST", "/v1/snapshots")
    assert not role_allows(runner, "GET", "/v1/intelligence")
    assert not role_allows(runner, "POST", "/v1/experiments/exp-1/promotion-pr")
    assert not role_allows(runner, "POST", "/v1/experiments/exp-1/results")
    assert role_allows(promoter, "GET", "/v1/experiments/promotions")
    assert role_allows(promoter, "GET", "/v1/experiments/reversals")
    assert role_allows(promoter, "GET", "/v1/experiments/exp-1")
    for suffix in ("promotion-pr", "promotion-status", "reversal-pr", "reversal-status"):
        assert role_allows(promoter, "POST", f"/v1/experiments/exp-1/{suffix}")
    assert not role_allows(promoter, "POST", "/v1/experiments/claim")
    assert not role_allows(promoter, "POST", "/v1/experiments/exp-1/promotion")   # admin override
    assert not role_allows(promoter, "GET", "/v1/experiments/exp-1/extra")
    assert role_allows(filer, "GET", "/v1/agent/findings/escalations")
    assert role_allows(filer, "GET", "/v1/agent/findings")
    assert role_allows(filer, "GET", "/v1/agent/findings/f-1")
    assert role_allows(filer, "POST", "/v1/agent/findings/f-1/issue-filed")
    assert role_allows(filer, "POST", "/v1/agent/findings/f-1/issue-state")
    assert not role_allows(filer, "POST", "/v1/agent/findings/f-1/review")
    assert not role_allows(filer, "GET", "/v1/agent/runs")
    assert not role_allows(filer, "GET", "/metrics")


async def test_runner_token_cannot_inject_candidates_or_read_intelligence(client):
    r = await client.post("/v1/snapshots", json=_snap("snap-evil"), headers=H(RUNNER_TOK))
    assert _forbidden_role(r)
    assert _forbidden_role(await client.get("/v1/intelligence", params={"environment": "live"},
                                            headers=H(RUNNER_TOK)))
    assert _forbidden_role(await client.post("/v1/experiments", json={"experiment_id": "x"},
                                             headers=H(RUNNER_TOK)))
    assert _forbidden_role(await client.get("/metrics", headers=H(RUNNER_TOK)))
    # its own endpoints pass the confinement (whatever the endpoint then answers)
    assert (await client.get("/v1/experiments", headers=H(RUNNER_TOK))).status_code == 200
    assert not _forbidden_role(await client.post("/v1/experiments/claim", json={}, headers=H(RUNNER_TOK)))


async def test_promoter_and_issue_filer_confined(client):
    assert (await client.get("/v1/experiments/promotions", headers=H(PROMOTER_TOK))).status_code == 200
    assert _forbidden_role(await client.post("/v1/experiments/claim", json={}, headers=H(PROMOTER_TOK)))
    assert _forbidden_role(await client.post("/v1/snapshots", json=_snap("s1"), headers=H(PROMOTER_TOK)))
    assert _forbidden_role(await client.get("/v1/snapshots", headers=H(FILER_TOK)))
    assert _forbidden_role(await client.get("/v1/experiments", headers=H(FILER_TOK)))
    r = await client.get("/v1/agent/findings/escalations", headers=H(FILER_TOK))
    assert not _forbidden_role(r) and r.status_code == 200


async def test_non_role_principals_unaffected(client):
    assert (await client.post("/v1/snapshots", json=_snap("s-writer"), headers=H(WRITER_TOK))).status_code == 201
    assert (await client.get("/v1/snapshots", headers=H(READ_TOK))).status_code == 200


# ── H1 defense in depth: snapshots.produced_by + trusted CANDIDATES ───────────

async def test_snapshot_produced_by_is_the_authenticated_principal(client):
    assert (await client.post("/v1/snapshots", json=_snap("s-pb"), headers=H(WRITER_TOK))).status_code == 201
    r = await client.get("/v1/snapshots/s-pb", headers=H(READ_TOK))
    assert r.json()["produced_by"] == "writer"
    # an idempotent replay by another principal neither conflicts nor re-stamps
    r = await client.post("/v1/snapshots", json=_snap("s-pb"), headers=H(PIPE_TOK))
    assert r.status_code == 201 and r.json()["created"] is False
    assert (await client.get("/v1/snapshots/s-pb", headers=H(READ_TOK))).json()["produced_by"] == "writer"


async def test_backend_import_stamps_pipeline_or_caller(db):
    from alt_agi.api.imports import store_backend_snapshots
    from alt_agi.storage.duckdb_repositories import SnapshotRepo
    await store_backend_snapshots([_snap("imp-1")])
    await store_backend_snapshots([_snap("imp-2")], produced_by="operator")
    repo = SnapshotRepo(db)
    assert (await repo.get_by_id("imp-1"))["produced_by"] == "pipeline"
    assert (await repo.get_by_id("imp-2"))["produced_by"] == "operator"


def test_candidate_snapshot_trust_rules():
    from alt_agi.api.provenance import candidate_snapshot_producers, candidate_snapshot_trusted
    producers = candidate_snapshot_producers()
    assert {"pipeline", "operator"} <= producers          # pipeline principal + admin principals
    assert not producers & {"experiment-runner", "experiment-promoter", "issue-filer", "hermes", "writer"}
    cutoff = "2026-12-17T00:00:00+00:00"
    ok = lambda s: candidate_snapshot_trusted(s, producers=producers, legacy_cutoff=cutoff)  # noqa: E731
    assert ok({"produced_by": "pipeline"})
    assert not ok({"produced_by": "writer"})
    assert not ok({"produced_by": "experiment-runner"})
    assert ok({"produced_by": None, "recorded_at": "2026-12-16T14:00:00Z"})     # legacy row
    assert not ok({"produced_by": None, "recorded_at": "2026-12-17T14:00:00Z"})  # NULL after migration
    assert not candidate_snapshot_trusted({"produced_by": None, "recorded_at": "2026-12-16T14:00:00Z"},
                                          producers=producers, legacy_cutoff=None)


async def test_pipeline_ignores_candidates_from_untrusted_producers(client, monkeypatch):
    """A write-scoped non-producer posts CANDIDATES; the pipeline's listing drops it."""
    from alt_agi.pipeline import runner
    assert (await client.post("/v1/snapshots", json=_snap("c-evil"), headers=H(WRITER_TOK))).status_code == 201
    assert (await client.post("/v1/snapshots", json=_snap("c-pipe"), headers=H(PIPE_TOK))).status_code == 201
    real = httpx.AsyncClient
    monkeypatch.setattr(runner.httpx, "AsyncClient",
                        lambda *a, **k: real(transport=httpx.ASGITransport(app=app), **k))
    snaps = await runner._list_candidate_snapshots("http://test", H(PIPE_TOK), "2026-12-16")
    assert [s["snapshot_id"] for s in snaps] == ["c-pipe"]


def test_migration_17_upgrades_a_version_16_file(monkeypatch):
    import duckdb

    from alt_agi.storage import duckdb_database as dd
    conn = duckdb.connect(":memory:")
    monkeypatch.setattr(dd, "MIGRATIONS", [m for m in dd.MIGRATIONS if m[0] <= 16])
    monkeypatch.setattr(dd, "LATEST_SCHEMA_VERSION", 16)
    assert dd.apply_schema(conn) == 16
    conn.execute("INSERT INTO snapshots (snapshot_id, snapshot_type, installation_id, environment, "
                 "account_ref, strategy_id, strategy_version, config_digest, data_feed, source_type, "
                 "quality, content_digest, observed_at, available_at, recorded_at, payload) VALUES "
                 "('old', 'CANDIDATES', 'i', 'paper', 'a', 's', 'v', 'c', 'iex', 'PAPER_ACTUAL', "
                 "'COMPLETE', 'd', now(), now(), now() - INTERVAL 1 DAY, '{}')")
    monkeypatch.undo()
    assert dd.apply_schema(conn) == dd.LATEST_SCHEMA_VERSION
    assert conn.execute("SELECT produced_by FROM snapshots WHERE snapshot_id='old'").fetchone() == (None,)
    since = conn.execute("SELECT value FROM metadata WHERE key=?", [dd.SNAPSHOT_PRODUCED_BY_SINCE_KEY]).fetchone()
    assert since and datetime.fromisoformat(since[0]) <= datetime.now(timezone.utc)
    dd._migration_17_snapshot_produced_by(conn)             # idempotent
    assert conn.execute("SELECT value FROM metadata WHERE key=?",
                        [dd.SNAPSHOT_PRODUCED_BY_SINCE_KEY]).fetchone() == since


# ── L3: startup checks ────────────────────────────────────────────────────────

def test_role_principal_startup_checks(monkeypatch):
    from alt_agi.api.auth import configured_tokens
    from alt_agi.main import _experiment_role_problems
    assert _experiment_role_problems(configured_tokens()) == []
    bad = [dict(t) for t in TOKENS]
    bad[0]["scopes"] = ["admin"]          # experiment-runner as admin
    bad[2]["scopes"] = ["read"]           # issue-filer read-only
    monkeypatch.setattr(settings, "API_TOKENS", json.dumps(bad))
    problems = _experiment_role_problems(configured_tokens())
    assert any("['experiment-runner', 'issue-filer'] must hold exactly the write scope" in p for p in problems)
    monkeypatch.setattr(settings, "API_TOKENS", json.dumps(TOKENS))
    monkeypatch.setattr(settings, "CANDIDATE_SNAPSHOT_PRODUCERS", "pipeline,experiment-runner")
    assert any("CANDIDATE_SNAPSHOT_PRODUCERS" in p for p in _experiment_role_problems(configured_tokens()))


# ── L1: /mcp agent principals only in production ──────────────────────────────

async def test_mcp_requires_agent_principal_in_production(db, monkeypatch):
    from alt_agi.mcp_server.asgi import mcp_lifespan
    async with mcp_lifespan():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
            hdr = {"Accept": "application/json, text/event-stream"}
            # development: any read principal may connect (unchanged)
            assert (await c.post("/mcp", json=body, headers={**hdr, **H(READ_TOK)})).status_code != 403
            monkeypatch.setattr(settings, "ENVIRONMENT", "production")
            for tok in (READ_TOK, WRITER_TOK, RUNNER_TOK, ADMIN_TOK):
                r = await c.post("/mcp", json=body, headers={**hdr, **H(tok)})
                assert r.status_code == 403 and "AGENT_PRINCIPAL_REQUIRED" in r.text
            assert (await c.post("/mcp", json=body, headers={**hdr, **H(HERMES_TOK)})).status_code != 403


# ── L4: request body limits ───────────────────────────────────────────────────

async def test_request_body_limits(client, monkeypatch):
    monkeypatch.setattr(settings, "MAX_REQUEST_BODY_BYTES", 4096)
    monkeypatch.setattr(settings, "MAX_LARGE_REQUEST_BODY_BYTES", 65536)
    big = {"experiment_id": "x", "pad": "x" * 8000}
    r = await client.post("/v1/experiments", json=big, headers=H(WRITER_TOK))
    assert r.status_code == 413 and r.json()["detail"]["error"] == "REQUEST_TOO_LARGE"
    # chunked (no Content-Length) is counted too
    payload = json.dumps(big).encode()

    async def chunks():
        for i in range(0, len(payload), 1000):
            yield payload[i:i + 1000]
    r = await client.post("/v1/experiments", content=chunks(),
                          headers={**H(WRITER_TOK), "Content-Type": "application/json"})
    assert r.status_code == 413
    # bulk endpoints get the large limit
    snap = _snap("s-big")
    snap["payload"]["pad"] = "x" * 8000
    assert (await client.post("/v1/snapshots", json=snap, headers=H(WRITER_TOK))).status_code == 201
    snap = _snap("s-huge")
    snap["payload"]["pad"] = "x" * 70000
    assert (await client.post("/v1/snapshots", json=snap, headers=H(WRITER_TOK))).status_code == 413


def test_body_limit_paths():
    from alt_agi.api.bodylimit import body_limit
    small, large = settings.MAX_REQUEST_BODY_BYTES, settings.MAX_LARGE_REQUEST_BODY_BYTES
    assert body_limit("/v1/experiments/exp-1/runner-result") == large
    assert body_limit("/v1/experiments/catalog") == large
    assert body_limit("/v1/snapshots") == large
    assert body_limit("/v1/experiments/claim") == small
    assert body_limit("/mcp") == small


# ── M1: scheduled purge + DB volume gauges ────────────────────────────────────

async def test_scheduled_purge_deletes_and_records_metrics(db, monkeypatch):
    from alt_agi import observability
    from alt_agi.ops.purge import scheduled_purge
    from alt_agi.storage.duckdb_repositories import SnapshotRepo
    snap = _snap("fx-old", snapshot_type="MARKET")
    snap["context"]["source_type"] = "SYNTHETIC_FIXTURE"
    from alt_agi.api.snapshots import snapshot_row
    await SnapshotRepo(db).insert(snapshot_row(snap))
    await db.run_async(lambda: db._db.execute(
        "UPDATE snapshots SET recorded_at = now() - INTERVAL 30 DAY WHERE snapshot_id='fx-old'"))
    before = observability.PURGE_RUNS.labels(outcome="success")._value.get()
    result = await scheduled_purge(db)
    assert result["dry_run"] is False and result["total_deleted"] >= 1
    assert await SnapshotRepo(db).get_by_id("fx-old") is None
    assert observability.PURGE_RUNS.labels(outcome="success")._value.get() == before + 1
    assert observability.PURGE_LAST_SUCCESS._value.get() > 0


def test_purge_schedule_defaults_and_validation():
    from alt_agi.config import Settings
    s = Settings(_env_file=None)
    assert s.PURGE_SCHEDULE_ENABLED is True and s.PURGE_SCHEDULE_TIME_ET == "16:45"
    assert s.BACKUP_SCHEDULE_TIME_ET < s.PURGE_SCHEDULE_TIME_ET      # after the backup
    assert s.MAX_REQUEST_BODY_BYTES == 2 * 1024 * 1024
    assert s.EVIDENCE_MAX_RUN_PAYLOAD_BYTES == 10_000_000
    with pytest.raises(ValueError):
        Settings(_env_file=None, PURGE_SCHEDULE_TIME_ET="25:00")
    from alt_agi.storage.backup import next_backup_at
    # Friday 2026-12-18 after 16:45 ET → next slot Monday 2026-12-21 16:45 ET (21:45 UTC)
    nxt = next_backup_at(datetime(2026, 12, 18, 22, 0, tzinfo=timezone.utc), "16:45")
    assert nxt == datetime(2026, 12, 21, 21, 45, tzinfo=timezone.utc)


def test_db_disk_usage(tmp_path):
    from alt_agi.ops.freshness import db_disk_usage
    f = tmp_path / "x.duckdb"
    f.write_bytes(b"a" * 1000)
    (tmp_path / "x.duckdb.wal").write_bytes(b"b" * 24)
    u = db_disk_usage(str(f))
    assert u["file_bytes"] == 1024 and u["volume_bytes"] > 0 and u["free_bytes"] > 0
    assert db_disk_usage(str(f), 5000)["volume_bytes"] == 5000
    assert db_disk_usage(":memory:") is None
