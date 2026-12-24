"""Hermes memory and the public / account profile split: tool failures are recorded, the
account profile's runs count as non-public, the public-only principal reads public data only."""

from __future__ import annotations

import json

import pytest

from alt_agi.agent_tier.evidence import run_exposure
from alt_agi.config import settings
from alt_agi.storage.agent_learning import AgentLearningRepo
from alt_agi.storage.duckdb_database import get_duck
from tests.integration.test_agent_tier import (  # noqa: F401 — fixtures
    HERMES_TOK,
    READ_TOK,
    _activate,
    auth_on,
    client,
    db,
    mcp_session,
)

PUBLIC_TOK = "hermes-public-token-0123456789abcdef"


@pytest.fixture
def public_principal(monkeypatch):
    tokens = json.loads(settings.API_TOKENS.get_secret_value()) + [
        {"name": "hermes-public", "token": PUBLIC_TOK, "scopes": ["write"], "environments": ["public"]}
    ]
    monkeypatch.setattr(settings, "API_TOKENS", json.dumps(tokens))
    monkeypatch.setattr(settings, "AGENT_PRINCIPALS", "hermes,hermes-public")


async def test_failed_tool_calls_are_recorded_with_an_id(db):
    run_id = await _activate(skill="pipeline-audit")
    async with mcp_session(HERMES_TOK) as sess:
        res = await sess.call_tool("get_intelligence", {"intelligence_id": "no-such-record"})
        assert res.is_error and res.content[0].text.startswith("[failure_id: tf_")
    [row] = await AgentLearningRepo(get_duck()).failures_for_run(run_id)
    assert row["tool"] == "get_intelligence" and "no-such-record" not in row["error_class"]
    async with mcp_session(READ_TOK) as sess:  # not an agent principal: not recorded
        res = await sess.call_tool("get_intelligence", {"intelligence_id": "nope"})
        assert "failure_id" not in res.content[0].text


async def test_account_profile_runs_count_as_non_public_with_memory_on(db, monkeypatch, public_principal):
    monkeypatch.setattr(settings, "AGENT_MEMORY_ENABLED", True)
    async with mcp_session(HERMES_TOK) as sess:  # account profile (hermes)
        run_id = (await sess.call_tool("begin_run", {"skill": "regime-review", "session_date": "2026-12-15"})
                  ).structured_content["run_id"]
        await sess.call_tool("end_run", {})
    assert (await run_exposure(run_id)).read_non_public is True
    async with mcp_session(PUBLIC_TOK) as sess:  # public profile (hermes-public)
        res = await sess.call_tool("begin_run", {"skill": "catalyst-review", "session_date": "2026-12-15"})
        assert not res.is_error, res.content
        public_run = res.structured_content["run_id"]
        await sess.call_tool("end_run", {})
    assert (await run_exposure(public_run)).read_non_public is False
    monkeypatch.setattr(settings, "AGENT_MEMORY_ENABLED", False)
    assert (await run_exposure(run_id)).read_non_public is False  # reads only


async def test_public_principal_reads_public_records_only(db, client, public_principal):
    from tests.integration.test_pipeline_audit import REC, _seed_regime

    await _seed_regime(client)
    async with mcp_session(PUBLIC_TOK) as sess:
        await sess.call_tool("begin_run", {"skill": "regime-review", "session_date": "2026-12-15"})
        res = await sess.call_tool("list_intelligence", {"session_date": "2026-12-15", "skill_name": "market-regime"})
        assert not res.is_error, res.content  # default environment=paper would be a 403: dropped → public
        assert REC in json.dumps(res.structured_content)
        snaps = await sess.call_tool("list_snapshots", {"snapshot_type": "EXECUTIONS"})
        assert not snaps.is_error
        assert all(i.get("source_type") == "PUBLIC_OBSERVATION" for i in snaps.structured_content.get("items", []))


async def test_public_principal_reads_paper_defaulting_endpoints_as_public(db, client, public_principal):
    """#174: a dropped environment came back as the endpoint's paper default → 403."""
    from tests.integration.test_pipeline_audit import SESSION, _seed_regime

    await _seed_regime(client)
    async with mcp_session(PUBLIC_TOK) as sess:
        await sess.call_tool("begin_run", {"skill": "premarket-check", "session_date": SESSION})
        res = await sess.call_tool("get_session_summary", {"session_date": SESSION})
        assert not res.is_error, res.content[0].text


async def test_public_run_with_an_unknown_evidence_id_gets_the_grounding_error(db, client, public_principal):
    """#175: one mistyped id made the data scope paper → a misleading 403 PAPER_ACTUAL."""
    from tests.integration.test_pipeline_audit import REC, SESSION, _seed_regime

    await _seed_regime(client)
    async with mcp_session(PUBLIC_TOK) as sess:
        await sess.call_tool("begin_run", {"skill": "premarket-check", "session_date": SESSION})
        ev = (await sess.call_tool("get_intelligence", {"intelligence_id": REC})).structured_content["evidence_id"]
        res = await sess.call_tool("publish_advisory_analysis", {
            "analysis_kind": "PREMARKET_CHECK",
            "summary": "Premarket check: records present, nothing to flag.",
            "checks": [{"check": "regime present", "record_ids": [REC], "outcome": "pass",
                        "grounded_in": [ev, ev.rsplit("_", 1)[0]]}],  # the id without its nonce
            "defects": [],
        })
        assert res.is_error
        text = res.content[0].text
        assert "unknown evidence id" in text and "ENVIRONMENT_FORBIDDEN" not in text, text


async def test_public_run_citing_another_runs_evidence_is_refused(db, client, public_principal):
    """#175 guard: an id from another run (here an account run's) is never judged public."""
    from tests.integration.test_pipeline_audit import REC, SESSION, _seed_regime

    await _seed_regime(client)
    async with mcp_session(HERMES_TOK) as sess:
        await sess.call_tool("begin_run", {"skill": "session-debrief", "session_date": SESSION})
        foreign = (await sess.call_tool("get_intelligence", {"intelligence_id": REC})).structured_content["evidence_id"]
        await sess.call_tool("end_run", {})
    async with mcp_session(PUBLIC_TOK) as sess:
        await sess.call_tool("begin_run", {"skill": "premarket-check", "session_date": SESSION})
        ev = (await sess.call_tool("get_intelligence", {"intelligence_id": REC})).structured_content["evidence_id"]
        res = await sess.call_tool("publish_advisory_analysis", {
            "analysis_kind": "PREMARKET_CHECK",
            "summary": "Premarket check: records present, nothing to flag.",
            "checks": [{"check": "regime present", "record_ids": [REC], "outcome": "pass",
                        "grounded_in": [ev, foreign]}],
            "defects": [],
        })
        text = res.content[0].text
        assert res.is_error and "HTTP 422" in text and "another agent run" in text, text
