"""Strategy Lab P1 (spec 0017): an idea in #lab → @quant's intake → @analyst's research → feedback.

The knowledge catalog is published by the alt-backend runner only and each version is immutable;
research cites it, takes its costs from it and quotes findings' do_not_retry exactly; research runs on
the public principal and reads no account data.
"""

from __future__ import annotations

import copy
import json
import uuid
from typing import Any

import pytest

from alt_agi.agent_tier import service
from alt_agi.config import settings
from alt_agi.storage.agent_runs import AgentRunRepo
from alt_agi.storage.duckdb_database import get_duck
from tests.integration.test_agent_tier import (  # noqa: F401 — fixtures
    ADMIN_TOK,
    HERMES_TOK,
    READ_TOK,
    TOKENS,
    H,
    auth_on,
    client,
    db,
    mcp_session,
)

CHAT_TOK = "hermes-chat-token-0123456789abcdef"
PUBLIC_TOK = "hermes-public-token-0123456789abcdef"
RUNNER_TOK = "experiment-runner-token-0123456789abcdef"
DAY = "2026-12-15"

KNOWLEDGE: dict[str, Any] = {
    "version": "4048c8576a2cb976",
    "schema": "lab-knowledge/1",
    "findings": [{
        "id": "F-0009", "title": "single-stock swing fails", "status": "active", "kind": "no-edge",
        "family": "swing", "implication": "stop",
        "do_not_retry": ["Another daily-bar single-stock swing family at 15+ bps per side without a new data "
                         "or cost advantage"],
        "evidence": ["T-2026-12-23-swing-relative-strength"],
    }],
    "datasets": [{"id": "daily-sip-2015-2026", "status": "published",
                  "period": {"start": "2015-10-01", "end": "2026-12-18"}}],
    "cost_model": {"charged_by_trials": {"base": {"stock_side_bps": 15.0, "cash_side_bps": 2.0},
                                         "stress": {"stock_side_bps": 30.0, "cash_side_bps": 4.0}}},
    "trial_rules": {"templates": {"beat-cash-v1": {}}},
    "global_trials": {"n_trials": 55},
    "sdk": {"building_blocks": [], "v1_limits": ["daily bars only"]},
}

IDEA = {
    "title": "Daily swing on strong stocks",
    "owner_words": "buy the strongest stocks when they break out and hold them a few weeks",
    "universe": "liquid US stocks above $10", "cadence": "daily close", "entries": "20-day high breakout",
    "exits": "close below the 50-day average", "risk": "1% per position, 15% max drawdown",
    "goal": "beat cash by 3 points a year", "thread_ref": "post123",
}


@pytest.fixture(autouse=True)
def lab_principals(monkeypatch, auth_on):  # noqa: F811
    tokens = [
        *json.loads(TOKENS),
        {"name": "hermes-chat", "token": CHAT_TOK, "scopes": ["write"], "environments": ["paper"]},
        {"name": "hermes-public", "token": PUBLIC_TOK, "scopes": ["write"], "environments": ["public"]},
        {"name": "experiment-runner", "token": RUNNER_TOK, "scopes": ["write"]},
    ]
    monkeypatch.setattr(settings, "API_TOKENS", json.dumps(tokens))
    monkeypatch.setattr(settings, "AGENT_PRINCIPALS", "hermes,hermes-chat,hermes-public")
    monkeypatch.setattr(settings, "AGENT_CHAT_PRINCIPALS", "hermes-chat")
    monkeypatch.setattr(settings, "AGENT_PUBLIC_PRINCIPALS", "hermes-public")
    monkeypatch.setattr(settings, "EXPERIMENT_RUNNER_PRINCIPALS", "experiment-runner")
    service.state().chat = None
    service.state().active = None
    yield
    service.state().chat = None
    service.state().active = None


async def publish_knowledge(client, body: dict[str, Any] | None = None, tok: str = RUNNER_TOK):  # noqa: F811
    return await client.put("/v1/lab/knowledge", json=body or KNOWLEDGE, headers=H(tok))


async def intake(idea: dict[str, Any] | None = None) -> dict[str, Any]:
    """@quant's strategy-intake chat run saves the idea; returns the stored idea."""
    async with mcp_session(CHAT_TOK) as chat:
        run = await chat.call_tool("begin_run", {"skill": "strategy-intake", "session_date": DAY, "label": "t"})
        assert not run.is_error, run.content
        saved = await chat.call_tool("lab_save_idea", {"idea": idea or IDEA})
        assert not saved.is_error, saved.content
        end = (await chat.call_tool("end_run", {})).structured_content
        assert end["verified"] is True, end
    return saved.structured_content


def report_for(idea_id: str, **over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "idea_id": idea_id, "knowledge_version": KNOWLEDGE["version"],
        "record_matches": [{"finding_id": "F-0009", "why": "a daily single-stock swing family",
                            "do_not_retry": KNOWLEDGE["findings"][0]["do_not_retry"]}],
        "cost": {"knowledge_version": KNOWLEDGE["version"], "turnover_per_year": 10.0,
                 "cost_bps_per_side": 15.0, "annual_cost_pct": 1.5, "expected_gross_edge_pct": 2.0,
                 "note": "costs eat most of the edge"},
        "data": "covered by daily-sip-2015-2026",
        "published_evidence": [],
        "verdict": "already_failed",
        "reasons": ["F-0009 lists this family under do_not_retry"],
    }
    base.update(over)
    return base


async def research(report: dict[str, Any]) -> Any:
    """@analyst's strategy-research run on the public principal."""
    async with mcp_session(PUBLIC_TOK) as pub:
        run = await pub.call_tool("begin_run", {"skill": "strategy-research", "session_date": DAY,
                                                "subject": f"slot-{uuid.uuid4().hex[:8]}", "label": "t"})
        assert not run.is_error, run.content
        ideas = await pub.call_tool("list_lab_ideas", {"state": "RESEARCHING"})
        assert not ideas.is_error, ideas.content
        await pub.call_tool("get_lab_knowledge", {})
        res = await pub.call_tool("lab_publish_research", {"report": report})
        end = (await pub.call_tool("end_run", {})).structured_content
    return res, end


async def test_an_idea_in_lab_gets_questions_then_a_research_report(client, db):  # noqa: F811
    assert (await publish_knowledge(client)).status_code == 201
    idea = await intake()
    assert idea["state"] == "RESEARCHING" and idea["idea"]["owner_words"] == IDEA["owner_words"]
    res, end = await research(report_for(idea["idea_id"]))
    assert not res.is_error, res.content
    assert end["verified"] is True and end["outcome"] == "published"
    r = await client.get(f"/v1/lab/ideas/{idea['idea_id']}", headers=H(READ_TOK))
    assert r.json()["state"] == "FEEDBACK" and r.json()["research"]["verdict"] == "already_failed"
    pending = (await client.get("/v1/lab/reports/pending", headers=H(READ_TOK))).json()["ideas"]
    assert [p["idea_id"] for p in pending] == [idea["idea_id"]]
    # the owner refines it: back to RESEARCHING
    async with mcp_session(CHAT_TOK) as chat:
        await chat.call_tool("begin_run", {"skill": "strategy-intake", "session_date": DAY, "label": "t"})
        again = await chat.call_tool("lab_refine_idea", {"idea_id": idea["idea_id"],
                                                         "idea": {**IDEA, "exits": "a 10% trailing stop"}})
        assert not again.is_error, again.content
        assert (await chat.call_tool("end_run", {})).structured_content["verified"] is True
    assert again.structured_content["state"] == "RESEARCHING"
    # the second report after the refinement is due again (reported_state resets on every state change)
    from alt_agi.storage.repos.lab import LabRepo

    await LabRepo(get_duck()).set_reported(idea["idea_id"], "FEEDBACK", None)
    res, _ = await research(report_for(idea["idea_id"]))
    assert not res.is_error, res.content
    pending = (await client.get("/v1/lab/reports/pending", headers=H(READ_TOK))).json()["ideas"]
    assert [p["idea_id"] for p in pending] == [idea["idea_id"]]


async def test_research_cites_a_do_not_retry_finding_when_the_idea_matches_it(client, db):  # noqa: F811
    await publish_knowledge(client)
    idea = await intake()
    paraphrased = report_for(idea["idea_id"], record_matches=[{
        "finding_id": "F-0009", "why": "swing", "do_not_retry": ["single-stock swing is dead"]}])
    res, _ = await research(paraphrased)
    assert res.is_error and "do_not_retry" in res.content[0].text
    unknown = report_for(idea["idea_id"], record_matches=[{"finding_id": "F-0999", "why": "x"}])
    res, _ = await research(unknown)
    assert res.is_error and "F-0999" in res.content[0].text
    res, _ = await research(report_for(idea["idea_id"]))
    assert not res.is_error
    stored = res.structured_content["research"]["record_matches"][0]
    assert stored["finding_id"] == "F-0009" and stored["do_not_retry"] == KNOWLEDGE["findings"][0]["do_not_retry"]


async def test_cost_check_uses_the_published_cost_model(client, db):  # noqa: F811
    await publish_knowledge(client)
    idea = await intake()
    made_up = report_for(idea["idea_id"], cost={**report_for(idea["idea_id"])["cost"], "cost_bps_per_side": 5.0,
                                                "annual_cost_pct": 0.5})
    res, _ = await research(made_up)
    assert res.is_error and "published cost model" in res.content[0].text
    wrong_math = report_for(idea["idea_id"], cost={**report_for(idea["idea_id"])["cost"], "annual_cost_pct": 0.2})
    res, _ = await research(wrong_math)
    assert res.is_error and "turnover x bps/100" in res.content[0].text
    stale = report_for(idea["idea_id"], knowledge_version="0000000000000000")
    res, _ = await research(stale)
    assert res.is_error and "knowledge version" in res.content[0].text
    stress = report_for(idea["idea_id"], cost={**report_for(idea["idea_id"])["cost"], "cost_bps_per_side": 30.0,
                                               "annual_cost_pct": 3.0})
    res, _ = await research(stress)
    assert not res.is_error, res.content


async def test_knowledge_catalog_publish_is_runner_only_and_versioned(client, db):  # noqa: F811
    for tok in (HERMES_TOK, CHAT_TOK, PUBLIC_TOK, ADMIN_TOK):
        assert (await publish_knowledge(client, tok=tok)).status_code == 403
    assert (await publish_knowledge(client)).status_code == 201
    assert (await publish_knowledge(client)).status_code == 200          # same version, same content: no-op
    changed = copy.deepcopy(KNOWLEDGE)
    changed["global_trials"]["n_trials"] = 99
    assert (await publish_knowledge(client, changed)).status_code == 409  # a version is immutable
    newer = {**changed, "version": "aaaaaaaaaaaaaaaa"}
    assert (await publish_knowledge(client, newer)).status_code == 201
    got = (await client.get("/v1/lab/knowledge", headers=H(READ_TOK))).json()
    assert got["version"] == "aaaaaaaaaaaaaaaa" and got["global_trials"]["n_trials"] == 99
    bad = {k: v for k, v in KNOWLEDGE.items() if k != "cost_model"}
    assert (await publish_knowledge(client, {**bad, "version": "bbbbbbbbbbbbbbbb"})).status_code == 422


async def test_research_runs_on_the_public_principal_and_reads_no_account_data(client, db):  # noqa: F811
    await publish_knowledge(client)
    idea = await intake()
    # the account principal can neither begin a research run nor publish research
    async with mcp_session(HERMES_TOK) as cron:
        begun = await cron.call_tool("begin_run", {"skill": "strategy-research", "session_date": DAY,
                                                   "subject": "s", "label": "t"})
        assert begun.is_error and "public-only principal" in begun.content[0].text
        res = await cron.call_tool("lab_publish_research", {"report": report_for(idea["idea_id"])})
        assert res.is_error
    r = await client.post(f"/v1/lab/ideas/{idea['idea_id']}/research", json=report_for(idea["idea_id"]),
                          headers=H(HERMES_TOK))
    assert r.status_code == 403 and "PUBLIC_PRINCIPAL_ONLY" in r.text
    res, end = await research(report_for(idea["idea_id"]))
    assert not res.is_error and end["verified"] is True
    row = await AgentRunRepo(get_duck()).get(end["run_id"])
    assert row["requested_by"] == "hermes-public"
    # the public token cannot read account records
    async with mcp_session(PUBLIC_TOK) as pub:
        denied = await pub.call_tool("get_performance", {})
        assert denied.is_error


async def test_a_quiet_research_slot_is_a_justified_no_op(client, db):  # noqa: F811
    await publish_knowledge(client)
    async with mcp_session(PUBLIC_TOK) as pub:
        await pub.call_tool("begin_run", {"skill": "strategy-research", "session_date": DAY, "subject": "s",
                                          "label": "t"})
        read = (await pub.call_tool("list_lab_ideas", {"state": "RESEARCHING"})).structured_content
        assert read["count"] == 0
        nop = await pub.call_tool("report_no_op", {"reason": "no idea waiting", "evidence_ids": [read["evidence_id"]]})
        assert not nop.is_error, nop.content
        end = (await pub.call_tool("end_run", {})).structured_content
    assert end["verified"] is True and end["outcome"] == "no_op"
