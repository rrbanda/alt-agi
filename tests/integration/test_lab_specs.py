"""Strategy Lab P2 (spec 0017): a StrategySpec is stored only through the owner's approval (Hermes' untrusted
chat server runs lab_submit_spec only after the owner approves it in the thread), is frozen afterwards and
counts one trial before any code exists."""

from __future__ import annotations

import copy
from typing import Any

from tests.integration.test_agent_tier import H, client, db, mcp_session  # noqa: F401 — fixtures
from tests.integration.test_lab import (  # noqa: F401 — fixtures
    CHAT_TOK,
    DAY,
    KNOWLEDGE,
    HERMES_TOK,
    PUBLIC_TOK,
    READ_TOK,
    RUNNER_TOK,
    auth_on,
    intake,
    lab_principals,
    publish_knowledge,
    report_for,
    research,
)


def spec_for(idea_id: str, **over: Any) -> dict[str, Any]:
    vec = {"geometric": [400, 0.0005, 260]}
    base: dict[str, Any] = {
        "schema": "altoguarda.strategy-spec.v1", "strategy_id": "spy-trend", "package": "spy_trend",
        "version": "1.0.0", "hypothesis": "SPY above its 210-day average beats cash by 3 points a year.",
        "cadence": "daily", "universe": {"kind": "instruments", "instruments": ["SPY"]},
        "rules": {"signals": ["SPY close vs its 210-day SMA"], "entries": ["hold SPY above the SMA"],
                  "exits": ["cash below the SMA"], "sizing": "100% SPY or cash",
                  "building_blocks": ["app.strategy_sdk.screens.above_sma"]},
        "pass_rule": {"template": "beat-cash-v1", "overrides": {"max_drawdown": -0.12}},
        "test_vectors": [
            {"name": "up", "day": "2024-05-30", "instruments": {"SPY": vec}, "expect": {"rebalance": {"SPY": 1.0}}},
            {"name": "mid-month", "day": "2024-05-15", "instruments": {"SPY": vec}, "expect": {"no_decision": True}},
        ],
        "source": {"idea_id": idea_id},
    }
    base.update(over)
    return base


async def idea_in_feedback(client) -> str:  # noqa: F811
    await publish_knowledge(client)
    idea = await intake()
    res, _ = await research(report_for(idea["idea_id"], verdict="doubtful", record_matches=[]))
    assert not res.is_error, res.content
    return idea["idea_id"]


async def submit(token: str, spec: dict[str, Any], skill: str | None = "strategy-spec") -> Any:
    async with mcp_session(token) as sess:
        if skill:
            run = await sess.call_tool("begin_run", {"skill": skill, "session_date": DAY, "label": "t"})
            assert not run.is_error, run.content
        res = await sess.call_tool("lab_submit_spec", {"spec": spec})
        end = (await sess.call_tool("end_run", {})).structured_content if skill else None
    return res, end


async def test_spec_needs_the_owners_approval_and_is_frozen_after(client, db):  # noqa: F811
    idea_id = await idea_in_feedback(client)
    spec = spec_for(idea_id)
    # never from a cron principal, nor from the chat principal outside its strategy-spec run
    async with mcp_session(HERMES_TOK) as cron:
        assert (await cron.call_tool("lab_submit_spec", {"spec": spec})).is_error
    r = await client.post(f"/v1/lab/ideas/{idea_id}/spec", json=spec, headers=H(HERMES_TOK))
    assert r.status_code == 403 and "OWNER_APPROVAL_REQUIRED" in r.text
    res, _ = await submit(CHAT_TOK, spec, skill="strategy-intake")
    assert res.is_error
    relaxed = copy.deepcopy(spec)
    relaxed["pass_rule"]["overrides"] = {"max_drawdown": -0.30}
    res, _ = await submit(CHAT_TOK, relaxed)
    assert res.is_error
    # the approved call (Hermes ran it after the owner's approval)
    res, end = await submit(CHAT_TOK, spec)
    assert not res.is_error, res.content
    assert end["verified"] is True and end["outcome"] == "published"
    stored = res.structured_content
    assert stored["state"] == "APPROVED" and stored["spec"]["spec"]["strategy_id"] == "spy-trend"
    assert len(stored["spec"]["digest"]) == 16 and stored["spec"]["approved_by"] == "hermes-chat"
    # frozen: a second submission is refused, the stored spec is unchanged
    res, _ = await submit(CHAT_TOK, spec_for(idea_id, version="1.0.1"))
    assert res.is_error and "SPEC_FROZEN" in res.content[0].text
    again = (await client.get(f"/v1/lab/ideas/{idea_id}", headers=H(READ_TOK))).json()
    assert again["spec"]["digest"] == stored["spec"]["digest"] and again["spec"]["spec"]["version"] == "1.0.0"


async def test_approval_counts_a_trial_before_any_code_exists(client, db):  # noqa: F811
    idea_id = await idea_in_feedback(client)
    before = (await client.get("/v1/lab/knowledge", headers=H(READ_TOK))).json()["global_trials"]
    assert before == {"n_trials": 55, "recorded": 55, "approved_not_recorded": 0}
    res, _ = await submit(CHAT_TOK, spec_for(idea_id))
    assert not res.is_error, res.content
    after = (await client.get("/v1/lab/knowledge", headers=H(READ_TOK))).json()["global_trials"]
    assert after["n_trials"] == 56 and after["approved_not_recorded"] == 1
    # a newer catalog that has not recorded the trial yet never lowers the count ...
    newer = {**KNOWLEDGE, "version": "cccccccccccccccc", "global_trials": {"n_trials": 55}}
    assert (await publish_knowledge(client, newer)).status_code == 201
    assert (await client.get("/v1/lab/knowledge", headers=H(READ_TOK))).json()["global_trials"]["n_trials"] == 56
    # ... and once alt-data records it, it is counted once
    spec_id = res.structured_content["spec"]["spec_id"]
    recorded = {**KNOWLEDGE, "version": "dddddddddddddddd",
                "global_trials": {"n_trials": 56, "recorded_lab_specs": [spec_id]}}
    assert (await publish_knowledge(client, recorded)).status_code == 201
    assert (await client.get("/v1/lab/knowledge", headers=H(READ_TOK))).json()["global_trials"]["n_trials"] == 56
    spec = res.structured_content["spec"]
    assert spec["commit_sha"] is None and spec["pr_url"] is None   # no code yet
    runner_view = (await client.get("/v1/lab/specs", headers=H(RUNNER_TOK))).json()["specs"]
    assert [s["spec_id"] for s in runner_view] == [spec["spec_id"]] and runner_view[0]["idea_state"] == "APPROVED"
