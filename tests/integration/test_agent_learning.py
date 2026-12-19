"""Agent learning end to end (docs/concepts/agent-learning.md): a failed MCP tool call of an
active run is recorded → the run proposes a lesson through the gate → later runs receive it
in their instructions (scope-filtered) → it is evaluated and retired; plus the admin API,
authorization, isolation, migration and purge."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, UTC

import pytest

from alt_agi.agent_tier import learning, service
from alt_agi.config import settings
from alt_agi.storage.agent_learning import AgentLearningRepo, NewFailure
from alt_agi.storage.agent_runs import AgentRunRepo
from alt_agi.storage.duckdb_database import get_duck
from tests.integration.test_agent_tier import (  # noqa: F401 — fixtures
    ADMIN_TOK,
    HERMES_TOK,
    READ_TOK,
    H,
    _activate,
    _gw_completed,
    _ledger_entry,
    _wait_finished,
    auth_on,
    client,
    db,
    mcp_session,
)

LESSON = "Fetch a record by an id taken from a list read; guessed ids are rejected as not found."


def _err(res) -> str:
    assert res.isError, res.content
    return res.content[0].text


async def _fail_once(sess) -> str:
    """A deterministic failed tool call (unknown record) → its failure id."""
    text = _err(await sess.call_tool("get_intelligence", {"intelligence_id": "no-such-record"}))
    assert text.startswith("[failure_id: tf_"), text
    return text.split("]")[0].removeprefix("[failure_id: ")


# ── signal ───────────────────────────────────────────────────────────────────


async def test_failed_tool_call_of_an_active_run_is_recorded(db):
    run_id = await _activate(skill="pipeline-audit")
    async with mcp_session(HERMES_TOK) as sess:
        fid = await _fail_once(sess)
        # argument validation failures are recorded too
        bad = _err(await sess.call_tool("propose_lesson", {"text": "x", "failure_ids": ["not-an-id"]}))
        assert bad.startswith("[failure_id: tf_")
    rows = await AgentLearningRepo(get_duck()).failures_for_run(run_id)
    assert [r["failure_id"] for r in rows][0] == fid
    assert rows[0]["tool"] == "get_intelligence" and rows[0]["skill"] == "pipeline-audit"
    assert "no-such-record" not in rows[0]["error_class"]  # values never in the signature
    assert rows[1]["tool"] == "propose_lesson" and rows[1]["error_class"].startswith("validation:")


async def test_failures_outside_a_run_or_by_other_principals_are_not_recorded(db):
    async with mcp_session(HERMES_TOK) as sess:  # no active run
        text = _err(await sess.call_tool("get_intelligence", {"intelligence_id": "nope"}))
        assert "failure_id" not in text
    await _activate(skill="pipeline-audit")
    async with mcp_session(READ_TOK) as sess:  # not an agent principal
        text = _err(await sess.call_tool("get_intelligence", {"intelligence_id": "nope"}))
        assert "failure_id" not in text


# ── reflection + gate ────────────────────────────────────────────────────────


async def test_run_proposes_a_public_lesson_from_its_own_failure(db):
    run_id = await _activate(skill="pipeline-audit")
    async with mcp_session(HERMES_TOK) as sess:
        fid = await _fail_once(sess)
        res = await sess.call_tool("propose_lesson", {"text": LESSON, "failure_ids": [fid]})
        assert not res.isError, res.content
        out = res.structuredContent
    assert out["accepted"] and out["tool"] == "get_intelligence" and out["producer_run_id"] == run_id
    assert out["data_scope"] == "public"  # the run read no non-public evidence
    lesson = await AgentLearningRepo(get_duck()).get_lesson(out["lesson_id"])
    assert lesson["status"] == "active" and lesson["cited_failures"][0]["failure_id"] == fid


async def test_a_run_that_read_account_data_proposes_an_account_lesson(db):
    run_id = await _activate(skill="session-debrief")
    await _ledger_entry(run_id)  # a paper snapshot read (non-public)
    async with mcp_session(HERMES_TOK) as sess:
        fid = await _fail_once(sess)
        res = await sess.call_tool("propose_lesson", {"text": LESSON, "failure_ids": [fid]})
        assert res.structuredContent["data_scope"] == "account"


async def test_gate_refusals(db, monkeypatch):
    run_id = await _activate("agr_learn000001", skill="pipeline-audit")
    async with mcp_session(HERMES_TOK) as sess:
        fid = await _fail_once(sess)
        text = _err(await sess.call_tool("propose_lesson", {"text": "Always retry 3 times.", "failure_ids": [fid]}))
        assert "LESSON_TEXT" in text and "digits" in text
        text = _err(await sess.call_tool("propose_lesson", {"text": LESSON, "failure_ids": ["tf_other_1"]}))
        assert "LESSON_CITATIONS" in text
        ok = await sess.call_tool("propose_lesson", {"text": LESSON, "failure_ids": [fid]})
        assert not ok.isError
        # same failure signature again (other wording) → duplicate
        again = LESSON.replace("guessed", "invented")
        text = _err(await sess.call_tool("propose_lesson", {"text": again, "failure_ids": [fid]}))
        assert "LESSON_DUPLICATE" in text
    # the failure of propose_lesson itself cannot seed a lesson
    rows = await AgentLearningRepo(get_duck()).failures_for_run(run_id)
    own = [r["failure_id"] for r in rows if r["tool"] == "propose_lesson"]
    async with mcp_session(HERMES_TOK) as sess:
        text = _err(await sess.call_tool("propose_lesson", {"text": LESSON, "failure_ids": own[:1]}))
        assert "cannot seed a lesson" in text
    # disabled → refused
    monkeypatch.setattr(settings, "AGENT_LESSONS_ENABLED", False)
    async with mcp_session(HERMES_TOK) as sess:
        text = _err(await sess.call_tool("propose_lesson", {"text": LESSON, "failure_ids": [fid]}))
        assert "LESSONS_DISABLED" in text


async def test_per_run_limit(db, monkeypatch):
    monkeypatch.setattr(settings, "AGENT_LESSONS_MAX_PER_RUN", 1)
    await _activate(skill="pipeline-audit")
    async with mcp_session(HERMES_TOK) as sess:
        fid = await _fail_once(sess)
        bad = _err(await sess.call_tool("calc", {"expression": "a +", "variables": {}}))
        fid2 = bad.split("]")[0].removeprefix("[failure_id: ")
        assert not (await sess.call_tool("propose_lesson", {"text": LESSON, "failure_ids": [fid]})).isError
        text = _err(
            await sess.call_tool(
                "propose_lesson",
                {
                    "text": "Write calc expressions as complete formulas with every operand bound.",
                    "failure_ids": [fid2],
                },
            )
        )
        assert "LESSON_RUN_LIMIT" in text


@pytest.mark.parametrize("skill", ["strategy-copilot", "operator-copilot"])
async def test_copilot_runs_cannot_propose(db, skill):
    await _activate(skill=skill)
    async with mcp_session(HERMES_TOK) as sess:
        fid = await _fail_once(sess)
        text = _err(await sess.call_tool("propose_lesson", {"text": LESSON, "failure_ids": [fid]}))
        assert "LESSON_FORBIDDEN" in text or "read-only operator-copilot" in text


async def test_failure_ids_are_never_evidence(db, client):
    run_id = await _activate(skill="pipeline-audit")
    async with mcp_session(HERMES_TOK) as sess:
        fid = await _fail_once(sess)
        res = await sess.call_tool(
            "report_no_op", {"reason": "nothing", "evidence_ids": [fid]}
        )  # a tf_ id is not a ledger evidence id
        assert res.isError
    from alt_agi.agent_tier.evidence import ledger

    assert fid not in {e["evidence_id"] for e in await ledger().list_for_run(run_id)}


# ── delivery ─────────────────────────────────────────────────────────────────


def _capturing_run_skill(sent: list):
    from alt_agi.adapters.agent_harness import RunResult

    async def _fake(agent_url, api_key, skill, args, *, session_ref, lessons_text="", on_submitted=None, **kw):
        from alt_agi.agent_tier.evidence import run_exposure

        # what the run's exposure looks like while it runs (deliveries are logged before submit)
        exposed = (await run_exposure(session_ref)).read_non_public
        sent.append({"skill": skill, "lessons_text": lessons_text, "exposed": exposed})
        if on_submitted is not None:
            await on_submitted("run_fake1")
        return RunResult(run_id="run_fake1", status="completed", usage={"total_tokens": 10}, skill_loaded=True)

    return _fake


async def _lesson(run: str, skill: str, scope: str, text: str, tool: str = "get_intelligence") -> str:
    repo = AgentLearningRepo(get_duck())
    await AgentRunRepo(get_duck()).create(
        run_id=run, skill=skill, trigger="test", args={}, session_date="2026-12-15", requested_by="t"
    )
    await AgentRunRepo(get_duck()).update(run, status="completed", harness_run_id=f"run_{run[-6:]}")
    fid = await repo.record_failure(
        NewFailure(
            run_id=run,
            skill=skill,
            environment="paper",
            tool=tool,
            error_class=f"cls {text[:12]}",
            message="m",
            args_sha256=None,
        )
    )
    stored = await repo.insert_lesson(
        {
            "lesson_id": f"les_{run[-4:]}",
            "text": text,
            "text_hash": learning.text_hash(text),
            "tool": tool,
            "error_class": f"cls {text[:12]}",
            "data_scope": scope,
            "environment": "paper",
            "proposed_by_run": run,
            "proposed_by_skill": skill,
            "cited_failures": [{"failure_id": fid}],
        },
        max_active=12,
        max_per_tool=2,
        max_per_run=2,
    )
    return stored["lesson_id"]


async def test_every_run_receives_every_lesson_and_account_lessons_count_as_exposure(db, monkeypatch):
    pub = await _lesson("agr_seed0000pub1", "pipeline-audit", "public", LESSON)
    sent: list = []
    monkeypatch.setattr(service.agent_harness, "run_skill", _capturing_run_skill(sent))
    monkeypatch.setattr(service.agent_harness, "get_run_status", _gw_completed)

    # only a public lesson: a public-scope run receives it and stays public
    run_1 = await service.start_run("pipeline-audit", {}, trigger="on_demand", requested_by="op")
    row_1 = await _wait_finished(run_1)
    assert LESSON in sent[0]["lessons_text"] and sent[0]["exposed"] is False
    assert row_1["runtime"]["lessons"] == [pub] and len(row_1["runtime"]["lessons_sha256"]) == 64

    acct = await _lesson(
        "agr_seed0000acc1", "session-debrief", "account",
        "Read the trade outcome snapshot before explaining a trade; the summary omits closed trades.",
        tool="get_snapshot",
    )
    # an account lesson reaches public-scope runs too — and makes them count as non-public
    run_2 = await service.start_run("pipeline-audit", {}, trigger="on_demand", requested_by="op")
    row_2 = await _wait_finished(run_2)
    assert "trade outcome snapshot" in sent[1]["lessons_text"] and sent[1]["exposed"] is True
    assert row_2["runtime"]["lessons"] == [pub, acct]
    from alt_agi.agent_tier.evidence import run_exposure

    assert (await run_exposure(run_1)).read_non_public is False
    assert (await run_exposure(run_2)).read_non_public is True
    repo = AgentLearningRepo(get_duck())
    assert (await repo.get_lesson(pub))["deliveries"] == 2 and (await repo.get_lesson(acct))["deliveries"] == 1


async def test_a_run_that_never_reaches_the_gateway_received_nothing(db, monkeypatch):
    from alt_agi.adapters.agent_harness import RunResult

    pub = await _lesson("agr_seed0000pub1", "pipeline-audit", "public", LESSON)

    async def _unsent(*a, **k):
        return RunResult(run_id=None, status="error", error="gateway refused")

    monkeypatch.setattr(service.agent_harness, "run_skill", _unsent)
    run_id = await service.start_run("pipeline-audit", {}, trigger="on_demand", requested_by="op")
    row = await _wait_finished(run_id)
    assert "lessons" not in (row["runtime"] or {})
    assert (await AgentLearningRepo(get_duck()).get_lesson(pub))["deliveries"] == 0
    from alt_agi.agent_tier.evidence import run_exposure

    assert (await run_exposure(run_id)).read_non_public is False


async def test_lessons_are_delimited_after_the_reviewed_skill():
    from alt_agi.adapters.agent_harness import build_run_instructions

    out = build_run_instructions("pipeline-audit", "SKILL TEXT", lessons_text="LESSONS")
    assert out.index("</alt_agi_skill>") < out.index("<alt_agi_lessons>\nLESSONS\n</alt_agi_lessons>")
    assert "<alt_agi_lessons>" not in build_run_instructions("pipeline-audit", "SKILL TEXT")


async def test_budget_and_disable_limit_delivery(db, monkeypatch):
    await _lesson("agr_seed0000pub1", "pipeline-audit", "public", LESSON)
    monkeypatch.setattr(settings, "AGENT_LESSONS_MAX_CHARS", 200)
    long_text = "Call the tool with the documented argument shape only; " * 4
    await _lesson("agr_seed0000pub2", "pipeline-audit", "public", long_text.strip()[:270], tool="calc")
    got = await learning.lessons_for_run()
    assert [x["text"] for x in got] == [LESSON]  # the second does not fit
    monkeypatch.setattr(settings, "AGENT_LESSONS_ENABLED", False)
    assert await learning.lessons_for_run() == []


# ── evaluation ───────────────────────────────────────────────────────────────


async def _received(lesson_id: str, run: str, *, failed: bool, cls: str) -> None:
    repo = AgentLearningRepo(get_duck())
    await AgentRunRepo(get_duck()).create(
        run_id=run, skill="pipeline-audit", trigger="test", args={}, session_date="2026-12-16", requested_by="t"
    )
    await AgentRunRepo(get_duck()).update(run, status="completed", harness_run_id=f"run_{run[-6:]}")
    await repo.record_deliveries([lesson_id], run, "pipeline-audit")
    if failed:
        await repo.record_failure(
            NewFailure(
                run_id=run,
                skill="pipeline-audit",
                environment="paper",
                tool="get_intelligence",
                error_class=cls,
                message="m",
                args_sha256=None,
            )
        )


async def test_lesson_without_improvement_is_retired(db, monkeypatch):
    monkeypatch.setattr(settings, "AGENT_LESSONS_EVAL_DELIVERIES", 2)
    lid = await _lesson("agr_seed0000pub1", "pipeline-audit", "public", LESSON)
    cls = f"cls {LESSON[:12]}"
    await _received(lid, "agr_after0000001", failed=True, cls=cls)
    await learning.evaluate_lessons([lid])
    assert (await AgentLearningRepo(get_duck()).get_lesson(lid))["evaluation"]["verdict"] == "collecting"
    await _received(lid, "agr_after0000002", failed=True, cls=cls)
    await learning.evaluate_lessons([lid])
    lesson = await AgentLearningRepo(get_duck()).get_lesson(lid)
    assert lesson["status"] == "retired" and lesson["retired_by"] == "alt-agi"
    assert lesson["retire_reason"].startswith("no_improvement")
    assert await learning.lessons_for_run() == []


async def test_effective_lesson_stays_active(db, monkeypatch):
    monkeypatch.setattr(settings, "AGENT_LESSONS_EVAL_DELIVERIES", 2)
    lid = await _lesson("agr_seed0000pub1", "pipeline-audit", "public", LESSON)
    cls = f"cls {LESSON[:12]}"
    await _received(lid, "agr_after0000001", failed=False, cls=cls)
    await _received(lid, "agr_after0000002", failed=False, cls=cls)
    await learning.evaluate_lessons([lid])
    lesson = await AgentLearningRepo(get_duck()).get_lesson(lid)
    assert lesson["status"] == "active" and lesson["evaluation"]["verdict"] == "effective"


# ── API ──────────────────────────────────────────────────────────────────────


async def test_lessons_api_visibility_and_admin_retire(db, client, monkeypatch):
    pub = await _lesson("agr_seed0000pub1", "pipeline-audit", "public", LESSON)
    acct = await _lesson(
        "agr_seed0000acc1",
        "session-debrief",
        "account",
        "Read the trade outcome snapshot before explaining a trade; the summary omits closed trades.",
        tool="get_snapshot",
    )
    r = await client.get("/v1/agent/lessons", headers=H(READ_TOK))
    assert r.status_code == 200 and {x["lesson_id"] for x in r.json()["items"]} == {pub, acct}
    assert r.json()["max_active"] == settings.AGENT_LESSONS_MAX_ACTIVE

    live_only = "live-reader-token-0123456789abcdef"
    tokens = json.loads(settings.API_TOKENS.get_secret_value()) + [
        {"name": "live-reader", "token": live_only, "scopes": ["read"], "environments": ["live"]}
    ]
    monkeypatch.setattr(settings, "API_TOKENS", json.dumps(tokens))
    r = await client.get("/v1/agent/lessons", headers=H(live_only))
    assert {x["lesson_id"] for x in r.json()["items"]} == {pub}  # paper account lesson hidden
    assert (await client.get(f"/v1/agent/lessons/{acct}", headers=H(live_only))).status_code == 403
    assert (await client.get(f"/v1/agent/lessons/{pub}", headers=H(live_only))).status_code == 200

    body = {"reason": "folded into the pipeline-audit skill"}
    assert (await client.post(f"/v1/agent/lessons/{pub}/retire", json=body, headers=H(HERMES_TOK))).status_code == 403
    r = await client.post(f"/v1/agent/lessons/{pub}/retire", json=body, headers=H(ADMIN_TOK))
    assert r.status_code == 200 and r.json()["status"] == "retired" and r.json()["retired_by"] == "operator"
    assert (await client.get("/v1/agent/lessons?status=bogus", headers=H(READ_TOK))).status_code == 422
    assert (await client.get("/v1/agent/lessons/les_nope", headers=H(READ_TOK))).status_code == 404


async def test_value_report_learning_block_is_informational(db, client):
    run_id = await _activate(skill="pipeline-audit")
    async with mcp_session(HERMES_TOK) as sess:
        await _fail_once(sess)
    r = await client.get("/v1/agent/value", headers=H(READ_TOK))
    block = r.json()["learning"]
    assert block["failures"] >= 1 and block["runs_with_failures"] >= 1
    assert block["counted_in_verdict"] is False
    assert run_id


# ── storage ──────────────────────────────────────────────────────────────────


async def test_migration_19_upgrades_from_18(tmp_path):
    from alt_agi.storage.duckdb_database import LATEST_SCHEMA_VERSION, DuckDatabase

    path = str(tmp_path / "v18.duckdb")
    first = DuckDatabase(path)
    first.connect()
    for t in ("agent_tool_failures", "agent_lessons", "agent_lesson_deliveries"):
        first._db.execute(f"DROP TABLE {t}")
    first._db.execute("UPDATE metadata SET value='18' WHERE key='schema_version'")
    first.close()
    again = DuckDatabase(path)
    again.connect()
    try:
        assert again.schema_version == LATEST_SCHEMA_VERSION >= 19
        tables = {r[0] for r in again._db.execute("SELECT table_name FROM information_schema.tables").fetchall()}
        assert {"agent_tool_failures", "agent_lessons", "agent_lesson_deliveries"} <= tables
    finally:
        again.close()


async def test_purge_drops_old_failures_but_keeps_lessons(db):
    lid = await _lesson("agr_seed0000pub1", "pipeline-audit", "public", LESSON)
    old = datetime.now(UTC) - timedelta(days=200)
    await db.run_async(lambda: db._db.execute("UPDATE agent_tool_failures SET recorded_at = ?", [old]))
    from alt_agi.storage.repos.purge import PurgeRepo

    dry = await PurgeRepo(db).purge_agent_learning(retention_days=90, dry_run=True)
    assert dry["agent_tool_failures_eligible"] == 1 and dry["total_eligible"] == 1
    out = await PurgeRepo(db).purge_agent_learning(retention_days=90, dry_run=False)
    assert out["agent_tool_failures_deleted"] == 1
    assert (await PurgeRepo(db).purge_agent_learning(retention_days=None, dry_run=True))["disabled"] is True
    lesson = await AgentLearningRepo(get_duck()).get_lesson(lid)
    assert lesson is not None and lesson["cited_failures"]  # the lesson keeps its copy
