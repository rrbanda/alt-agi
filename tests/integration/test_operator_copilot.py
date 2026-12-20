"""Operator Copilot (mode "ask"): POST /v1/copilot/requests {"mode": "ask"} → operator-copilot
run (stubbed gateway, real MCP tools as hermes) → read-only, grounded COPILOT_ANSWER → verified.
Plus its server-side checks: no experiments, no proposals, grounded numbers. Synthetic data only."""
from __future__ import annotations

import pytest

from alt_agi.agent_tier import copilot, service
from alt_agi.config import settings
from alt_agi.storage.agent_runs import AgentRunRepo
from alt_agi.storage.duckdb_database import get_duck
from tests.integration.test_agent_tier import _wait_finished, client, db, mcp_session  # noqa: F401
from tests.integration.test_strategy_copilot import (  # noqa: F401 — fixtures / helpers
    ADMIN_TOK,
    HERMES_TOK,
    SESSION,
    UI_TOK,
    H,
    _agent,
    _call,
    _experiment_args,
    _gw_completed,
    _publish_catalog,
    _refused,
    auth_on,
)

QUESTION = "Is regime sizing helping, and why was AAAA skipped today?"


def _ask_answer(ev: str, *, text: str, not_possible=(), proposals=()) -> dict:
    return {"analysis_kind": "COPILOT_ANSWER", "summary": "Operator Copilot answer",
            "copilot_answer": {"answer_text": text, "proposals": list(proposals),
                               "not_possible": list(not_possible), "grounded_in": [ev]}}


async def test_ask_to_verified_read_only_answer(db, client, monkeypatch):
    async def script(sess, args):
        assert args["mode"] == "ask" and args["max_proposals"] == 0
        reg = await _call(sess, "get_lever_registry", {"lever_id": "regime_sizing"})
        ev = reg["evidence_id"]
        await _call(sess, "publish_advisory_analysis", _ask_answer(
            ev, text=("Too early to say: the regime sizing lever needs 20 complete sessions before alt-agi "
                      "gives a verdict, so it is still collecting data."),
            not_possible=[{"request_fragment": "why was AAAA skipped today", "reason_code": "NO_DATA",
                           "reason": "No decision record for that symbol is stored for today yet."}]))

    fake = _agent(script)
    monkeypatch.setattr(service.agent_harness, "run_skill", fake)
    monkeypatch.setattr(service.agent_harness, "get_run_status", _gw_completed)
    r = await client.post("/v1/copilot/requests", json={"text": QUESTION, "mode": "ask"}, headers=H(UI_TOK))
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["mode"] == "ask"
    row = await _wait_finished(body["run_id"])
    assert row["verified"] is True, row
    assert row["skill"] == "operator-copilot" and row["trigger"] == "copilot"
    label = fake.calls[0]["args"]["untrusted_user_request"]["label"]
    assert "Operator Copilot" in label and "UNTRUSTED USER INPUT" in label
    got = (await client.get(f"/v1/copilot/requests/{body['request_id']}", headers=H(UI_TOK))).json()
    assert got["status"] == "answered" and got["mode"] == "ask"
    assert got["answer"]["proposals"] == [] and got["answer"]["not_possible"][0]["reason_code"] == "NO_DATA"
    assert "read-only" in got["note"]
    n = await db.run_async(lambda: db._db.execute("SELECT COUNT(*) FROM experiment_lifecycle").fetchone()[0])
    assert n == 0


async def _ask_run(run_id: str = "agr_operator00001") -> str:
    repo = AgentRunRepo(get_duck())
    args = {**copilot.copilot_args("cop_" + "c" * 32, QUESTION, 3, "ask"), "strategy_id": "ALT-ORB-01",
            "environment": "paper", "session_date": SESSION}
    await repo.create(run_id=run_id, skill="operator-copilot", trigger="copilot", args=args,
                      session_date=SESSION, requested_by="alt-ui")
    await repo.update(run_id, status="running")
    service.state().active = service.ActiveRun(run_id, "operator-copilot", "agent:hermes-agent", SESSION)
    return run_id


async def test_ask_answer_rejections_and_no_experiments(db, client):
    await _publish_catalog(client)
    await _ask_run()
    async with mcp_session(HERMES_TOK) as sess:
        ev = (await _call(sess, "get_lever_registry", {}))["evidence_id"]
        cat = (await _call(sess, "get_experiment_catalog", {}))["evidence_id"]
        # the run may not queue a backtest
        res = await sess.call_tool("create_experiment", _experiment_args(cat, {"rvol_min": 1.5}))
        assert res.is_error and "not a tool of the operator-copilot skill" in res.content[0].text
        # a NOT_RUNNABLE (free-text) experiment is refused too — not only QUEUED ones
        bad = _experiment_args(cat, {"rvol_min": 1.5})
        bad.pop("variant")
        res = await sess.call_tool("create_experiment", bad)
        assert res.is_error and "not a tool of the operator-copilot skill" in res.content[0].text
        # every other write tool is refused in the MCP layer
        for tool, args in (("publish_execution_analysis", {"summary": "s", "analytics_evidence_id": ev}),
                           ("report_no_op", {"reason": "nothing", "evidence_ids": [ev]}),
                           ("publish_experiment_result", {
                               "experiment_id": "exp-x", "baseline_metrics": {}, "variant_metrics": {},
                               "sample_size": 1, "evidence_ids": [ev]})):
            res = await sess.call_tool(tool, args)
            assert res.is_error and "not a tool of the operator-copilot skill" in res.content[0].text, (
                tool, res.content[0].text[:300])
        # proposals are refused
        msg = await _refused(sess, _ask_answer(ev, text="Here you go.", proposals=[
            {"experiment_id": "exp-x", "parameters": {"rvol_min": 1.5}, "rationale": "x"}]))
        assert "must be empty for an operator question" in msg
        # ungrounded numbers are refused
        msg = await _refused(sess, _ask_answer(ev, text="The lever made 4321.98 dollars last month."))
        assert "4321.98" in msg
        # fragments must quote the question
        msg = await _refused(sess, _ask_answer(ev, text="Collecting.", not_possible=[
            {"request_fragment": "turn off the lever", "reason_code": "OTHER", "reason": "x"}]))
        assert "verbatim" in msg
        # an operator answer need not cite the catalog — any own read grounds it
        await _call(sess, "publish_advisory_analysis", _ask_answer(
            ev, text="Regime sizing is still collecting: 20 complete sessions are needed."))
        assert "already published" in await _refused(sess, _ask_answer(ev, text="Again."))
    n = await db.run_async(lambda: db._db.execute(
        "SELECT COUNT(*) FROM experiment_lifecycle WHERE producer_run_id='agr_operator00001'").fetchone()[0])
    assert n == 0


async def test_mode_validation_and_skill_only_via_copilot(db, client):
    r = await client.post("/v1/copilot/requests", json={"text": "hi", "mode": "execute"}, headers=H(UI_TOK))
    assert r.status_code == 422
    r = await client.post("/v1/agent/runs", json={"skill": "operator-copilot"}, headers=H(ADMIN_TOK))
    assert r.status_code == 422 and "copilot" in r.text
    with pytest.raises(ValueError):
        copilot.copilot_args("cop_" + "d" * 32, "x", 3, "execute")


def test_schedule_refuses_operator_copilot(monkeypatch):
    monkeypatch.setattr(settings, "AGENT_SCHEDULE", "operator-copilot@17:00")
    with pytest.raises(ValueError, match="on-demand only"):
        service.parse_schedule()


async def test_rest_refuses_writes_citing_a_read_only_run(db, client):
    """Defense in depth: even a direct REST write (bypassing the MCP tools) that cites the
    operator-copilot run is refused by provenance."""
    from alt_agi.api.provenance import read_only_run_error
    await _ask_run("agr_operator00002")
    assert read_only_run_error("agr_operator00002", typed_output_type="AdvisoryAnalysis",
                               analysis_kind="COPILOT_ANSWER") is None
    assert read_only_run_error("agr_operator00002", typed_output_type="ExecutionAnalysis")
    assert read_only_run_error("agr_operator00002")                 # experiments / results
    assert read_only_run_error("agr_other", typed_output_type="ExecutionAnalysis") is None
    body = {"experiment_id": "exp-ro", "hypothesis": "h", "baseline_strategy_id": "ALT-ORB-01",
            "created_at": "2030-01-02T21:00:00Z", "model_id": "hermes-agent",
            "producer_run_id": "agr_operator00002"}
    r = await client.post("/v1/experiments", json=body, headers=H(HERMES_TOK))
    assert r.status_code in (403, 422) and "read-only operator-copilot" in r.text
