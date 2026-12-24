"""Discovery signals (spec 0005): capability gaps reported by agent runs, GET /v1/product/signals,
the product proposals ledger (grounding, deduplication, the owner's decision, remembered
rejections) and outcome verdicts after release."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from alt_agi.config import settings
from alt_agi.storage.agent_findings import AgentFindingsRepo
from alt_agi.storage.agent_runs import AgentRunRepo
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.repos import common
from tests.integration.test_agent_tier import (  # noqa: F401 — fixtures
    ADMIN_TOK,
    HERMES_TOK,
    PIPE_TOK,
    READ_TOK,
    RESEARCH_TOK,
    TOKENS,
    H,
    _activate,
    _gateway_up,
    auth_on,
    client,
    db,
    mcp_session,
)
from tests.integration.test_data_integrity import _intel

UI_TOK = "alt-ui-token-0123456789abcdef"
PUBLIC_TOK = "public-only-token-0123456789abcdef"
HERMES_PUBLIC_TOK = "hermes-public-token-0123456789abcdef"
RUN = "agr_discovery0001"
WHAT = "Read the Level 2 order book for a symbol"


@pytest.fixture(autouse=True)
def product_principals(monkeypatch, auth_on):  # noqa: F811
    tokens = [
        *json.loads(TOKENS),
        {"name": "alt-ui", "token": UI_TOK, "scopes": ["write"], "environments": ["paper"]},
        {"name": "public-reader", "token": PUBLIC_TOK, "scopes": ["read"], "environments": ["public"]},
        {"name": "hermes-public", "token": HERMES_PUBLIC_TOK, "scopes": ["write"], "environments": ["public"]},
    ]
    monkeypatch.setattr(settings, "API_TOKENS", json.dumps(tokens))
    monkeypatch.setattr(settings, "AGENT_PRINCIPALS", "hermes,hermes-public")
    monkeypatch.setattr(settings, "COPILOT_PRINCIPALS", "alt-ui")


@pytest.fixture(autouse=True)
def _measures_unrestricted(monkeypatch):
    """These tests cover grounding, dedupe, environments and outcome mechanics, which are the same for every
    signal; they keep capability gaps as a convenient measure. Spec 0021's rule (agents' own signals can't be
    a success measure) is tested in tests/integration/test_value_evidence.py."""
    from alt_agi.services import proposals

    monkeypatch.setattr(proposals, "AGENT_WRITTEN_SIGNALS", frozenset())


async def _evidence(sess) -> str:
    read = await sess.call_tool("list_snapshots", {"snapshot_type": "CANDIDATES"})
    assert not read.is_error, read.content
    return read.structured_content["evidence_id"]


async def _gap(sess, what: str = WHAT) -> dict:
    ev = await _evidence(sess)
    res = await sess.call_tool(
        "report_capability_gap",
        {"what": what, "why": "The person asked for bid/ask depth; no tool returns it.", "evidence_ids": [ev]},
    )
    assert not res.is_error, res.content
    return res.structured_content


async def _signals(client, tok: str = READ_TOK, days: int = 30) -> dict:  # noqa: F811
    r = await client.get("/v1/product/signals", params={"window_days": days}, headers=H(tok))
    assert r.status_code == 200, r.text
    return r.json()["signals"]


def _bare_gap(evidence_id: str) -> dict:
    return {"what": WHAT, "why": "w", "evidence_ids": [evidence_id]}


def _by_key(group: dict) -> dict[str, dict]:
    return {g["key"]: g for g in group["groups"]}


async def test_an_agent_reports_a_capability_gap_in_its_run(client, db):  # noqa: F811
    async with mcp_session(HERMES_TOK) as sess:
        outside = await sess.call_tool("report_capability_gap", _bare_gap("ev_x"))
        assert outside.is_error and "No active alt-agi agent run" in outside.content[0].text
        await _activate(RUN)
        forged = await sess.call_tool("report_capability_gap", _bare_gap("ev_forged"))
        assert forged.is_error and "not in this run's ledger" in forged.content[0].text
        first = await _gap(sess)
        assert first["producer_run_id"] == RUN and first["gap_id"].startswith("gap_") and first["occurrences"] == 1
        again = await _gap(sess, "read the level-2 ORDER BOOK for a symbol.")  # same gap, other words' case
        assert again["key"] == first["key"] and again["occurrences"] == 2
    async with mcp_session(READ_TOK) as other:  # not the run's agent principal
        assert (await other.call_tool("report_capability_gap", _bare_gap("ev_x"))).is_error
    gaps = _by_key((await _signals(client))["capability_gaps"])
    group = gaps[first["key"]]
    assert group["count"] == 2 and set(group["record_ids"]) == {first["gap_id"], again["gap_id"]}
    assert group["label"].lower().startswith("read the level")
    # the run is paper: a public-only token does not see the account run's gap text
    assert (await _signals(client, PUBLIC_TOK))["capability_gaps"]["count"] == 0


async def test_signals_group_gaps_failures_friction_and_unmeasured(client, db):  # noqa: F811
    await _activate(RUN)
    async with mcp_session(HERMES_TOK) as sess:
        gap = await _gap(sess)
        assert (await sess.call_tool("calc", {"expression": "import os"})).is_error  # a tool failure
        assert (await sess.call_tool("get_snapshot", {"snapshot_id": "nope-1"})).is_error  # a REST refusal (404)
    runs = AgentRunRepo(get_duck())
    for run_id, skill, trigger, status, verified in (
        ("agr_failed0001", "regime-review", "schedule", "failed", False),
        ("agr_fine000001", "regime-review", "schedule", "completed", True),
        ("agr_chatno0001", "chat-action", "chat", "completed", False),
        ("agr_chatok0001", "chat-action", "chat", "completed", True),
    ):
        await runs.create(run_id=run_id, skill=skill, trigger=trigger, args={}, session_date="2026-12-15",
                          requested_by="hermes-chat")  # fmt: skip
        await runs.update(run_id, status=status, verified=verified)
    limited = _intel("regime-limited-1", limitations=["REGIME_UNAVAILABLE: VIX feed down"])
    r = await client.post("/v1/intelligence", json=limited, headers=H(PIPE_TOK))
    assert r.status_code in (200, 201), r.text
    await AgentFindingsRepo(get_duck()).record_from_advisory(
        intelligence_id="adv-1", run_id=RUN, skill="session-debrief", session_date="2026-12-15",
        strategy_id="ALT-ORB-01", environment="paper",
        typed_output={"analysis_kind": "SESSION_DEBRIEF",
                      "disagreements": [{"statement": "The regime looks wrong", "grounded_in": ["ev_1"]}]},
    )  # fmt: skip

    s = await _signals(client)
    assert s["capability_gaps"]["groups"][0]["record_ids"] == [gap["gap_id"]]
    failures = s["tool_failures"]["groups"]
    assert len(failures) == 1 and failures[0]["key"].startswith("calc: ")
    assert failures[0]["record_ids"][0].startswith("tf_")
    refusals = s["refusals"]["groups"]
    assert len(refusals) == 1 and refusals[0]["key"].startswith("http404 GET /v1/snapshots/{id}")
    unverified = _by_key(s["unverified_runs"])
    assert list(unverified) == ["regime-review:failed"]  # the verified run is not a signal
    assert unverified["regime-review:failed"]["record_ids"] == ["agr_failed0001"]
    approvals = s["approval_health"]
    assert approvals["chat_actions"] == 2 and approvals["verified"] == 1 and approvals["approve_rate"] == "0.50"
    assert approvals["groups"][0]["record_ids"] == ["agr_chatno0001"]
    data = {g["label"]: g for g in s["data_gaps"]["groups"]}
    assert data["REGIME_UNAVAILABLE: VIX feed down"]["record_ids"] == ["regime-limited-1"]
    assert _by_key(s["findings"])["disagreement"]["count"] == 1
    assert s["not_measured"]["count"] >= 1 and all(g["record_ids"] == [] for g in s["not_measured"]["groups"])
    # restricted to public: the paper rows are hidden
    public = await _signals(client, PUBLIC_TOK)
    assert public["capability_gaps"]["count"] == 0 and public["data_gaps"]["count"] == 0
    assert public["unverified_runs"]["count"] == 0 and public["findings"]["count"] == 0
    bad = await client.get("/v1/product/signals", params={"window_days": 0}, headers=H(READ_TOK))
    assert bad.status_code == 422


def _proposal(
    pid: str, title: str, ids: list[str], *, signal: str = "capability_gaps", key: str | None = None, **opts
) -> dict:
    measure = {"signal": signal, "window_days": opts.get("window", 7), **({"key": key} if key else {})}
    where = ("PUBLIC_OBSERVATION", "public") if opts.get("public") else ("PAPER_ACTUAL", "paper")
    return _intel(
        pid,
        *where,
        model_id="agent:product-discovery",
        skill_name="product-discovery",
        producer_run_id="discovery-manual-1",
        typed_output_type="AdvisoryAnalysis",
        findings=[],
        metrics={},
        typed_output={
            "advisory_only": True,
            "analysis_kind": "PRODUCT_PROPOSAL",
            "product_proposal": {
                "title": title,
                "problem": "Agents are asked for order-book depth and cannot answer.",
                "proposed_change": "A read tool for Level 2 depth from a public provider.",
                "success_measure": measure,
                "signal_record_ids": ids,
            },
        },
    )


async def _publish(client, body: dict) -> None:  # noqa: F811
    r = await client.post("/v1/intelligence", json=body, headers=H(RESEARCH_TOK))
    assert r.status_code in (200, 201), r.text


async def _get(client, pid: str, tok: str = READ_TOK) -> dict:  # noqa: F811
    r = await client.get(f"/v1/product/proposals/{pid}", headers=H(tok))
    assert r.status_code == 200, r.text
    return r.json()


async def _decide(client, pid: str, decision: str, tok: str = UI_TOK, reason: str = "not now"):  # noqa: F811
    return await client.post(f"/v1/product/proposals/{pid}/decision", json={"decision": decision, "reason": reason},
                             headers=H(tok))  # fmt: skip


async def test_a_proposal_is_grounded_deduplicated_and_remembers_rejections(client, db):  # noqa: F811
    await _activate(RUN)
    async with mcp_session(HERMES_TOK) as sess:
        g1 = await _gap(sess)
    title = "Let agents read the Level 2 order book"
    await _publish(client, _proposal("prop-1", title, [g1["gap_id"]], key=g1["key"]))
    await _publish(client, _proposal("prop-ghost", "Something else", ["gap_doesnotexist"]))
    await _publish(client, _proposal("prop-quiet", "Fewer refusals", [g1["gap_id"]], signal="refusals"))
    bad = _proposal("prop-nomeasure", title, [g1["gap_id"]])
    del bad["typed_output"]["product_proposal"]["success_measure"]
    assert (await client.post("/v1/intelligence", json=bad, headers=H(RESEARCH_TOK))).status_code == 422

    listed = (await client.get("/v1/product/proposals", headers=H(READ_TOK))).json()
    by_id = {p["proposal_id"]: p for p in listed["proposals"]}
    assert by_id["prop-1"]["status"] == "OPEN" and by_id["prop-1"]["baseline"] == 1
    assert by_id["prop-1"]["success_measure"] == {"signal": "capability_gaps", "key": g1["key"], "window_days": 7}
    assert by_id["prop-ghost"]["status"] == "UNGROUNDED" and "gap_doesnotexist" in by_id["prop-ghost"]["problems"][0]
    assert by_id["prop-quiet"]["status"] == "UNGROUNDED" and "no occurrences" in by_id["prop-quiet"]["problems"][0]
    assert (await _decide(client, "prop-ghost", "approve")).status_code == 409  # ungrounded: nothing to decide

    # agents never decide; neither does a write principal that is not the owner's UI / an admin
    agent = await _decide(client, "prop-1", "approve", HERMES_TOK)
    assert agent.status_code == 403 and agent.json()["detail"]["error"] == "PROPOSAL_DECISION_FORBIDDEN"
    assert (await _decide(client, "prop-1", "approve", RESEARCH_TOK)).status_code == 403  # its own publisher
    r = await _decide(client, "prop-1", "reject", reason="Level 2 data costs money; not before live trading")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "REJECTED" and r.json()["decided_by"] == "alt-ui"
    assert (await _decide(client, "prop-1", "approve")).status_code == 409  # decided once

    # the same idea again, same evidence: a duplicate that remembers the rejection
    same_idea = "let agents read the level-2 order book!"
    await _publish(client, _proposal("prop-2", same_idea, [g1["gap_id"]], key=g1["key"]))
    dup = await _get(client, "prop-2")
    assert dup["status"] == "DUPLICATE" and dup["duplicate_of"] == "prop-1"
    assert dup["previously_rejected"]["reason"].startswith("Level 2 data costs money")
    assert (await _decide(client, "prop-2", "approve")).status_code == 409

    # new evidence since the rejection: open again, with the rejection attached
    async with mcp_session(HERMES_TOK) as sess:
        g2 = await _gap(sess)
    await _publish(client, _proposal("prop-3", title, [g1["gap_id"], g2["gap_id"]], key=g1["key"]))
    reopened = await _get(client, "prop-3")
    assert reopened["status"] == "OPEN" and reopened["previously_rejected"]["proposal_id"] == "prop-1"
    await _publish(client, _proposal("prop-4", title, [g2["gap_id"]], key=g1["key"]))
    assert (await _get(client, "prop-4"))["duplicate_of"] == "prop-3"
    assert (await _get(client, "prop-3"))["occurrences"] == 2
    parked = await _decide(client, "prop-3", "park", ADMIN_TOK, reason="after the live decision")
    assert parked.status_code == 200 and parked.json()["status"] == "PARKED"

    # environments: the proposals are paper records
    hidden = (await client.get("/v1/product/proposals", headers=H(PUBLIC_TOK))).json()
    assert hidden["count"] == 0
    assert (await client.get("/v1/product/proposals/prop-3", headers=H(PUBLIC_TOK))).status_code == 403
    assert (await client.get("/v1/product/proposals/nope", headers=H(READ_TOK))).status_code == 404
    assert (await client.get("/v1/product/proposals", params={"status": "x"}, headers=H(READ_TOK))).status_code == 422


async def test_a_shipped_proposal_gets_an_outcome_verdict(client, db, monkeypatch):  # noqa: F811
    t0 = datetime.now(UTC)
    clock = {"now": t0}
    monkeypatch.setattr(common, "now_utc", lambda: clock["now"])
    await _activate(RUN)
    async with mcp_session(HERMES_TOK) as sess:
        a1, _ = await _gap(sess), await _gap(sess)  # 2 before the release
        b1 = await _gap(sess, "Backtest a covered-call overlay")  # 1 before the release
    clock["now"] = t0 + timedelta(hours=1)
    await _publish(client, _proposal("prop-depth", "Level 2 depth tool", [a1["gap_id"]], key=a1["key"]))
    await _publish(client, _proposal("prop-calls", "Covered-call backtests", [b1["gap_id"]], key=b1["key"]))
    for pid in ("prop-depth", "prop-calls"):
        assert (await _decide(client, pid, "approve", reason="worth it")).status_code == 200
    early = await client.post("/v1/product/proposals/prop-ghost/release", json={"reference": "x"}, headers=H(UI_TOK))
    assert early.status_code == 404

    clock["now"] = t0 + timedelta(days=1)
    for pid in ("prop-depth", "prop-calls"):
        r = await client.post(f"/v1/product/proposals/{pid}/release", json={"reference": "rrbanda/alt-agi#200"},
                              headers=H(UI_TOK))  # fmt: skip
        assert r.status_code == 200 and r.json()["status"] == "RELEASED", r.text
        again = await client.post(f"/v1/product/proposals/{pid}/release", json={"reference": "x"}, headers=H(UI_TOK))
        assert again.status_code == 409  # released once
    clock["now"] = t0 + timedelta(days=2)
    pending = await _get(client, "prop-depth")
    assert pending["outcome"]["verdict"] == "PENDING"

    clock["now"] = t0 + timedelta(days=3)
    async with mcp_session(HERMES_TOK) as sess:
        await _gap(sess)  # the depth gap once after the release (2 → 1)
        await _gap(sess, "Backtest a covered-call overlay")
        await _gap(sess, "backtest a covered call overlay")  # the covered-call gap twice (1 → 2)

    clock["now"] = t0 + timedelta(days=9)
    depth = await _get(client, "prop-depth")
    assert (depth["outcome"]["verdict"], depth["outcome"]["before"], depth["outcome"]["after"]) == ("IMPROVED", 2, 1)
    calls = await _get(client, "prop-calls")
    assert (calls["outcome"]["verdict"], calls["outcome"]["before"], calls["outcome"]["after"]) == ("NO_EFFECT", 1, 2)
    # stored once: an occurrence recorded later inside the window does not change the verdict
    clock["now"] = t0 + timedelta(days=5)
    async with mcp_session(HERMES_TOK) as sess:
        await _gap(sess)
    clock["now"] = t0 + timedelta(days=10)
    assert (await _get(client, "prop-depth"))["outcome"] == depth["outcome"]


async def test_signals_and_proposals_are_mcp_read_tools(client, db):  # noqa: F811
    from alt_agi.agent_tier.evidence import ledger

    await _activate(RUN)
    async with mcp_session(HERMES_TOK) as sess:
        gap = await _gap(sess)
        await _publish(client, _proposal("prop-mcp", "Level 2 depth tool", [gap["gap_id"]], key=gap["key"]))
        assert (await _decide(client, "prop-mcp", "reject", reason="costs money")).status_code == 200
        read = await sess.call_tool("get_product_signals", {"window_days": 7})
        assert not read.is_error, read.content
        signals = read.structured_content
        assert signals["evidence_id"].startswith("ev_")
        group = signals["signals"]["capability_gaps"]["groups"][0]
        assert group["key"] == gap["key"] and group["record_ids"] == [gap["gap_id"]]
        assert signals["signals"]["capability_gaps"]["groups_total"] == 1  # compact by default
        props = (await sess.call_tool("list_product_proposals", {"status": "REJECTED"})).structured_content
        assert [p["proposal_id"] for p in props["proposals"]] == ["prop-mcp"]
        assert props["proposals"][0]["decision_reason"] == "costs money" and props["evidence_id"].startswith("ev_")
        full = (await sess.call_tool("get_product_signals", {"include_full": True})).structured_content
        assert "groups_total" not in full["signals"]["capability_gaps"]
    entries = await ledger().list_for_run(RUN)
    tools = [e["tool"] for e in entries]
    assert "get_product_signals" in tools and "list_product_proposals" in tools
    cited = {e["evidence_id"] for e in entries}
    assert signals["evidence_id"] in cited and props["evidence_id"] in cited

    # a public-only agent principal: the paper gap and the paper proposal are not shown to it
    await _activate("agr_discovery0002", skill="regime-review")
    async with mcp_session(HERMES_PUBLIC_TOK) as pub:
        public = (await pub.call_tool("get_product_signals", {})).structured_content
        assert public["signals"]["capability_gaps"]["count"] == 0
        none = (await pub.call_tool("list_product_proposals", {})).structured_content
        assert none["count"] == 0 and none["evidence_id"].startswith("ev_")
    assert {e["tool"] for e in await ledger().list_for_run("agr_discovery0002")} == {
        "get_product_signals",
        "list_product_proposals",
    }


# ── review fixes: frozen before count, environments, eval replays, concurrent syncs ──


async def _activate_in(run_id: str, environment: str, trigger: str = "test") -> None:
    from alt_agi.agent_tier import service

    repo = AgentRunRepo(get_duck())
    await repo.create(run_id=run_id, skill="regime-review", trigger=trigger, args={"environment": environment},
                      session_date="2026-12-15", requested_by="test")  # fmt: skip
    await repo.update(run_id, status="running")
    service.state().active = service.ActiveRun(
        run_id, "regime-review", "agent:hermes-agent", "2026-12-15", environment=environment
    )


async def _release(client, pid: str):  # noqa: F811
    return await client.post(f"/v1/product/proposals/{pid}/release", json={"reference": "v2"}, headers=H(UI_TOK))


async def test_the_before_count_is_frozen_at_release_and_late_reads_are_inconclusive(client, db, monkeypatch):  # noqa: F811
    t0 = datetime.now(UTC)
    clock = {"now": t0}
    monkeypatch.setattr(common, "now_utc", lambda: clock["now"])
    too_long = _proposal("p-long", "x", ["g"], window=60)  # windows are <= 45 days
    assert (await client.post("/v1/intelligence", json=too_long, headers=H(RESEARCH_TOK))).status_code == 422
    await _activate(RUN)
    async with mcp_session(HERMES_TOK) as sess:
        gap = await _gap(sess)
    runs = AgentRunRepo(get_duck())
    await runs.create(run_id="agr_failed0009", skill="regime-review", trigger="schedule", args={},
                      session_date="2026-12-15", requested_by="test")  # fmt: skip
    await runs.update("agr_failed0009", status="failed")
    clock["now"] = t0 + timedelta(hours=1)
    await _publish(client, _proposal("p-gap", "Depth tool", [gap["gap_id"]], key=gap["key"]))
    await _publish(client, _proposal("p-runs", "Fewer failed reviews", ["agr_failed0009"], signal="unverified_runs"))
    for pid in ("p-gap", "p-runs"):
        assert (await _decide(client, pid, "approve", reason="ok")).status_code == 200
    clock["now"] = t0 + timedelta(days=1)
    for pid in ("p-gap", "p-runs"):
        released = (await _release(client, pid)).json()
        assert released["outcome"]["verdict"] == "PENDING" and released["outcome"]["before"] == 1
    # the before window's rows disappear (a purge): the frozen count still holds
    await db.run_async(lambda: db._db.execute("DELETE FROM agent_capability_gaps WHERE gap_id = ?", [gap["gap_id"]]))
    clock["now"] = t0 + timedelta(days=9)
    depth = await _get(client, "p-gap")
    assert (depth["outcome"]["verdict"], depth["outcome"]["before"], depth["outcome"]["after"]) == ("IMPROVED", 1, 0)
    # read later than the signal's retention after the release: INCONCLUSIVE, not an undercount
    monkeypatch.setattr(settings, "AGENT_AUDIT_RETENTION_DAYS", 10)
    clock["now"] = t0 + timedelta(days=12)
    late = (await _get(client, "p-runs"))["outcome"]
    assert late["verdict"] == "INCONCLUSIVE" and late["after"] is None and "retention" in late["reason"]


async def test_dedupe_and_counts_stay_in_the_proposal_environment(client, db):  # noqa: F811
    await _activate(RUN)
    async with mcp_session(HERMES_TOK) as sess:
        paper_gap = await _gap(sess)
    title = "Let agents read the Level 2 order book"
    await _publish(client, _proposal("p-paper", title, [paper_gap["gap_id"]], key=paper_gap["key"]))
    assert (await _decide(client, "p-paper", "reject", reason="paper-only reason")).status_code == 200
    # a public proposal measured on a key that only paper rows carry: no public occurrence → ungrounded
    await _publish(client, _proposal("p-pub-0", title, [paper_gap["gap_id"]], key=paper_gap["key"], public=True))
    assert (await _get(client, "p-pub-0", PUBLIC_TOK))["status"] == "UNGROUNDED"
    # a public gap; the same idea in public is its own card: no link to the paper card or its reason
    await _activate_in("agr_public00001", "public")
    async with mcp_session(HERMES_PUBLIC_TOK) as pub:
        public_gap = await _gap(pub)
    assert public_gap["key"] == paper_gap["key"]
    await _publish(client, _proposal("p-pub", title, [public_gap["gap_id"]], key=public_gap["key"], public=True))
    seen = await _get(client, "p-pub", PUBLIC_TOK)
    assert seen["status"] == "OPEN" and seen["duplicate_of"] is None and seen["previously_rejected"] is None
    assert seen["baseline"] == 1  # the public gap only, not the paper one
    assert (await _get(client, "p-paper"))["occurrences"] == 1
    # a public proposal whose measure has public occurrences but which cites a paper record id
    other = "Read order-book depth"
    await _publish(client, _proposal("p-pub-cites-paper", other, [paper_gap["gap_id"]], key=public_gap["key"],
                                     public=True))  # fmt: skip
    cites_paper = await _get(client, "p-pub-cites-paper", PUBLIC_TOK)
    assert cites_paper["status"] == "UNGROUNDED" and cites_paper["baseline"] == 1
    assert cites_paper["problems"] == [
        f"signal_record_ids {[paper_gap['gap_id']]} name no stored signal record in 'public' or public"
    ]


async def test_eval_replays_are_not_signals(client, db):  # noqa: F811
    await _activate_in("agr_evalrun0001", "paper", trigger="eval")
    async with mcp_session(HERMES_TOK) as sess:
        ev = await _evidence(sess)
        refused = await sess.call_tool("report_capability_gap", {"what": WHAT, "why": "w", "evidence_ids": [ev]})
        assert refused.is_error and "eval runs don't report capability gaps" in refused.content[0].text
        assert (await sess.call_tool("calc", {"expression": "import os"})).is_error
        assert (await sess.call_tool("get_snapshot", {"snapshot_id": "nope-1"})).is_error
    s = await _signals(client)
    assert s["capability_gaps"]["count"] == 0 and s["tool_failures"]["count"] == 0 and s["refusals"]["count"] == 0
    # nothing was stored: no gap row can resurface once the eval run row itself is purged
    stored = await db.run_async(lambda: db._db.execute("SELECT COUNT(*) FROM agent_capability_gaps").fetchone()[0])
    assert stored == 0


async def test_concurrent_reads_record_and_count_a_duplicate_once(client, db):  # noqa: F811
    import asyncio

    await _activate(RUN)
    async with mcp_session(HERMES_TOK) as sess:
        gap = await _gap(sess)
    for pid in ("p-1", "p-2", "p-3"):
        await _publish(client, _proposal(pid, "Depth tool", [gap["gap_id"]], key=gap["key"]))
    pages = await asyncio.gather(*[client.get("/v1/product/proposals", headers=H(READ_TOK)) for _ in range(6)])
    assert all(p.status_code == 200 for p in pages)
    first = await _get(client, "p-1")
    assert first["status"] == "OPEN" and first["occurrences"] == 3  # itself + 2 duplicates, never more
    assert (await client.get("/v1/product/proposals", headers=H(READ_TOK))).json()["count"] == 3
    assert (await _get(client, "p-1"))["occurrences"] == 3
