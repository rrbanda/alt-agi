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
import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from alt_agi.adapters.agent_harness import RunResult
from alt_agi.agent_tier import service
from alt_agi.config import settings
from alt_agi.main import app
from alt_agi.mcp_server.asgi import mcp_lifespan
from alt_agi.storage.agent_runs import AgentRunRepo
from alt_agi.storage.duckdb_database import LATEST_SCHEMA_VERSION, DuckDatabase, set_duck
from tests.integration.test_data_integrity import _intel


@pytest.fixture(autouse=True)
def _gateway_up(monkeypatch):
    """Scheduled starts are gated on a gateway probe; the fake harness is always 'up'."""
    from alt_agi.agent_tier import gateway as _gw

    async def _up(**_kw):
        return {"configured": True, "up": True, "error": None}

    monkeypatch.setattr(_gw, "probe", _up)


ET = ZoneInfo("America/New_York")
HERMES_TOK = "hermes-token-0123456789abcdef"
RESEARCH_TOK = "research-token-0123456789abcdef"
READ_TOK = "dashboard-token-0123456789abcdef"
ADMIN_TOK = "operator-token-0123456789abcdef"
PIPE_TOK = "pipeline-token-0123456789abcdef"
TOKENS = json.dumps(
    [
        {"name": "hermes", "token": HERMES_TOK, "scopes": ["write"]},
        {"name": "researcher", "token": RESEARCH_TOK, "scopes": ["write"]},
        {"name": "dashboard", "token": READ_TOK, "scopes": ["read"]},
        {"name": "operator", "token": ADMIN_TOK, "scopes": ["admin"]},
        {"name": "pipeline", "token": PIPE_TOK, "scopes": ["write"]},
    ]
)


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
    monkeypatch.setattr(settings, "BACKEND_BASE_URL", "")  # no post-close import (local .env)
    monkeypatch.setattr(settings, "MCP_ENABLED", True)  # tests that use /mcp enable it explicitly
    from alt_agi.api import ratelimit

    ratelimit.reset()
    service.state().active = None
    service.state().chat = None
    service.state().ledger_owner = None
    yield
    service.state().active = None
    service.state().chat = None
    service.state().ledger_owner = None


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
    await repo.create(
        run_id=run_id, skill=skill, trigger="test", args={}, session_date="2026-12-15", requested_by="test"
    )
    await repo.update(run_id, status="running")
    service.state().active = service.ActiveRun(run_id, skill, "agent:hermes-agent", "2026-12-15")
    return run_id


async def _ledger_entry(
    run_id: str, payload: dict | None = None, *, tool: str = "get_snapshot", ref: str = "snap-exec-1"
) -> dict:
    """Record a read in the run's evidence ledger the way the MCP read tools do."""
    from alt_agi.agent_tier.evidence import ledger

    return await ledger().record(
        run_id=run_id,
        tool=tool,
        args={"snapshot_id": ref},
        payload=payload or {"snapshot_id": ref},
        source="alt-agi:snapshot",
        source_reference=ref,
        as_of=datetime(2026, 12, 15, 20, 30, tzinfo=ZoneInfo("UTC")),
        known_at=datetime(2026, 12, 15, 20, 31, tzinfo=ZoneInfo("UTC")),
    )


def _challenge_tool(ev_id: str) -> dict:
    """Thesis-challenge arguments for the create_experiment MCP tool."""
    return {
        "invalidation_conditions": ["variant expectancy <= baseline over 60 out-of-sample sessions"],
        "devils_advocate": "The same fills show the early stop-outs clustered on one high-VIX day.",
        "challenge_evidence": [ev_id],
        "pre_mortem": "The confirmation delay skipped the strongest RVOL breakouts.",
        "prior_evidence": "Published ORB evidence favours RVOL-led selection over entry delays.",
    }


def _challenge_body(ev_id: str) -> dict:
    t = _challenge_tool(ev_id)
    return {"invalidation_conditions": t.pop("invalidation_conditions"), "thesis_challenge": t}


def _rendered(entry: dict) -> dict:
    from datetime import timezone

    from alt_agi.agent_tier.evidence import render_evidence

    return render_evidence(entry, datetime.now(timezone.utc))


def _advisory(intel_id: str, run_id: str | None, entry: dict | None = None, **over) -> dict:
    body = _intel(
        intel_id,
        model_id="agent:hermes-agent",
        skill_name="session-debrief",
        typed_output_type="AdvisoryAnalysis",
        typed_output={"advisory_only": True, "analysis_kind": "SESSION_DEBRIEF"},
    )
    body["producer_run_id"] = run_id or ""
    # agent records are stamped with the run's scope (session 2026-12-15, ALT-ORB-01, paper)
    body["context"] = {**body["context"], "session_date": "2026-12-15", "strategy_id": "ALT-ORB-01"}
    if entry is not None:
        body["evidence"] = [_rendered(entry)]
        body["typed_output"] = {
            **body["typed_output"],
            "observations": [{"statement": "s", "grounded_in": [entry["evidence_id"]], "kind": "observation"}],
        }
    body.update(over)
    return body


# ── migration 7 ──────────────────────────────────────────────────────────────


async def test_migration_7_creates_agent_runs(db):
    assert LATEST_SCHEMA_VERSION >= 7
    cols = {r[0] for r in await db.run_async(lambda: db._db.execute("DESCRIBE agent_runs").fetchall())}
    assert {
        "run_id",
        "harness_run_id",
        "skill",
        "trigger",
        "status",
        "started_at",
        "finished_at",
        "usage",
        "runtime",
        "tools_called",
        "skill_loaded",
        "verified",
        "error",
        "produced_record_ids",
    } <= cols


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
    entry = await _ledger_entry(run_id)
    r = await client.post("/v1/intelligence", json=_advisory("a-3", run_id, entry), headers=H(HERMES_TOK))
    assert r.status_code == 201, r.text
    # once the run finished, late writes with its id are refused
    from alt_agi.storage.duckdb_database import get_duck

    await AgentRunRepo(get_duck()).finish(run_id, status="completed")
    r = await client.post("/v1/intelligence", json=_advisory("a-4", run_id, entry), headers=H(HERMES_TOK))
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
    service.state().active = service.ActiveRun("custom-run-7", "session-debrief", "agent:hermes-agent", None)
    r = await client.post("/v1/intelligence", json=_advisory("borrow-2", "custom-run-7"), headers=H(RESEARCH_TOK))
    assert r.status_code == 422
    # experiments follow the same rule
    exp = {
        "experiment_id": "exp-borrow",
        "hypothesis": "h",
        "baseline_strategy_id": "ALT-ORB-01",
        "created_at": "2026-12-15T21:00:00Z",
        "model_id": "llm-x",
        "producer_run_id": "agr_whatever",
    }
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


async def test_agent_experiment_requires_active_run(client):
    exp = {
        "experiment_id": "exp-x",
        "hypothesis": "h",
        "baseline_strategy_id": "ALT-ORB-01",
        "created_at": "2026-12-15T21:00:00Z",
        "model_id": "agent:hermes-agent",
    }
    r = await client.post("/v1/experiments", json=exp, headers=H(HERMES_TOK))
    assert r.status_code == 422
    run_id = await _activate()
    r = await client.post("/v1/experiments", json={**exp, "producer_run_id": run_id}, headers=H(HERMES_TOK))
    assert r.status_code == 422 and "supporting_evidence" in r.text  # ungrounded
    entry = await _ledger_entry(run_id)
    grounded = {**exp, "producer_run_id": run_id, "supporting_evidence": [entry["evidence_id"]]}
    r = await client.post("/v1/experiments", json=grounded, headers=H(HERMES_TOK))
    assert r.status_code == 422 and "thesis_challenge" in r.text and "invalidation_conditions" in r.text
    r = await client.post(
        "/v1/experiments", json={**grounded, **_challenge_body(entry["evidence_id"])}, headers=H(HERMES_TOK)
    )
    assert r.status_code == 201, r.text


# ── MCP server (auth ON) ─────────────────────────────────────────────────────


@contextlib.asynccontextmanager
async def mcp_session(token: str | None):
    """MCP client session over streamable HTTP against the in-process ASGI app."""
    async with mcp_lifespan():
        headers = H(token) if token else {}
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url="http://test", headers=headers
        ) as http:
            # mode="auto" (what Hermes' MCP SDK 2.x client does): server/discover at the 2026-07-28
            # protocol first, the legacy initialize handshake only as a fallback.
            async with Client(streamable_http_client("http://test/mcp", http_client=http), mode="auto") as sess:
                yield sess


async def test_mcp_requires_token(db):
    async with mcp_lifespan():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            r = await c.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                headers={"Accept": "application/json, text/event-stream"},
            )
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
            assert (await c.post("/mcp", json={})).status_code == 401  # served (auth first)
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
            assert (await c.post("/mcp", json={}, headers={**H(READ_TOK), "Accept": hdrs["Accept"]})).status_code != 429


async def test_mcp_negotiates_the_modern_protocol_without_fallback(db):
    """Hermes' MCP SDK 2.x client probes server/discover at the newest protocol and falls back to
    the legacy initialize handshake only when the server cannot answer it. alt-agi answers it, so
    the connection is modern (no "rejected server/discover" fallback on any Hermes MCP server)."""
    import mcp.types as mcp_types

    from alt_agi.mcp_server.server import TOOL_NAMES

    async with mcp_session(HERMES_TOK) as sess:
        assert sess.protocol_version == mcp_types.LATEST_PROTOCOL_VERSION == "2026-07-28"
        assert sess.server_info is not None and sess.server_info.name == "alt-agi"
    # a handshake-era client (initialize) still connects and calls tools
    async with (
        mcp_lifespan(),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url="http://test", headers=H(HERMES_TOK)
        ) as http,
        Client(streamable_http_client("http://test/mcp", http_client=http), mode="legacy") as legacy,
    ):
        assert legacy.protocol_version != "2026-07-28"
        assert {t.name for t in (await legacy.list_tools()).tools} == set(TOOL_NAMES)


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
        enum = tool.input_schema["properties"]["snapshot_type"]["enum"]
        assert sorted(enum) == sorted(t.value for t in SnapshotType)
        assert "UNIVERSE" in enum
        res = await sess.call_tool("list_snapshots", {"snapshot_type": "UNIVERSE"})
        assert not res.is_error, res.content


async def test_mcp_write_tool_outside_run_fails(db):
    async with mcp_session(HERMES_TOK) as sess:
        res = await sess.call_tool("publish_session_debrief", {"session_date": "2026-12-15", "summary": "s"})
        assert res.is_error
        assert "No active alt-agi agent run" in res.content[0].text


async def _seed_exec_snapshot(client, snap_id: str = "snap-exec-1") -> None:
    from tests.integration.test_data_integrity import _snap

    r = await client.post(
        "/v1/snapshots", json=_snap(snap_id, snapshot_type="EXECUTIONS", payload={"orders": []}), headers=H(PIPE_TOK)
    )
    assert r.status_code == 201, r.text


async def test_mcp_publish_debrief_stamps_provenance(db, client):
    run_id = await _activate()
    await _seed_exec_snapshot(client)
    async with mcp_session(HERMES_TOK) as sess:
        read = await sess.call_tool("get_snapshot", {"snapshot_id": "snap-exec-1"})
        ev_id = read.structured_content["evidence_id"]
        res = await sess.call_tool(
            "publish_session_debrief",
            {
                "session_date": "2026-12-15",
                "summary": "Both trades stopped out shortly after entry.",
                "observations": [
                    {
                        "statement": "Both entries came within 2 minutes of the OR break",
                        "grounded_in": [ev_id],
                        "kind": "observation",
                    }
                ],
                "hypotheses": [
                    {
                        "statement": "A 5-minute confirmation filter reduces false breaks",
                        "test_plan": "replay last 60 sessions",
                        "grounded_in": [ev_id],
                    }
                ],
                # free-text evidence is not part of the tool schema and is ignored
                "evidence": [
                    {
                        "source": "made-up",
                        "source_reference": "x",
                        "observed_at": "2026-12-15T20:30:00Z",
                        "description": "invented",
                    }
                ],
                # an attempt to forge provenance is not part of the tool schema and is ignored
                "producer_run_id": "agr_forged",
                "supersedes_id": "some-deterministic-record",
            },
        )
        assert not res.is_error, res.content
        out = res.structured_content
        assert out["producer_run_id"] == run_id and out["created"] is True
        rec = (await client.get(f"/v1/intelligence/{out['id']}", headers=H(READ_TOK))).json()
        assert rec["producer_run_id"] == run_id
        assert rec["produced_by"] == "hermes"
        assert rec["typed_output_type"] == "AdvisoryAnalysis"
        assert rec["typed_output"]["advisory_only"] is True
        assert rec["supersedes_id"] in (None, "")
        assert rec["context"]["source_type"] == "PAPER_ACTUAL"
        # evidence[] is rendered by the server from the ledger, not from agent text
        assert [e["evidence_id"] for e in rec["evidence"]] == [ev_id]
        assert rec["evidence"][0]["source"] == "alt-agi:snapshot"
        assert rec["evidence"][0]["source_reference"] == "snap-exec-1"
        assert rec["evidence"][0]["content_digest"] == "sha256:" + read.structured_content["evidence_payload_sha256"]
        assert "made-up" not in json.dumps(rec["evidence"])


async def test_mcp_public_scope_maps_to_public_observation(db, client):
    """regime-review is a public-review skill: public only when ALL cited evidence is public."""
    from tests.integration.test_data_integrity import _snap

    await _activate(skill="regime-review")
    r = await client.post(
        "/v1/snapshots",
        json=_snap("snap-public-1", source_type="PUBLIC_OBSERVATION", environment="public", snapshot_type="MARKET"),
        headers=H(PIPE_TOK),
    )
    assert r.status_code == 201, r.text
    await _seed_exec_snapshot(client)
    async with mcp_session(HERMES_TOK) as sess:
        pub_ev = (await sess.call_tool("get_snapshot", {"snapshot_id": "snap-public-1"})).structured_content[
            "evidence_id"
        ]
        res = await sess.call_tool(
            "publish_advisory_analysis",
            {"summary": "Deterministic regime agrees with breadth.", "evidence_ids": [pub_ev]},
        )
        assert not res.is_error, res.content
        out = res.structured_content
        assert out["environment"] == "public" and out["skill_name"] == "regime-review"
        rec = (await client.get(f"/v1/intelligence/{out['id']}", headers=H(READ_TOK))).json()
        assert rec["context"]["source_type"] == "PUBLIC_OBSERVATION"
        assert rec["typed_output"]["analysis_kind"] == "REGIME_REVIEW"
        # citing paper data as well → labelled with the run's account environment
        paper_ev = (await sess.call_tool("get_snapshot", {"snapshot_id": "snap-exec-1"})).structured_content[
            "evidence_id"
        ]
        res = await sess.call_tool(
            "publish_advisory_analysis", {"summary": "Regime vs fills.", "evidence_ids": [pub_ev, paper_ev]}
        )
        assert not res.is_error, res.content
        rec = (await client.get(f"/v1/intelligence/{res.structured_content['id']}", headers=H(READ_TOK))).json()
        assert rec["context"]["source_type"] == "PAPER_ACTUAL" and rec["context"]["environment"] == "paper"


async def test_mcp_experiment_lifecycle(db, client):
    run_id = await _activate(skill="quantitative-research")
    await _seed_exec_snapshot(client)
    async with mcp_session(HERMES_TOK) as sess:
        ev_id = (await sess.call_tool("get_snapshot", {"snapshot_id": "snap-exec-1"})).structured_content["evidence_id"]
        res = await sess.call_tool(
            "create_experiment",
            {
                "hypothesis": "Confirmation filter improves expectancy",
                "observed_problem": "False OR breaks",
                "proposed_change": "wait 5 minutes",
                "evaluation_metrics": ["expectancy_gross"],
                "acceptance_criteria": ["expectancy +10%"],
                "supporting_evidence": [ev_id],
                **_challenge_tool(ev_id),
            },
        )
        assert not res.is_error, res.content
        exp_id = res.structured_content["experiment_id"]
        res = await sess.call_tool(
            "publish_experiment_result",
            {
                "experiment_id": exp_id,
                "baseline_metrics": {"expectancy_gross": {"given": 1.0}},
                "variant_metrics": {"expectancy_gross": {"given": 1.2}},
                "sample_size": 60,
                "evidence_ids": [ev_id],
            },
        )
        assert not res.is_error, res.content
        exp = (await client.get(f"/v1/experiments/{exp_id}", headers=H(READ_TOK))).json()
        assert exp["spec"]["spec"]["producer_run_id"] == run_id
        produced = await AgentRunRepo(db).produced_records(run_id)
        assert f"experiment:{exp_id}" in produced
        assert any(p.startswith("experiment_result:") for p in produced)


async def test_mcp_read_only_token_cannot_write(db):
    await _activate()
    async with mcp_session(READ_TOK) as sess:
        res = await sess.call_tool("list_experiments", {})
        assert not res.is_error
        res = await sess.call_tool("publish_session_debrief", {"session_date": "2026-12-15", "summary": "s"})
        assert res.is_error and "403" in res.content[0].text


async def test_mcp_tool_input_schema_rejects_bad_input(db):
    await _activate()
    async with mcp_session(HERMES_TOK) as sess:
        res = await sess.call_tool("publish_session_debrief", {"session_date": "15/12/2026", "summary": "s"})
        assert res.is_error


# ── run orchestration & verification ─────────────────────────────────────────


def _fake_run_skill(publish: bool, status: str = "completed", skill_loaded: bool = True):
    async def _fake(agent_url, api_key, skill, args, *, session_ref, **kw):
        if publish:
            entry = await _ledger_entry(session_ref)
            body = _advisory(f"{session_ref}-x", session_ref, entry)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
                r = await c.post("/v1/intelligence", json=body, headers=H(HERMES_TOK))
                assert r.status_code == 201, r.text
            if publish == "ungrounded":
                # a stored record whose claim lost its grounding (e.g. written around the
                # REST check) must still fail verification
                from alt_agi.storage.duckdb_database import get_duck

                typed = {
                    **body["typed_output"],
                    "observations": [{"statement": "s", "grounded_in": [], "kind": "observation"}],
                }
                # Through the single-writer executor like all DB access — a raw call on the
                # event-loop thread races the writer thread ("connection is busy").
                db = get_duck()
                await db.run_async(
                    lambda: db._db.execute(
                        "UPDATE intelligence SET typed_output=? WHERE intelligence_id=?",
                        [json.dumps(typed), body["intelligence_id"]],
                    )
                )
        return RunResult(
            run_id="run_fake1",
            status=status,
            usage={"total_tokens": 10},
            tools_called=["mcp_altagi_publish_session_debrief"],
            skill_loaded=skill_loaded,
            error=None if status == "completed" else "boom",
        )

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
    run_id = await service.start_run(
        "session-debrief", {"session_date": "2026-12-15"}, trigger="on_demand", requested_by="operator"
    )
    row = await _wait_finished(run_id)
    assert row["status"] == "completed" and row["verified"] is True, row
    assert row["harness_run_id"] == "run_fake1"
    assert row["produced_record_ids"] == [f"{run_id}-x"]
    assert row["tools_called"] == ["mcp_altagi_publish_session_debrief"]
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
    assert row["verified"] is False and "skill text was not delivered" in row["error"]


async def test_run_without_reviewed_skill_text_never_reaches_the_gateway(db, monkeypatch):
    from alt_agi.agent_tier import execution

    calls: list = []

    async def _never(*a, **k):
        calls.append(a)
        raise AssertionError("gateway must not be called")

    monkeypatch.setattr(service.agent_harness, "run_skill", _never)
    from alt_agi.agent_tier import catalog

    monkeypatch.setattr(catalog, "load_skill_text", lambda skill: None)
    run_id = await service.start_run("session-debrief", {}, trigger="on_demand", requested_by="op")
    row = await _wait_finished(run_id)
    assert calls == [] and row["status"] == "error" and row["verified"] is False
    assert "reviewed skill text" in row["error"]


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


# ── post-close schedule ──────────────────────────────────────────────────────


def test_default_schedule_parses_to_existing_skills():
    entries = service.parse_schedule()
    assert [(e.skill, e.at_et) for e in entries] == [
        ("session-debrief", "16:15"),
        ("regime-review", "16:20"),
        ("catalyst-review", "16:25"),
        ("pipeline-audit", "16:30"),
        ("strategy-optimization", "16:40"),
    ]
    for e in entries:  # every scheduled skill has a reviewed SKILL.md delivered inline
        assert service.load_skill_text(e.skill)


@pytest.mark.parametrize(
    "raw,match",
    [
        ("session-debrief@09:35", "before the 16:00 ET close"),
        ("market-regime@16:30", "not an agent skill"),
        ("session-debrief", "skill@HH:MM"),
        ("session-debrief@4pm", "not HH:MM"),
        ("session-debrief@16:15,session-debrief@16:30", "twice"),
    ],
)
def test_schedule_rejects_unsafe_or_malformed_entries(raw, match):
    with pytest.raises(ValueError, match=match):
        service.parse_schedule(raw)


async def _run_schedule_until_idle(now) -> list[str]:
    """Drive the scheduler like its poll loop: start, wait for the run, repeat."""
    started = []
    for _ in range(10):
        run_id = await service.maybe_start_scheduled(now)
        if run_id is None:
            break
        started.append(run_id)
        await _wait_finished(run_id)
    return started


async def test_schedule_runs_each_skill_once_sequentially_after_close(db, monkeypatch):
    monkeypatch.setattr(service.agent_harness, "run_skill", _fake_run_skill(publish=False, status="failed"))
    # before the close / first slot: nothing
    assert await service.maybe_start_scheduled(datetime(2026, 12, 15, 16, 10, tzinfo=ET)) is None
    # 16:21 → debrief then regime-review are due; catalyst-review (16:25) is not
    started = await _run_schedule_until_idle(datetime(2026, 12, 15, 16, 21, tzinfo=ET))
    rows = [await AgentRunRepo(db).get(r) for r in started]
    assert [r["skill"] for r in rows] == ["session-debrief", "regime-review"]
    assert all(r["trigger"] == "schedule" and r["args"]["session_date"] == "2026-12-15" for r in rows)
    # 16:30 → only the remaining entries run; nothing is repeated (persisted dedupe)
    started = await _run_schedule_until_idle(datetime(2026, 12, 15, 16, 30, tzinfo=ET))
    assert [(await AgentRunRepo(db).get(r))["skill"] for r in started] == ["catalyst-review", "pipeline-audit"]
    # 16:45 → the strategy-optimization research slot (16:40)
    started = await _run_schedule_until_idle(datetime(2026, 12, 15, 16, 45, tzinfo=ET))
    assert [(await AgentRunRepo(db).get(r))["skill"] for r in started] == ["strategy-optimization"]
    assert await service.maybe_start_scheduled(datetime(2026, 12, 15, 23, 0, tzinfo=ET)) is None


async def test_schedule_waits_while_a_run_is_active(db, monkeypatch):
    gate = asyncio.Event()

    async def _slow(*a, **k):
        await gate.wait()
        return RunResult(run_id="r", status="failed", error="x")

    monkeypatch.setattr(service.agent_harness, "run_skill", _slow)
    now = datetime(2026, 12, 15, 17, 0, tzinfo=ET)
    first = await service.maybe_start_scheduled(now)
    assert first and await service.maybe_start_scheduled(now) is None  # single active run
    gate.set()
    await _wait_finished(first)
    second = await service.maybe_start_scheduled(now)
    assert (await AgentRunRepo(db).get(second))["skill"] == "regime-review"
    await _wait_finished(second)


async def test_schedule_skips_weekends_holidays_and_bad_config(db, monkeypatch):
    monkeypatch.setattr(service.agent_harness, "run_skill", _fake_run_skill(publish=False, status="failed"))
    assert await service.maybe_start_scheduled(datetime(2026, 12, 19, 17, 0, tzinfo=ET)) is None  # Saturday
    assert await service.maybe_start_scheduled(datetime(2026, 12, 25, 17, 0, tzinfo=ET)) is None  # Christmas
    monkeypatch.setattr(settings, "AGENT_SCHEDULE", "session-debrief@09:35")
    assert await service.maybe_start_scheduled(datetime(2026, 12, 15, 17, 0, tzinfo=ET)) is None
    assert await AgentRunRepo(db).list() == []


async def test_status_reports_todays_schedule(db, client, monkeypatch):
    monkeypatch.setattr(service.agent_harness, "run_skill", _fake_run_skill(publish=False, status="failed"))
    state = await service.schedule_state(datetime(2026, 12, 15, 16, 16, tzinfo=ET))
    assert [(e["skill"], e["due"], e["run_id"]) for e in state["entries"]] == [
        ("session-debrief", True, None),
        ("regime-review", False, None),
        ("catalyst-review", False, None),
        ("pipeline-audit", False, None),
        ("strategy-optimization", False, None),
    ]
    run_id = await service.maybe_start_scheduled(datetime(2026, 12, 15, 16, 16, tzinfo=ET))
    await _wait_finished(run_id)
    state = await service.schedule_state(datetime(2026, 12, 15, 16, 16, tzinfo=ET))
    assert state["entries"][0]["run_id"] == run_id and state["entries"][0]["status"] == "failed"


# ── evidence ledger & grounding (migration 9) ────────────────────────────────


async def test_migration_9_creates_agent_evidence(db):
    assert LATEST_SCHEMA_VERSION >= 9
    cols = {r[0] for r in await db.run_async(lambda: db._db.execute("DESCRIBE agent_evidence").fetchall())}
    assert {
        "evidence_id",
        "run_id",
        "seq",
        "tool",
        "args",
        "payload",
        "payload_sha256",
        "source",
        "source_reference",
        "as_of",
        "known_at",
        "derived_from",
        "inputs",
    } <= cols


async def test_read_tools_record_server_minted_evidence(db, client):
    run_id = await _activate()
    await _seed_exec_snapshot(client)
    async with mcp_session(HERMES_TOK) as sess:
        a = (await sess.call_tool("get_snapshot", {"snapshot_id": "snap-exec-1"})).structured_content
        b = (
            await sess.call_tool("get_execution_analytics", {"executions_snapshot_id": "snap-exec-1"})
        ).structured_content
    assert a["evidence_id"].startswith(f"ev_{run_id[4:16]}_1_")
    assert b["evidence_id"].startswith(f"ev_{run_id[4:16]}_2_")
    from alt_agi.agent_tier.evidence import ledger
    from alt_agi.storage.evidence_ledger import payload_digest

    rows = await ledger().list_for_run(run_id, include_payload=True)
    assert [r["tool"] for r in rows] == ["get_snapshot", "get_execution_analytics"]
    snap_row, analytics_row = rows
    assert snap_row["source"] == "alt-agi:snapshot" and snap_row["source_reference"] == "snap-exec-1"
    assert snap_row["args"] == {"snapshot_id": "snap-exec-1"}
    # the digest is of exactly the payload the agent was shown (minus the evidence fields)
    shown = {k: v for k, v in a.items() if k not in ("evidence_id", "evidence_payload_sha256")}
    assert snap_row["payload"] == shown and snap_row["payload_sha256"] == payload_digest(shown)
    assert snap_row["as_of"].isoformat().startswith("2026-12-16T14:35")  # snapshot observed_at
    assert analytics_row["derived_from"] == ["snap-exec-1"]


async def test_read_tools_outside_run_record_nothing(db, client):
    await _seed_exec_snapshot(client)
    async with mcp_session(HERMES_TOK) as sess:
        out = (await sess.call_tool("get_snapshot", {"snapshot_id": "snap-exec-1"})).structured_content
    assert "evidence_id" not in out
    assert db._db.execute("SELECT COUNT(*) FROM agent_evidence").fetchone()[0] == 0


async def test_publish_rejects_unknown_foreign_and_ungrounded_citations(db, client):
    run_id = await _activate()
    await _seed_exec_snapshot(client)
    foreign = await _ledger_entry("agr_otherrun00000000000000000000")
    async with mcp_session(HERMES_TOK) as sess:
        ev_id = (await sess.call_tool("get_snapshot", {"snapshot_id": "snap-exec-1"})).structured_content["evidence_id"]
        base = {"session_date": "2026-12-15", "summary": "s"}

        async def publish(**kw):
            return await sess.call_tool("publish_session_debrief", {**base, **kw})

        res = await publish(observations=[{"statement": "x", "grounded_in": ["ev_made_up_1_beef"]}])
        assert res.is_error and "422" in res.content[0].text and "unknown evidence id" in res.content[0].text
        res = await publish(observations=[{"statement": "x", "grounded_in": [foreign["evidence_id"]]}])
        assert res.is_error and "another agent run" in res.content[0].text
        res = await publish(observations=[{"statement": "x", "grounded_in": []}], evidence_ids=[ev_id])
        assert res.is_error and "empty grounded_in" in res.content[0].text
        res = await publish(hypotheses=[{"statement": "h"}], evidence_ids=[ev_id])
        assert res.is_error and "hypotheses[0] has empty grounded_in" in res.content[0].text
        res = await publish(evidence_ids=[ev_id], reviewed_record_ids=["no-such-record"])
        assert res.is_error and "no-such-record" in res.content[0].text
        res = await publish()  # cites nothing at all
        assert res.is_error and "at least one evidence id" in res.content[0].text
        res = await publish(
            evidence_ids=[ev_id],
            reviewed_record_ids=["snap-exec-1"],
            observations=[{"statement": "x", "grounded_in": [ev_id]}],
        )
        assert not res.is_error, res.content
    assert db._db.execute("SELECT COUNT(*) FROM intelligence WHERE producer_run_id=?", [run_id]).fetchone()[0] == 1


async def test_rest_rejects_agent_evidence_not_matching_ledger(client):
    run_id = await _activate()
    entry = await _ledger_entry(run_id)
    body = _advisory("forged-ev", run_id, entry)
    body["evidence"][0] = {**body["evidence"][0], "source": "sec-edgar", "source_reference": "fake-8k"}
    r = await client.post("/v1/intelligence", json=body, headers=H(HERMES_TOK))
    assert r.status_code == 422 and "does not match the ledger entry" in r.text
    # a non-agent principal is not subject to the agent ledger
    body = _advisory("research-own", "research-run-1")
    r = await client.post("/v1/intelligence", json=body, headers=H(RESEARCH_TOK))
    assert r.status_code == 201, r.text


async def test_experiment_result_requires_ledger_evidence(client):
    run_id = await _activate()
    entry = await _ledger_entry(run_id)
    exp = {
        "experiment_id": "exp-g",
        "hypothesis": "h",
        "baseline_strategy_id": "ALT-ORB-01",
        "created_at": "2026-12-15T21:00:00Z",
        "model_id": "agent:hermes-agent",
        "producer_run_id": run_id,
        "supporting_evidence": [entry["evidence_id"]],
        **_challenge_body(entry["evidence_id"]),
    }
    assert (await client.post("/v1/experiments", json=exp, headers=H(HERMES_TOK))).status_code == 201
    res = {
        "result_id": "res-g",
        "source_type": "HISTORICAL_REPLAY",
        "baseline_metrics": {"e": 1},
        "variant_metrics": {"e": 2},
        "model_id": "agent:hermes-agent",
        "producer_run_id": run_id,
    }
    r = await client.post("/v1/experiments/exp-g/results", json=res, headers=H(HERMES_TOK))
    assert r.status_code == 422 and "evidence_ids" in r.text
    r = await client.post(
        "/v1/experiments/exp-g/results", json={**res, "evidence_ids": [entry["evidence_id"]]}, headers=H(HERMES_TOK)
    )
    assert r.status_code == 201, r.text


async def test_run_with_ungrounded_record_is_unverified(db, monkeypatch):
    monkeypatch.setattr(service.agent_harness, "run_skill", _fake_run_skill(publish="ungrounded"))
    monkeypatch.setattr(service.agent_harness, "get_run_status", _gw_completed)
    run_id = await service.start_run("session-debrief", {}, trigger="on_demand", requested_by="op")
    row = await _wait_finished(run_id)
    assert row["verified"] is False
    assert "ungrounded" in row["error"] and "empty grounded_in" in row["error"]
    assert row["runtime"]["evidence_entries"] == 1


# ── compute by reference ─────────────────────────────────────────────────────


async def _seed_perf_snapshot(client, snap_id: str = "snap-perf-1") -> None:
    from tests.integration.test_data_integrity import _snap

    payload = {
        "closed_trades": [
            {"gross_pnl": "120", "net_pnl": "118", "costs_known": True},
            {"gross_pnl": "-80", "net_pnl": "-82", "costs_known": True},
        ],
        "daily_returns": [0.01, -0.004, 0.006, -0.002, 0.003],
    }
    r = await client.post(
        "/v1/snapshots", json=_snap(snap_id, snapshot_type="PERFORMANCE", payload=payload), headers=H(PIPE_TOK)
    )
    assert r.status_code == 201, r.text


async def test_get_performance_resolves_returns_by_reference(db, client):
    run_id = await _activate(skill="performance-evaluation")
    await _seed_perf_snapshot(client)
    async with mcp_session(HERMES_TOK) as sess:
        snap = (await sess.call_tool("get_snapshot", {"snapshot_id": "snap-perf-1"})).structured_content
        res = await sess.call_tool(
            "get_performance",
            {
                "performance_snapshot_id": "snap-perf-1",
                "returns": {"ref": snap["evidence_id"], "path": "payload.daily_returns[-4:]"},
            },
        )
        assert not res.is_error, res.content
        out = res.structured_content
        assert {
            "name": "returns",
            "ref": snap["evidence_id"],
            "path": "payload.daily_returns[-4:]",
            "from": "ref",
            "value": None,
        } in out["inputs"]
        assert any(i["name"] == "trades" and i["from"] == "snapshot" for i in out["inputs"])
        assert out["given_inputs"] == []
        # the same returns given as literals are accepted but flagged as NOT derived
        res = await sess.call_tool(
            "get_performance",
            {"performance_snapshot_id": "snap-perf-1", "returns": {"given": [-0.004, 0.006, -0.002, 0.003]}},
        )
        given = res.structured_content
        assert given["given_inputs"] and "not derived" in given["given_inputs"][0]
        assert given["analytics"] == out["analytics"]  # same numbers, different provenance
        # bare numbers are not an input form
        res = await sess.call_tool(
            "get_performance", {"performance_snapshot_id": "snap-perf-1", "returns": [0.01, 0.02]}
        )
        assert res.is_error
        res = await sess.call_tool(
            "get_performance", {"performance_snapshot_id": "snap-perf-1", "returns": {"ref": "ev_forged_1_0000"}}
        )
        assert res.is_error and "unknown evidence id" in res.content[0].text
    from alt_agi.agent_tier.evidence import ledger

    rows = await ledger().list_for_run(run_id)
    perf = rows[1]
    assert perf["tool"] == "get_performance"
    assert perf["derived_from"] == ["snap-perf-1", snap["evidence_id"]]
    assert {
        "name": "returns",
        "ref": snap["evidence_id"],
        "path": "payload.daily_returns[-4:]",
        "from": "ref",
        "value": None,
    } in perf["inputs"]
    # a debrief citing the literal-input result renders that flag into its evidence
    from alt_agi.agent_tier.evidence import render_evidence
    from datetime import timezone

    rendered = render_evidence(rows[2], datetime.now(timezone.utc))
    assert "AGENT-GIVEN inputs (not derived): returns" in rendered["description"]


async def test_calc_tool_records_result_as_evidence(db, client):
    run_id = await _activate(skill="performance-evaluation")
    await _seed_perf_snapshot(client)
    async with mcp_session(HERMES_TOK) as sess:
        snap = (await sess.call_tool("get_snapshot", {"snapshot_id": "snap-perf-1"})).structured_content
        res = await sess.call_tool(
            "calc",
            {
                "expression": "mean(r) * 252",
                "variables": {"r": {"ref": snap["evidence_id"], "path": "payload.daily_returns"}},
            },
        )
        assert not res.is_error, res.content
        out = res.structured_content
        assert out["result"] == pytest.approx((0.01 - 0.004 + 0.006 - 0.002 + 0.003) / 5 * 252)
        assert out["given_inputs"] == [] and out["evidence_id"].startswith("ev_")
        res = await sess.call_tool(
            "calc",
            {
                "expression": "r[0] * 1.37",
                "variables": {"r": {"ref": snap["evidence_id"], "path": "payload.daily_returns"}},
            },
        )
        assert any("expression constants" in g for g in res.structured_content["given_inputs"])
        res = await sess.call_tool("calc", {"expression": "__import__('os')", "variables": {}})
        assert res.is_error and "calc refused" in res.content[0].text
        # the calc result can itself be cited in the skill's analysis
        pub = await sess.call_tool(
            "publish_advisory_analysis",
            {
                "summary": "s",
                "observations": [
                    {
                        "statement": "annualised mean return from the recorded series",
                        "grounded_in": [out["evidence_id"]],
                    }
                ],
            },
        )
        assert not pub.is_error, pub.content
    rows = await ledger_rows(run_id)
    calc_row = next(r for r in rows if r["evidence_id"] == out["evidence_id"])
    assert calc_row["source"] == "alt-agi:calc" and calc_row["derived_from"] == [snap["evidence_id"]]


async def ledger_rows(run_id):
    from alt_agi.agent_tier.evidence import ledger

    return await ledger().list_for_run(run_id)


async def test_experiment_result_metrics_by_reference(db, client):
    run_id = await _activate(skill="quantitative-research")
    await _seed_perf_snapshot(client)
    async with mcp_session(HERMES_TOK) as sess:
        snap = (await sess.call_tool("get_snapshot", {"snapshot_id": "snap-perf-1"})).structured_content
        ev = snap["evidence_id"]
        exp_id = (
            await sess.call_tool(
                "create_experiment",
                {
                    "hypothesis": "h",
                    "observed_problem": "p",
                    "proposed_change": "c",
                    "evaluation_metrics": ["net_pnl"],
                    "acceptance_criteria": ["a"],
                    "supporting_evidence": [ev],
                    **_challenge_tool(ev),
                },
            )
        ).structured_content["experiment_id"]
        res = await sess.call_tool(
            "publish_experiment_result",
            {
                "experiment_id": exp_id,
                "sample_size": 2,
                "evidence_ids": [ev],
                "baseline_metrics": {"net_pnl": {"ref": ev, "path": "payload.closed_trades[1].net_pnl"}},
                "variant_metrics": {"net_pnl": {"given": 5.0}},
            },
        )
        assert not res.is_error, res.content
    exp = (await client.get(f"/v1/experiments/{exp_id}", headers=H(READ_TOK))).json()
    result = exp["results"][0]["result"] if "result" in exp["results"][0] else exp["results"][0]
    assert result["baseline_metrics"] == {"net_pnl": -82.0}  # resolved server-side
    assert {
        "name": "baseline_metrics.net_pnl",
        "ref": ev,
        "path": "payload.closed_trades[1].net_pnl",
        "from": "ref",
        "value": "-82",
    } in result["inputs"]
    assert any(i["name"] == "variant_metrics.net_pnl" and i["from"] == "given" for i in result["inputs"])
    assert any("agent-supplied literals" in lim and "variant_metrics.net_pnl" in lim for lim in result["limitations"])
    assert run_id


# ── thesis challenge ─────────────────────────────────────────────────────────


async def test_create_experiment_requires_thesis_challenge(db, client):
    run_id = await _activate(skill="strategy-optimization")
    await _seed_exec_snapshot(client)
    await _seed_perf_snapshot(client)
    async with mcp_session(HERMES_TOK) as sess:
        ev = (await sess.call_tool("get_snapshot", {"snapshot_id": "snap-exec-1"})).structured_content["evidence_id"]
        other = (await sess.call_tool("get_snapshot", {"snapshot_id": "snap-perf-1"})).structured_content["evidence_id"]
        base = {
            "hypothesis": "h",
            "observed_problem": "p",
            "proposed_change": "c",
            "evaluation_metrics": ["m"],
            "acceptance_criteria": ["a"],
            "supporting_evidence": [ev],
        }
        res = await sess.call_tool("create_experiment", base)
        assert res.is_error and "invalidation_conditions" in res.content[0].text
        for missing in ("devils_advocate", "pre_mortem", "prior_evidence"):
            args = {**base, **_challenge_tool(ev), missing: ""}
            res = await sess.call_tool("create_experiment", args)
            assert res.is_error and f"thesis_challenge.{missing} is empty" in res.content[0].text
        # the counter-case must use the SAME evidence as the hypothesis
        res = await sess.call_tool("create_experiment", {**base, **_challenge_tool(other)})
        assert res.is_error and "same evidence" in res.content[0].text
        res = await sess.call_tool("create_experiment", {**base, **_challenge_tool(ev)})
        assert not res.is_error, res.content
        exp_id = res.structured_content["experiment_id"]
    spec = (await client.get(f"/v1/experiments/{exp_id}", headers=H(READ_TOK))).json()["spec"]["spec"]
    assert spec["invalidation_conditions"] == _challenge_tool(ev)["invalidation_conditions"]
    assert spec["thesis_challenge"]["challenge_evidence"] == [ev]
    from alt_agi.contracts.core import ExperimentSpecification

    model = ExperimentSpecification.model_validate(
        {k: v for k, v in spec.items() if k in ExperimentSpecification.model_fields}
    )
    assert model.thesis_challenge.challenge_evidence == [ev] and model.invalidation_conditions
    assert run_id


async def test_non_agent_principal_reads_are_not_recorded_or_citable(db, client):
    """A read-scope dashboard token reading /mcp during an active run creates no ledger entry."""
    run_id = await _activate(skill="performance-evaluation")
    await _seed_perf_snapshot(client)
    async with mcp_session(READ_TOK) as dash:
        res = await dash.call_tool("get_snapshot", {"snapshot_id": "snap-perf-1"})
        assert not res.is_error, res.content
        assert "evidence_id" not in res.structured_content
    assert await ledger_rows(run_id) == []
    async with mcp_session(HERMES_TOK) as sess:
        snap = (await sess.call_tool("get_snapshot", {"snapshot_id": "snap-perf-1"})).structured_content
        assert snap["evidence_id"].startswith("ev_")
    async with mcp_session(READ_TOK) as dash:
        # the dashboard can neither reference the agent's evidence nor mint new evidence
        res = await dash.call_tool(
            "calc",
            {"expression": "sum(r)", "variables": {"r": {"ref": snap["evidence_id"], "path": "payload.daily_returns"}}},
        )
        assert res.is_error and "only inside an alt-agi agent run" in res.content[0].text
        await dash.call_tool("list_experiments", {})
    rows = await ledger_rows(run_id)
    assert [r["tool"] for r in rows] == ["get_snapshot"]
    # a write-scope non-agent principal reading during the run is not recorded either
    async with mcp_session(RESEARCH_TOK) as res_sess:
        out = (await res_sess.call_tool("get_snapshot", {"snapshot_id": "snap-perf-1"})).structured_content
        assert "evidence_id" not in out
    assert len(await ledger_rows(run_id)) == 1


async def test_over_cap_read_returns_data_is_citable_not_referenceable(db, client, monkeypatch):
    run_id = await _activate(skill="performance-evaluation")
    await _seed_perf_snapshot(client)
    monkeypatch.setattr(settings, "EVIDENCE_MAX_ENTRIES_PER_RUN", 1)
    async with mcp_session(HERMES_TOK) as sess:
        first = (await sess.call_tool("get_snapshot", {"snapshot_id": "snap-perf-1"})).structured_content
        assert "evidence_payload_kept" not in first
        over = (await sess.call_tool("get_snapshot", {"snapshot_id": "snap-perf-1"})).structured_content
        # the agent still gets the data, flagged as digest-only
        assert over["payload"]["daily_returns"] == first["payload"]["daily_returns"]
        assert over["evidence_payload_kept"] is False and "1 evidence entries" in over["evidence_note"]
        res = await sess.call_tool(
            "calc",
            {"expression": "sum(r)", "variables": {"r": {"ref": over["evidence_id"], "path": "payload.daily_returns"}}},
        )
        assert res.is_error and "cannot be referenced by path" in res.content[0].text
        # citing it needs only the digest → accepted
        pub = await sess.call_tool(
            "publish_advisory_analysis",
            {
                "summary": "s",
                "observations": [{"statement": "five daily returns recorded", "grounded_in": [over["evidence_id"]]}],
            },
        )
        assert not pub.is_error, pub.content
    rows = await ledger_rows(run_id)
    assert [r["payload_kept"] for r in rows] == [True, False]


def test_load_skill_text_reads_reviewed_skill_and_rejects_bad_names():
    text = service.load_skill_text("regime-review")
    assert text and "regime-review" in text and "shared context" in text
    for bad in ("../etc", "_shared", ".hidden", "no-such-skill", ""):
        assert service.load_skill_text(bad) is None


def test_agent_profile_disables_skill_crud():
    import pathlib

    import yaml

    cfg = yaml.safe_load(pathlib.Path("agent-profiles/hermes/altagi/config.yaml").read_text())
    # Hermes learning is on (agentic-first): memory + its own skills, writes auto-applied …
    assert {"skills", "memory", "session_search"}.isdisjoint(cfg["agent"]["disabled_toolsets"])
    assert cfg["memory"]["memory_enabled"] is True and cfg["memory"]["write_approval"] is False
    # … but the reviewed alt-agi skills are a read-only mount the agent cannot edit, and no
    # shell / file / web / delegation tool is enabled
    assert (cfg.get("skills") or {}).get("external_dirs") == ["/opt/altagi-skills"]
    assert {"terminal", "file", "web", "code_execution"} <= set(cfg["agent"]["disabled_toolsets"])


def test_agent_profile_exposes_exactly_the_mcp_tools():
    import pathlib

    import yaml

    from alt_agi.mcp_server.server import CHAT_ONLY_TOOLS, TOOL_NAMES

    cfg = yaml.safe_load(pathlib.Path("agent-profiles/hermes/altagi/config.yaml").read_text())
    altagi = cfg["mcp_servers"]["altagi"]
    reads, writes = altagi["tools"]["include"], cfg["mcp_servers"]["altagi_write"]["tools"]["include"]
    include = reads + writes
    # drift is caught; a person's pot changes are chat-only. Spec 0003's office reads (get_briefing,
    # get_role_scorecards) reach the profiles with the skills that use them (spec 0007: agent-profiles/).
    office_reads = {"get_briefing", "get_role_scorecards"}
    assert set(include) == set(TOOL_NAMES) - set(CHAT_ONLY_TOOLS) - office_reads and len(include) == len(set(include))
    assert "report_no_op" in writes and not any(t.startswith(("publish_", "create_", "begin_", "end_")) for t in reads)
    # a delegated reviewer gets the read server only, no inherited MCP toolsets
    assert cfg["delegation"]["inherit_mcp_toolsets"] is False
    assert cfg["_config_version"] == 59  # Hermes v1.0.5
    assert "connect_timeout" not in altagi  # deprecated in Hermes v1.0.5
    assert altagi["url"] == "${ALT_AGI_MCP_URL}" and "${ALT_AGI_HERMES_TOKEN}" in altagi["headers"]["Authorization"]
    assert cfg["model"]["default"] == "${LLM_MODEL}"
    assert cfg["agent"]["max_turns"] >= 60  # pipeline-audit needs ~20-30 tool calls
    # second wall-clock guard: Hermes wraps up before alt-agi's run timeout stops the run
    budget = cfg["agent"]["run_budget_seconds"]
    default_timeout = type(settings).model_fields["AGENT_RUN_TIMEOUT_SECONDS"].default
    assert 0.9 * default_timeout <= budget < default_timeout
    assert cfg["providers"]["openai"] == {"base_url": "${LLM_BASE_URL}", "key_env": "LLM_API_KEY"}


def test_mattermost_chat_writes_need_human_approval_in_hermes():
    """Direct Hermes ↔ Mattermost chat: the chat principal's servers only — reads + run
    registration (trusted) and exactly two writes behind Hermes' own approval gate
    (trust: untrusted; approvers from MATTERMOST_APPROVERS, approvers_only). Never the cron /
    API-server servers, delegation or a shell; cron never sees the chat servers."""
    import pathlib

    import yaml

    from alt_agi.mcp_server.server import CHAT_EXPLICIT_TOOLS, CHAT_IMPLICIT_TOOLS, TOOL_NAMES

    cfg = yaml.safe_load(pathlib.Path("agent-profiles/hermes/altagi/config.yaml").read_text())
    chat = cfg["platform_toolsets"]["mattermost"]
    assert set(chat) == {
        "altagi_chat",
        "altagi_chat_write",
        "altagi_chat_journal",
        "memory",
        "skills",
        "session_search",
    }
    assert not {"altagi", "altagi_write", "delegation", "terminal", "file", "web", "code_execution"} & set(chat)
    servers = cfg["mcp_servers"]
    read, write, journal = servers["altagi_chat"], servers["altagi_chat_write"], servers["altagi_chat_journal"]
    for srv in (read, write, journal):
        assert "${ALT_AGI_HERMES_CHAT_TOKEN}" in srv["headers"]["Authorization"]  # its own principal / run slot
    assert read["trust"] == "full" and write["trust"] == "untrusted"  # Hermes' human-in-the-loop
    # tiers: explicit (rules, holdings, ideas) behind approval; implicit (journal, undo) trusted
    assert set(write["tools"]["include"]) == {"create_experiment", "publish_advisory_analysis", *CHAT_EXPLICIT_TOOLS}
    # + report_capability_gap (spec 0005): a gap note changes nothing, so it needs no approval
    assert journal["trust"] == "full"
    assert set(journal["tools"]["include"]) == {*CHAT_IMPLICIT_TOOLS, "report_capability_gap"}
    reads = set(servers["altagi"]["tools"]["include"])
    assert set(read["tools"]["include"]) == reads | {"begin_run", "end_run"} and reads | {
        "begin_run",
        "end_run",
    } <= set(TOOL_NAMES)
    assert cfg["approvals"] == {"approvers": "${MATTERMOST_APPROVERS}", "approvers_only": True}  # never ["*"]
    for platform in ("cron", "api_server"):
        assert not {"altagi_chat", "altagi_chat_write", "altagi_chat_journal"} & set(cfg["platform_toolsets"][platform])
    public = yaml.safe_load(pathlib.Path("agent-profiles/hermes/altagi-public/config.yaml").read_text())
    assert "mattermost" not in (public.get("platform_toolsets") or {})  # only the account profile chats
