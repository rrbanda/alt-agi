"""Chat actions (Hermes' Mattermost platform): the chat principal's begin_run takes alt-agi's
CHAT run slot — a chat action and a scheduled / harness run run side by side, each attributed
to its own principal, each verified like any run. Human approval of the write itself is
Hermes' (an untrusted MCP server in the profile), never alt-agi's."""

from __future__ import annotations

import json

import pytest

from alt_agi.agent_tier import service
from alt_agi.config import settings
from alt_agi.storage.agent_runs import AgentRunRepo
from alt_agi.storage.duckdb_database import get_duck
from tests.integration.test_agent_tier import (  # noqa: F401 — fixtures
    ADMIN_TOK,
    HERMES_TOK,
    TOKENS,
    H,
    _seed_exec_snapshot,
    auth_on,
    client,
    db,
    mcp_session,
)

CHAT_TOK = "hermes-chat-token-0123456789abcdef"
TRADING_DAY = "2026-12-15"
SATURDAY = "2026-12-19"


@pytest.fixture(autouse=True)
def chat_on(monkeypatch, auth_on):  # noqa: F811 — the shared fixture first
    tokens = [*json.loads(TOKENS), {"name": "hermes-chat", "token": CHAT_TOK, "scopes": ["write"], "environments": ["paper"]}]
    monkeypatch.setattr(settings, "API_TOKENS", json.dumps(tokens))
    monkeypatch.setattr(settings, "AGENT_PRINCIPALS", "hermes,hermes-chat")
    monkeypatch.setattr(settings, "AGENT_CHAT_PRINCIPALS", "hermes-chat")
    service.state().chat = None
    yield
    service.state().chat = None


async def _begin(sess, skill, day=TRADING_DAY):
    return await sess.call_tool("begin_run", {"skill": skill, "session_date": day, "label": "chat-test"})


async def test_chat_action_runs_beside_a_scheduled_run_and_is_verified(db, client):
    await _seed_exec_snapshot(client)
    async with mcp_session(HERMES_TOK) as cron, mcp_session(CHAT_TOK) as chat:
        main = (await _begin(cron, "session-debrief")).structured_content
        res = await _begin(chat, "chat-action")
        assert not res.is_error, res.content                      # not "busy": its own slot
        run = res.structured_content
        assert run["skill"] == "chat-action" and run["environment"] == "paper"
        assert service.state().active.run_id == main["run_id"] and service.state().chat.run_id == run["run_id"]
        ev = (await chat.call_tool("get_snapshot", {"snapshot_id": "snap-exec-1"})).structured_content["evidence_id"]
        assert ev.startswith(f"ev_{run['run_id'].removeprefix('agr_')[:12]}_")              # chat reads land in the chat run's ledger
        pub = await chat.call_tool(
            "publish_advisory_analysis",
            {"analysis_kind": "CHAT_NOTE", "summary": "The founder asked to keep this fill on record.", "evidence_ids": [ev]},
        )
        assert not pub.is_error, pub.content
        end = (await chat.call_tool("end_run", {"note": "approved"})).structured_content
        assert end["verified"] is True and end["outcome"] == "published"
        assert service.state().chat is None and service.state().active.run_id == main["run_id"]
        # the scheduled run is untouched and still ends as its own run
        assert (await cron.call_tool("end_run", {})).structured_content["run_id"] == main["run_id"]
    row = await AgentRunRepo(get_duck()).get(run["run_id"])
    assert row["trigger"] == "chat" and row["requested_by"] == "hermes-chat" and row["verified"] is True


async def test_slots_are_not_interchangeable(db, client):
    await _seed_exec_snapshot(client)
    async with mcp_session(HERMES_TOK) as cron, mcp_session(CHAT_TOK) as chat:
        assert "may begin only 'chat-action'" in (await _begin(chat, "session-debrief")).content[0].text
        assert "begun only from chat" in (await _begin(cron, "chat-action")).content[0].text
        assert not (await _begin(cron, "session-debrief")).is_error
        cron_ev = (await cron.call_tool("get_snapshot", {"snapshot_id": "snap-exec-1"})).structured_content["evidence_id"]
        assert not (await _begin(chat, "chat-action", day=SATURDAY)).is_error   # chat: any day
        assert "busy" in (await _begin(chat, "chat-action")).content[0].text  # one chat action at a time
        # the chat run cannot cite the scheduled run's evidence
        pub = await chat.call_tool(
            "publish_advisory_analysis", {"analysis_kind": "CHAT_NOTE", "summary": "x", "evidence_ids": [cron_ev]}
        )
        assert pub.is_error
        chat_run = service.state().chat.run_id
    # REST: an agent principal citing the other slot's run is refused
    body = {"producer_run_id": chat_run, "model_id": "agent:test"}
    from alt_agi.services.provenance import provenance_errors

    errs = await provenance_errors(producer="hermes", model_id=body["model_id"], producer_run_id=chat_run)
    assert any("another agent principal's active run" in e for e in errs)
    errs = await provenance_errors(producer="hermes-chat", model_id="agent:test", producer_run_id=service.state().active.run_id)
    assert any("another agent principal's active run" in e for e in errs)
    assert not await provenance_errors(producer="hermes-chat", model_id="agent:test", producer_run_id=chat_run)


async def test_chat_action_is_never_started_by_alt_agi(db, client):
    r = await client.post("/v1/agent/runs", json={"skill": "chat-action", "args": {}}, headers=H(ADMIN_TOK))
    assert r.status_code in (400, 409, 422) and "begun only from chat" in r.text
    from alt_agi.agent_tier.schedule import parse_schedule

    with pytest.raises(ValueError, match="begun only from chat"):
        parse_schedule("chat-action@16:50")


async def test_declined_chat_action_is_unverified_and_not_in_the_value_report(db, client):
    async with mcp_session(CHAT_TOK) as chat:
        run_id = (await _begin(chat, "chat-action")).structured_content["run_id"]
        end = (await chat.call_tool("end_run", {"note": "declined"})).structured_content
        assert end["verified"] is False
    assert service.state().chat is None
    value = (await client.get("/v1/agent/value", headers=H(ADMIN_TOK))).json()
    assert value["runs"]["total"] == 0, value["runs"]                # human-approved actions are not autonomous work
    assert (await AgentRunRepo(get_duck()).get(run_id))["trigger"] == "chat"
