"""Agent tier: provenance enforcement, MCP tools (auth ON, scoped hermes token),
agent run orchestration/verification, post-close debrief scheduling, agent_runs API."""
from __future__ import annotations

import asyncio
import contextlib
import json
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import pytest
import pytest_asyncio
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from alt_agi.adapters.agent_harness import RunResult
from alt_agi.agent_tier import service
from alt_agi.config import settings
from alt_agi.main import app
from alt_agi.mcp_server.asgi import mcp_lifespan
from alt_agi.storage.agent_runs import AgentRunRepo
from alt_agi.storage.duckdb_database import LATEST_SCHEMA_VERSION, DuckDatabase, set_duck
from tests.integration.test_data_integrity import _intel

ET = ZoneInfo("America/New_York")
HERMES_TOK = "hermes-token-0123456789abcdef"
RESEARCH_TOK = "research-token-0123456789abcdef"
READ_TOK = "dashboard-token-0123456789abcdef"
ADMIN_TOK = "operator-token-0123456789abcdef"
PIPE_TOK = "pipeline-token-0123456789abcdef"
TOKENS = json.dumps([
    {"name": "hermes", "token": HERMES_TOK, "scopes": ["write"]},
    {"name": "researcher", "token": RESEARCH_TOK, "scopes": ["write"]},
    {"name": "dashboard", "token": READ_TOK, "scopes": ["read"]},
    {"name": "operator", "token": ADMIN_TOK, "scopes": ["admin"]},
    {"name": "pipeline", "token": PIPE_TOK, "scopes": ["write"]},
])


def H(tok: str) -> dict:
    return {"Authorization": f"Bearer {tok}"}


@pytest.fixture(autouse=True)
def auth_on(monkeypatch):
    monkeypatch.setattr(settings, "ENVIRONMENT", "development")
    monkeypatch.setattr(settings, "API_TOKENS", TOKENS)
    monkeypatch.setattr(settings, "API_TOKEN", "")
    monkeypatch.setattr(settings, "DETERMINISTIC_PRODUCERS", "pipeline")
    monkeypatch.setattr(settings, "AGENT_PRINCIPALS", "hermes")
    monkeypatch.setattr(settings, "AGENT_URL", "http://hermes.test:8642")
    monkeypatch.setattr(settings, "AGENT_API_KEY", "k")
    monkeypatch.setattr(settings, "MCP_ENABLED", True)   # tests that use /mcp enable it explicitly
    from alt_agi.api import ratelimit
    ratelimit.reset()
    service._active = None
    yield
    service._active = None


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


async def _activate(run_id: str = "agr_testrun0001", skill: str = "session-debrief") -> str:
    """Register an active agent run the way service.start_run does (without a gateway)."""
    from alt_agi.storage.duckdb_database import get_duck
    repo = AgentRunRepo(get_duck())
    await repo.create(run_id=run_id, skill=skill, trigger="test", args={}, session_date="2026-12-15",
                      requested_by="test")
    await repo.update(run_id, status="running")
    service._active = service.ActiveRun(run_id, skill, "agent:hermes-agent", "2026-12-15")
    return run_id


def _advisory(intel_id: str, run_id: str | None, **over) -> dict:
    body = _intel(intel_id, model_id="agent:hermes-agent", skill_name="session-debrief",
                  typed_output_type="AdvisoryAnalysis",
                  typed_output={"advisory_only": True, "analysis_kind": "SESSION_DEBRIEF"})
    body["producer_run_id"] = run_id or ""
    body.update(over)
    return body


# ── migration 7 ──────────────────────────────────────────────────────────────

async def test_migration_7_creates_agent_runs(db):
    assert LATEST_SCHEMA_VERSION >= 7
    cols = {r[0] for r in db._db.execute("DESCRIBE agent_runs").fetchall()}
    assert {"run_id", "harness_run_id", "skill", "trigger", "status", "started_at", "finished_at",
            "usage", "runtime", "tools_called", "skill_loaded", "verified", "error",
            "produced_record_ids"} <= cols


# ── provenance enforcement (REST) ────────────────────────────────────────────

async def test_non_deterministic_write_without_producer_run_id_is_422(client):
    body = _intel("r-norun", model_id="llm-x")
    body["producer_run_id"] = ""
    r = await client.post("/v1/intelligence", json=body, headers=H(RESEARCH_TOK))
    assert r.status_code == 422
    assert "producer_run_id is required" in r.text


async def test_deterministic_from_non_deterministic_producer_still_403(client):
    r = await client.post("/v1/intelligence", json=_intel("r-det"), headers=H(HERMES_TOK))
    assert r.status_code == 403


async def test_agent_write_requires_active_run(client):
    r = await client.post("/v1/intelligence", json=_advisory("a-1", None), headers=H(HERMES_TOK))
    assert r.status_code == 422 and "producer_run_id is required" in r.text
    r = await client.post("/v1/intelligence", json=_advisory("a-2", "agr_forged"), headers=H(HERMES_TOK))
    assert r.status_code == 422 and "not an active alt-agi agent run" in r.text
    run_id = await _activate()
    r = await client.post("/v1/intelligence", json=_advisory("a-3", run_id), headers=H(HERMES_TOK))
    assert r.status_code == 201, r.text
    # once the run finished, late writes with its id are refused
    from alt_agi.storage.duckdb_database import get_duck
    await AgentRunRepo(get_duck()).finish(run_id, status="completed")
    r = await client.post("/v1/intelligence", json=_advisory("a-4", run_id), headers=H(HERMES_TOK))
    assert r.status_code == 422


async def test_agent_cannot_publish_operational_types(client):
    run_id = await _activate()
    body = _intel("a-regime", model_id="agent:hermes-agent")
    body["producer_run_id"] = run_id
    r = await client.post("/v1/intelligence", json=body, headers=H(HERMES_TOK))
    assert r.status_code == 422
    assert "advisory typed outputs" in r.text


async def test_non_agent_cannot_cite_agent_run_id(client):
    run_id = await _activate("agr_activerun0001")
    r = await client.post("/v1/intelligence", json=_advisory("borrow-1", run_id), headers=H(RESEARCH_TOK))
    assert r.status_code == 422
    assert "only agent principals" in r.text
    # the active run's id is refused even when it does not look like an agr_ id
    service._active = service.ActiveRun("custom-run-7", "session-debrief", "agent:hermes-agent", None)
    r = await client.post("/v1/intelligence", json=_advisory("borrow-2", "custom-run-7"), headers=H(RESEARCH_TOK))
    assert r.status_code == 422
    # experiments follow the same rule
    exp = {"experiment_id": "exp-borrow", "hypothesis": "h", "baseline_strategy_id": "ALT-ORB-01",
           "created_at": "2026-12-15T21:00:00Z", "model_id": "llm-x", "producer_run_id": "agr_whatever"}
    r = await client.post("/v1/experiments", json=exp, headers=H(RESEARCH_TOK))
    assert r.status_code == 422
    # an ordinary run reference is fine for a non-agent principal
    r = await client.post("/v1/intelligence", json=_advisory("own-run", "research-run-1"), headers=H(RESEARCH_TOK))
    assert r.status_code == 201, r.text


async def test_agent_cannot_write_snapshots(client):
    from tests.integration.test_data_integrity import _snap
    await _activate()
    r = await client.post("/v1/snapshots", json=_snap("agent-snap"), headers=H(HERMES_TOK))
    assert r.status_code == 403
    assert r.json()["detail"]["error"] == "AGENT_WRITE_FORBIDDEN"
    r = await client.get("/v1/snapshots/agent-snap", headers=H(PIPE_TOK))
    assert r.status_code == 404
    # a non-agent write principal still can
    r = await client.post("/v1/snapshots", json=_snap("pipe-snap"), headers=H(PIPE_TOK))
    assert r.status_code == 201, r.text


async def test_agent_cannot_record_extractor_runs(client):
    from tests.integration.test_extractor_runs_api import _row
    r = await client.post("/v1/extractors/runs", json=_row("xr-agent"), headers=H(HERMES_TOK))
    assert r.status_code == 403
    assert r.json()["detail"]["error"] == "AGENT_WRITE_FORBIDDEN"
    r = await client.post("/v1/extractors/runs", json=_row("xr-pipe"), headers=H(PIPE_TOK))
    assert r.status_code == 201, r.text


async def test_agent_experiment_requires_active_run(client):
    exp = {"experiment_id": "exp-x", "hypothesis": "h", "baseline_strategy_id": "ALT-ORB-01",
           "created_at": "2026-12-15T21:00:00Z", "model_id": "agent:hermes-agent"}
    r = await client.post("/v1/experiments", json=exp, headers=H(HERMES_TOK))
    assert r.status_code == 422
    run_id = await _activate()
    r = await client.post("/v1/experiments", json={**exp, "producer_run_id": run_id}, headers=H(HERMES_TOK))
    assert r.status_code == 201, r.text


# ── MCP server (auth ON) ─────────────────────────────────────────────────────

@contextlib.asynccontextmanager
async def mcp_session(token: str | None):
    """MCP client session over streamable HTTP against the in-process ASGI app."""
    async with mcp_lifespan():
        headers = H(token) if token else {}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test",
                                     headers=headers) as http:
            async with streamable_http_client("http://test/mcp", http_client=http) as (r, w, _):
                async with ClientSession(r, w) as sess:
                    await sess.initialize()
                    yield sess


async def test_mcp_requires_token(db):
    async with mcp_lifespan():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            r = await c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                             headers={"Accept": "application/json, text/event-stream"})
            assert r.status_code == 401
            r = await c.post("/mcp", json={}, headers=H("not-a-valid-token-xxxxxxxx"))
            assert r.status_code == 401


async def test_mcp_flag_derived_from_agent_url(db, monkeypatch):
    """MCP_ENABLED unset → /mcp is served only when the agent tier is on (AGENT_URL)."""
    async with mcp_lifespan():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            monkeypatch.setattr(settings, "MCP_ENABLED", None)
            monkeypatch.setattr(settings, "AGENT_URL", "")
            assert (await c.post("/mcp", json={}, headers=H(HERMES_TOK))).status_code == 404
            monkeypatch.setattr(settings, "AGENT_URL", "http://hermes.test:8642")
            assert (await c.post("/mcp", json={})).status_code == 401      # served (auth first)
            monkeypatch.setattr(settings, "MCP_ENABLED", False)
            assert (await c.post("/mcp", json={}, headers=H(HERMES_TOK))).status_code == 404
            monkeypatch.setattr(settings, "AGENT_URL", "")
            monkeypatch.setattr(settings, "MCP_ENABLED", True)
            assert (await c.post("/mcp", json={})).status_code == 401


def test_mcp_enabled_default_is_unset():
    from alt_agi.config import Settings
    s = Settings(_env_file=None)
    assert s.MCP_ENABLED is None
    assert Settings(_env_file=None, MCP_ENABLED="").MCP_ENABLED is None


async def test_mcp_is_rate_limited_per_principal(db, monkeypatch):
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", True)
    monkeypatch.setattr(settings, "RATE_LIMIT_MCP", "2/minute")
    hdrs = {**H(HERMES_TOK), "Accept": "application/json, text/event-stream"}
    async with mcp_lifespan():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            codes = [(await c.post("/mcp", json={}, headers=hdrs)).status_code for _ in range(3)]
            assert codes[:2] != [429, 429] and codes[2] == 429
            r = await c.post("/mcp", json={}, headers=hdrs)
            assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1
            # another principal has its own budget
            assert (await c.post("/mcp", json={}, headers={**H(READ_TOK), "Accept": hdrs["Accept"]})
                    ).status_code != 429


async def test_mcp_lists_only_typed_tools(db):
    async with mcp_session(HERMES_TOK) as sess:
        names = {t.name for t in (await sess.list_tools()).tools}
        from alt_agi.mcp_server.server import TOOL_NAMES
        assert names == set(TOOL_NAMES)
        assert not any(n in names for n in ("http_request", "sql", "query", "execute"))


async def test_mcp_list_snapshots_accepts_every_snapshot_type(db):
    from alt_agi.contracts.core import SnapshotType
    async with mcp_session(HERMES_TOK) as sess:
        tool = next(t for t in (await sess.list_tools()).tools if t.name == "list_snapshots")
        enum = tool.inputSchema["properties"]["snapshot_type"]["enum"]
        assert sorted(enum) == sorted(t.value for t in SnapshotType)
        assert "UNIVERSE" in enum
        res = await sess.call_tool("list_snapshots", {"snapshot_type": "UNIVERSE"})
        assert not res.isError, res.content


async def test_mcp_write_tool_outside_run_fails(db):
    async with mcp_session(HERMES_TOK) as sess:
        res = await sess.call_tool("publish_session_debrief", {"session_date": "2026-12-15", "summary": "s"})
        assert res.isError
        assert "No active alt-agi agent run" in res.content[0].text


async def test_mcp_publish_debrief_stamps_provenance(db, client):
    run_id = await _activate()
    async with mcp_session(HERMES_TOK) as sess:
        res = await sess.call_tool("publish_session_debrief", {
            "session_date": "2026-12-15",
            "summary": "Two trades; both stopped out in the first 15 minutes.",
            "observations": [{"statement": "Both entries came within 2 minutes of the OR break",
                              "grounded_in": ["snap-exec-1"], "kind": "observation"}],
            "hypotheses": [{"statement": "A 5-minute confirmation filter reduces false breaks",
                            "test_plan": "replay last 60 sessions"}],
            "evidence": [{"source": "alt-agi:snapshot", "source_reference": "snap-exec-1",
                          "observed_at": "2026-12-15T20:30:00Z", "description": "EXECUTIONS snapshot"}],
            # an attempt to forge provenance is not part of the tool schema and is ignored
            "producer_run_id": "agr_forged", "supersedes_id": "some-deterministic-record",
        })
        assert not res.isError, res.content
        out = res.structuredContent
        assert out["producer_run_id"] == run_id and out["created"] is True
        rec = (await client.get(f"/v1/intelligence/{out['id']}", headers=H(READ_TOK))).json()
        assert rec["producer_run_id"] == run_id
        assert rec["produced_by"] == "hermes"
        assert rec["typed_output_type"] == "AdvisoryAnalysis"
        assert rec["typed_output"]["advisory_only"] is True
        assert rec["supersedes_id"] in (None, "")
        assert rec["context"]["source_type"] == "PAPER_ACTUAL"


async def test_mcp_public_scope_maps_to_public_observation(db, client):
    await _activate(skill="regime-review")
    async with mcp_session(HERMES_TOK) as sess:
        res = await sess.call_tool("publish_advisory_analysis", {
            "skill_name": "regime-review", "analysis_kind": "REGIME_REVIEW", "data_scope": "public",
            "summary": "Deterministic regime agrees with breadth.", "session_date": "2026-12-15"})
        assert not res.isError, res.content
        rec = (await client.get(f"/v1/intelligence/{res.structuredContent['id']}", headers=H(READ_TOK))).json()
        assert rec["context"]["source_type"] == "PUBLIC_OBSERVATION"


async def test_mcp_experiment_lifecycle(db, client):
    run_id = await _activate(skill="quantitative-research")
    async with mcp_session(HERMES_TOK) as sess:
        res = await sess.call_tool("create_experiment", {
            "hypothesis": "Confirmation filter improves expectancy",
            "observed_problem": "False OR breaks", "proposed_change": "wait 5 minutes",
            "evaluation_metrics": ["expectancy_gross"], "acceptance_criteria": ["expectancy +10%"]})
        assert not res.isError, res.content
        exp_id = res.structuredContent["experiment_id"]
        res = await sess.call_tool("publish_experiment_result", {
            "experiment_id": exp_id, "baseline_metrics": {"expectancy_gross": 1.0},
            "variant_metrics": {"expectancy_gross": 1.2}, "sample_size": 60})
        assert not res.isError, res.content
        exp = (await client.get(f"/v1/experiments/{exp_id}", headers=H(READ_TOK))).json()
        assert exp["spec"]["spec"]["producer_run_id"] == run_id
        produced = await AgentRunRepo(db).produced_records(run_id)
        assert f"experiment:{exp_id}" in produced
        assert any(p.startswith("experiment_result:") for p in produced)


async def test_mcp_read_only_token_cannot_write(db):
    await _activate()
    async with mcp_session(READ_TOK) as sess:
        res = await sess.call_tool("list_experiments", {})
        assert not res.isError
        res = await sess.call_tool("publish_session_debrief", {"session_date": "2026-12-15", "summary": "s"})
        assert res.isError and "403" in res.content[0].text


async def test_mcp_tool_input_schema_rejects_bad_input(db):
    await _activate()
    async with mcp_session(HERMES_TOK) as sess:
        res = await sess.call_tool("publish_session_debrief", {"session_date": "15/12/2026", "summary": "s"})
        assert res.isError


# ── run orchestration & verification ─────────────────────────────────────────

def _fake_run_skill(publish: bool, status: str = "completed", skill_loaded: bool = True):
    async def _fake(agent_url, api_key, skill, args, *, session_ref, **kw):
        if publish:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
                r = await c.post("/v1/intelligence", json=_advisory(f"{session_ref}-x", session_ref),
                                 headers=H(HERMES_TOK))
                assert r.status_code == 201, r.text
        return RunResult(run_id="run_fake1", status=status, usage={"total_tokens": 10},
                         tools_called=["skill_view", "mcp_altagi_publish_session_debrief"],
                         skill_loaded=skill_loaded, error=None if status == "completed" else "boom")
    return _fake


async def _wait_finished(run_id: str):
    from alt_agi.storage.duckdb_database import get_duck
    for _ in range(200):
        row = await AgentRunRepo(get_duck()).get(run_id)
        if row and row["status"] not in ("queued", "running"):
            return row
        await asyncio.sleep(0.01)
    raise AssertionError("run did not finish")


async def _gw_completed(*a, **k):
    return {"status": "completed"}


async def test_verified_run(db, monkeypatch):
    monkeypatch.setattr(service.agent_harness, "run_skill", _fake_run_skill(publish=True))
    monkeypatch.setattr(service.agent_harness, "get_run_status", _gw_completed)
    run_id = await service.start_run("session-debrief", {"session_date": "2026-12-15"},
                                     trigger="on_demand", requested_by="operator")
    row = await _wait_finished(run_id)
    assert row["status"] == "completed" and row["verified"] is True, row
    assert row["harness_run_id"] == "run_fake1"
    assert row["produced_record_ids"] == [f"{run_id}-x"]
    assert "skill_view" in row["tools_called"]
    assert service.current_run() is None


async def test_completed_run_without_records_is_unverified(db, monkeypatch):
    monkeypatch.setattr(service.agent_harness, "run_skill", _fake_run_skill(publish=False))
    monkeypatch.setattr(service.agent_harness, "get_run_status", _gw_completed)
    run_id = await service.start_run("session-debrief", {}, trigger="on_demand", requested_by="op")
    row = await _wait_finished(run_id)
    assert row["verified"] is False
    assert "no records carry this producer_run_id" in row["error"]


async def test_run_without_skill_load_is_unverified(db, monkeypatch):
    monkeypatch.setattr(service.agent_harness, "run_skill", _fake_run_skill(publish=True, skill_loaded=False))
    monkeypatch.setattr(service.agent_harness, "get_run_status", _gw_completed)
    run_id = await service.start_run("session-debrief", {}, trigger="on_demand", requested_by="op")
    row = await _wait_finished(run_id)
    assert row["verified"] is False and "skill_view" in row["error"]


async def test_failed_run_recorded(db, monkeypatch):
    monkeypatch.setattr(service.agent_harness, "run_skill", _fake_run_skill(publish=False, status="failed"))
    run_id = await service.start_run("session-debrief", {}, trigger="on_demand", requested_by="op")
    row = await _wait_finished(run_id)
    assert row["status"] == "failed" and row["verified"] is False and row["error"] == "boom"


async def test_one_run_at_a_time_and_skill_allowlist(db, monkeypatch):
    gate = asyncio.Event()

    async def _slow(*a, **k):
        await gate.wait()
        return RunResult(run_id="r", status="failed", error="x")
    monkeypatch.setattr(service.agent_harness, "run_skill", _slow)
    run_id = await service.start_run("session-debrief", {}, trigger="on_demand", requested_by="op")
    with pytest.raises(service.AgentBusy):
        await service.start_run("catalyst-review", {}, trigger="on_demand", requested_by="op")
    gate.set()
    await _wait_finished(run_id)
    with pytest.raises(service.UnknownSkill):
        await service.start_run("market-regime", {}, trigger="on_demand", requested_by="op")


# ── agent_runs API ───────────────────────────────────────────────────────────

async def test_agent_runs_api_scopes(client, monkeypatch):
    monkeypatch.setattr(service.agent_harness, "run_skill", _fake_run_skill(publish=False, status="failed"))
    body = {"skill": "performance-evaluation", "args": {"sessions": 20}}
    assert (await client.post("/v1/agent/runs", json=body, headers=H(HERMES_TOK))).status_code == 403
    r = await client.post("/v1/agent/runs", json=body, headers=H(ADMIN_TOK))
    assert r.status_code == 202, r.text
    run_id = r.json()["run_id"]
    await _wait_finished(run_id)
    r = await client.get("/v1/agent/runs", headers=H(READ_TOK))
    assert r.status_code == 200 and r.json()["items"][0]["run_id"] == run_id
    r = await client.get(f"/v1/agent/runs/{run_id}", headers=H(READ_TOK))
    assert r.json()["requested_by"] == "operator"
    r = await client.post("/v1/agent/runs", json={"skill": "opportunity-ranking"}, headers=H(ADMIN_TOK))
    assert r.status_code == 422


async def test_agent_runs_api_disabled_without_agent_url(client, monkeypatch):
    monkeypatch.setattr(settings, "AGENT_URL", "")
    r = await client.post("/v1/agent/runs", json={"skill": "session-debrief"}, headers=H(ADMIN_TOK))
    assert r.status_code == 503


# ── post-close debrief scheduling ────────────────────────────────────────────

def test_debrief_due_only_after_close_on_trading_days(monkeypatch):
    monkeypatch.setattr(settings, "AGENT_DEBRIEF_TIME_ET", "16:15")
    assert not service.debrief_due(datetime(2026, 12, 15, 16, 10, tzinfo=ET))
    assert service.debrief_due(datetime(2026, 12, 15, 16, 20, tzinfo=ET))
    assert not service.debrief_due(datetime(2026, 12, 19, 17, 0, tzinfo=ET))   # Saturday
    assert not service.debrief_due(datetime(2026, 12, 25, 17, 0, tzinfo=ET))   # Christmas
    monkeypatch.setattr(settings, "AGENT_DEBRIEF_TIME_ET", "09:35")             # misconfigured
    assert not service.debrief_due(datetime(2026, 12, 15, 9, 40, tzinfo=ET))


async def test_debrief_starts_once_per_day(db, monkeypatch):
    monkeypatch.setattr(service.agent_harness, "run_skill", _fake_run_skill(publish=False, status="failed"))
    now = datetime(2026, 12, 15, 16, 30, tzinfo=ET)
    run_id = await service.maybe_start_debrief(now)
    assert run_id
    row = await _wait_finished(run_id)
    assert row["skill"] == "session-debrief" and row["trigger"] == "schedule"
    assert row["args"]["session_date"] == "2026-12-15"
    assert await service.maybe_start_debrief(now) is None   # persisted: not twice
