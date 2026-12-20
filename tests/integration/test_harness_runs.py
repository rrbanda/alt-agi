"""Runs the harness starts itself: begin_run registers (with admission rules), the run's
writes are checked as usual, end_run verifies; abandoned runs time out."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from alt_agi.agent_tier import harness_runs, service
from alt_agi.config import settings
from alt_agi.storage.agent_runs import AgentRunRepo
from alt_agi.storage.duckdb_database import get_duck
from tests.integration.test_agent_tier import (  # noqa: F401 — fixtures
    HERMES_TOK,
    READ_TOK,
    _seed_exec_snapshot,
    auth_on,
    client,
    db,
    mcp_session,
)

TRADING_DAY = "2026-12-15"


async def _begin(sess, skill="session-debrief", day=TRADING_DAY):
    return await sess.call_tool("begin_run", {"skill": skill, "session_date": day, "label": "altagi-test"})


async def test_begin_publish_end_is_verified(db, client):
    await _seed_exec_snapshot(client)
    async with mcp_session(HERMES_TOK) as sess:
        res = await _begin(sess)
        assert not res.is_error, res.content
        run = res.structured_content
        assert run["session_date"] == TRADING_DAY and run["environment"] == "paper" and len(run["skill_sha256"]) == 64
        ev = (await sess.call_tool("get_snapshot", {"snapshot_id": "snap-exec-1"})).structured_content["evidence_id"]
        pub = await sess.call_tool("publish_session_debrief", {"summary": "No fills to review.", "evidence_ids": [ev]})
        assert not pub.is_error, pub.content
        end = await sess.call_tool("end_run", {"note": "done"})
        assert not end.is_error, end.content
        assert end.structured_content["verified"] is True and end.structured_content["outcome"] == "published"
    row = await AgentRunRepo(get_duck()).get(run["run_id"])
    assert row["trigger"] == "harness" and row["status"] == "completed" and row["verified"] is True
    assert row["runtime"]["initiated_by"] == "hermes" and row["runtime"]["label"] == "altagi-test"
    assert service.state().active is None


async def test_end_without_output_is_unverified(db):
    async with mcp_session(HERMES_TOK) as sess:
        assert not (await _begin(sess)).is_error
        end = await sess.call_tool("end_run", {})
        assert end.structured_content["verified"] is False and "no records" in end.structured_content["problems"]


async def test_admission_refusals(db):
    async with mcp_session(HERMES_TOK) as sess:
        text = (await _begin(sess, day="2026-12-19")).content[0].text  # a Saturday
        assert "not a trading day" in text
        text = (await _begin(sess, skill="strategy-copilot")).content[0].text
        assert "not a schedulable" in text
        assert not (await _begin(sess)).is_error
        text = (await _begin(sess, skill="regime-review")).content[0].text
        assert "busy" in text
        await sess.call_tool("end_run", {})
        # a verified run of the same skill/session → duplicate (simulate the verified flag)
        rows = await AgentRunRepo(get_duck()).attempts_for(skill="session-debrief", trigger="harness", session_date=TRADING_DAY)
        await AgentRunRepo(get_duck()).update(rows[-1]["run_id"], verified=True)
        assert "duplicate" in (await _begin(sess)).content[0].text
        text = (await sess.call_tool("end_run", {})).content[0].text
        assert "no active" in text


async def test_only_agent_principals_may_begin(db):
    async with mcp_session(READ_TOK) as sess:
        res = await _begin(sess)
        assert res.is_error and "agent harness principal only" in res.content[0].text


async def test_abandoned_run_times_out(db):
    async with mcp_session(HERMES_TOK) as sess:
        run_id = (await _begin(sess)).structured_content["run_id"]
    later = datetime.now(UTC) + timedelta(seconds=settings.AGENT_RUN_TIMEOUT_SECONDS + 5)
    assert await harness_runs.expire_abandoned(later) == run_id
    row = await AgentRunRepo(get_duck()).get(run_id)
    assert row["status"] == "timeout" and "never called end_run" in row["error"]
    assert service.state().active is None
