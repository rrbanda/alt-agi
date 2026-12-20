"""Agent evaluation replays: args.eval runs publish SHADOW_SIMULATION records (invisible to
operational reads, no findings, no experiments, not in the value report) and are compared in
the GET /v1/agent/evals scorecard."""

from __future__ import annotations

from alt_agi.agent_tier import service
from alt_agi.storage.agent_findings import AgentFindingsRepo
from alt_agi.storage.agent_runs import AgentRunRepo
from alt_agi.storage.duckdb_database import get_duck
from tests.integration.test_agent_tier import (  # noqa: F401 — fixtures
    ADMIN_TOK,
    HERMES_TOK,
    READ_TOK,
    H,
    _gw_completed,
    _seed_exec_snapshot,
    _wait_finished,
    auth_on,
    client,
    db,
    mcp_session,
)


async def _eval_run_publishing(client, monkeypatch, *, label="cand-a"):
    from alt_agi.adapters.agent_harness import RunResult

    async def _fake(agent_url, api_key, skill, args, *, session_ref, on_submitted=None, **kw):
        if on_submitted:
            await on_submitted("run_eval1")
        async with mcp_session(HERMES_TOK) as sess:
            ev = (await sess.call_tool("get_snapshot", {"snapshot_id": "snap-exec-1"})).structured_content["evidence_id"]
            res = await sess.call_tool("publish_session_debrief", {
                "summary": "No fills to review.", "evidence_ids": [ev],
                "disagreements": [{"statement": "The regime looked wrong.", "kind": "inference", "grounded_in": [ev]}],
            })
            assert not res.is_error, res.content
            exp = await sess.call_tool("create_experiment", {
                "hypothesis": "h", "observed_problem": "p", "proposed_change": "c", "evaluation_metrics": ["m"],
                "acceptance_criteria": ["a"], "supporting_evidence": [ev],
            })
            assert exp.is_error
            # session-debrief has no create_experiment tool, so the allowlist refuses
            # before the eval-replay check. Either refusal keeps the experiment uncreated.
            text = exp.content[0].text
            assert "evaluation replay" in text or "not a tool of the session-debrief skill" in text
        return RunResult(run_id="run_eval1", status="completed", skill_loaded=True, skill_sha256="a" * 64)

    monkeypatch.setattr(service.agent_harness, "run_skill", _fake)
    monkeypatch.setattr(service.agent_harness, "get_run_status", _gw_completed)
    r = await client.post("/v1/agent/runs", headers=H(ADMIN_TOK), json={
        "skill": "session-debrief", "args": {"session_date": "2026-12-15", "eval": True, "label": label}})
    assert r.status_code == 202, r.text
    return await _wait_finished(r.json()["run_id"])


async def test_eval_replay_is_isolated_and_scored(db, client, monkeypatch):
    await _seed_exec_snapshot(client)
    row = await _eval_run_publishing(client, monkeypatch)
    assert row["trigger"] == "eval" and row["verified"] is True
    [rid] = [p for p in row["produced_record_ids"]]
    rec = (await client.get(f"/v1/intelligence/{rid}", headers=H(ADMIN_TOK))).json()
    assert rec["context"]["source_type"] == "SHADOW_SIMULATION"
    listed = (await client.get("/v1/intelligence", headers=H(ADMIN_TOK),
                               params={"environment": "paper", "skill_name": "session-debrief"})).json()
    assert rid not in {i["intelligence_id"] for i in listed["items"]}  # not operational
    assert await AgentFindingsRepo(db).list() == []  # no findings from a replay
    value = (await client.get("/v1/agent/value", headers=H(READ_TOK))).json()
    assert value["runs"]["total"] == 0  # replays are not counted
    card = (await client.get("/v1/agent/evals", headers=H(READ_TOK))).json()
    [group] = [g for g in card["groups"] if g["trigger"] == "eval"]
    assert group["label"] == "cand-a" and group["runs"] == 1 and group["verified_rate"] == 1.0
    assert len(group["skill_sha256"]) == 64 and group["avg_tool_failures"] == 1.0  # the refused create_experiment
    assert (await AgentRunRepo(get_duck()).get(row["run_id"]))["args"]["eval"] is True
