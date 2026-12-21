"""Read-only chat for @chief and @product (spec 0011): each chats through its own chat reader
(ALT_AGI_CHAT_READER_PRINCIPALS: ``chief-chat``, ``product-chat``) — a read token that never holds or
resolves to a run. Its MCP reads return data and enter no evidence ledger (main, chat or office slot), its
failed calls write no tool-failure row, and every write is refused (``READ_ONLY_PRINCIPAL`` over REST).
With ``chief-chat`` in OWNER_PRINCIPALS @chief's chat reads the owner's pots, in its token's environment."""

from __future__ import annotations

import json

import httpx
import pytest

from alt_agi.agent_tier import service
from alt_agi.config import settings
from alt_agi.main import app
from alt_agi.services import profile_facts
from alt_agi.storage.agent_runs import AgentRunRepo
from alt_agi.storage.duckdb_database import get_duck
from tests.integration.test_agent_tier import (  # noqa: F401 — fixtures
    ADMIN_TOK,
    HERMES_TOK,
    READ_TOK,
    TOKENS,
    H,
    _advisory,
    _seed_exec_snapshot,
    auth_on,
    client,
    db,
    mcp_session,
)
from tests.integration.test_office_skills import _quiet_office
from tests.integration.test_pot_changes import _offline_providers

CHAT_TOK = "hermes-chat-token-0123456789abcdef"
CHIEF_TOK = "chief-token-0123456789abcdef"
CHIEF_CHAT_TOK = "chief-chat-token-0123456789abcdef"
PRODUCT_CHAT_TOK = "product-chat-token-0123456789abcdef"
DAY = "2026-12-15"  # a Tuesday, an NYSE session
POT, LIVE_POT = "OWNER-SWING", "OWNER-LIVE"
READERS = (("chief-chat", CHIEF_CHAT_TOK), ("product-chat", PRODUCT_CHAT_TOK))
MAX_WEIGHT = {"kind": "max_weight", "max_pct": "30"}
_TABLES = ("agent_evidence", "agent_tool_failures", "intelligence", "snapshots", "experiments", "person_changes")


@pytest.fixture(autouse=True)
def chat_readers_on(monkeypatch, auth_on):  # noqa: F811 — the shared fixture first
    tokens = [
        *json.loads(TOKENS),
        {"name": "hermes-chat", "token": CHAT_TOK, "scopes": ["write"], "environments": ["paper"]},
        {"name": "chief", "token": CHIEF_TOK, "scopes": ["read"], "environments": ["paper", "public"]},
        {"name": "chief-chat", "token": CHIEF_CHAT_TOK, "scopes": ["read"], "environments": ["paper", "public"]},
        {"name": "product-chat", "token": PRODUCT_CHAT_TOK, "scopes": ["read"], "environments": ["paper", "public"]},
    ]
    monkeypatch.setattr(settings, "API_TOKENS", json.dumps(tokens))
    monkeypatch.setattr(settings, "AGENT_PRINCIPALS", "hermes,hermes-chat")
    monkeypatch.setattr(settings, "AGENT_CHAT_PRINCIPALS", "hermes-chat")
    monkeypatch.setattr(settings, "CHIEF_PRINCIPALS", "chief")
    monkeypatch.setattr(settings, "CHAT_READER_PRINCIPALS", "chief-chat,product-chat")
    monkeypatch.setattr(settings, "AGENT_SCHEDULE_ENVIRONMENT", "paper")
    monkeypatch.setattr(profile_facts, "FactProviders", _offline_providers)
    _quiet_office(monkeypatch)  # the Tuesday session owes no deliverable: chief's brief is a justified no-op
    st = service.state()
    st.active = st.chat = st.office = None
    yield
    st.active = st.chat = st.office = None


def _text(res) -> str:
    return res.content[0].text


async def _counts(db) -> dict[str, int]:  # noqa: F811
    def count(table: str) -> int:
        return db._db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]  # noqa: S608 — fixed table names

    return {t: await db.run_async(lambda t=t: count(t)) for t in _TABLES}


async def _ledger_tools(run_id: str) -> list[str]:
    from alt_agi.agent_tier.evidence import ledger

    return [e["tool"] for e in await ledger().list_for_run(run_id)]


async def _call(sess, tool: str, **args) -> dict:
    res = await sess.call_tool(tool, args)
    assert not res.is_error, res.content
    return res.structured_content


async def _begin(sess, skill: str, subject: str | None = None):
    args = {"skill": skill, "session_date": DAY, "label": "chat-readers-test"}
    if subject is not None:
        args["subject"] = subject
    return await sess.call_tool("begin_run", args)


async def _three_runs(pm, chat, chief) -> dict[str, tuple[str, str]]:
    """A main-slot run (hermes), a chat-slot chat-action run (hermes-chat) and an office run (chief), each
    with one read in its own ledger: {slot: (run_id, evidence_id)}. The office run reads its briefing first,
    while the office is still quiet (an active chat action is a decision card)."""
    runs = {}
    for slot, sess, skill, subject in (("office", chief, "chief-brief", "brief"), ("main", pm, "session-debrief", None),
                                       ("chat", chat, "chat-action", None)):  # fmt: skip
        begun = await _begin(sess, skill, subject)
        assert not begun.is_error, (slot, begun.content)
        if slot == "office":
            ev = (await _call(chief, "get_briefing", session_date=DAY))["evidence_id"]
        else:
            ev = (await _call(sess, "get_snapshot", snapshot_id="snap-exec-1"))["evidence_id"]
        runs[slot] = (begun.structured_content["run_id"], ev)
    return runs


async def _finish_and_verify(pm, chat, chief, runs) -> None:
    debrief = {"summary": "No fills to review.", "evidence_ids": [runs["main"][1]]}
    assert not (res := await pm.call_tool("publish_session_debrief", debrief)).is_error, res.content
    note = {"analysis_kind": "CHAT_NOTE", "summary": "The owner asked to keep this fill on record.",
            "evidence_ids": [runs["chat"][1]]}  # fmt: skip
    assert not (res := await chat.call_tool("publish_advisory_analysis", note)).is_error, res.content
    noop = {"reason": "nothing to report", "evidence_ids": [runs["office"][1]]}
    assert not (res := await chief.call_tool("report_no_op", noop)).is_error, res.content
    for slot, sess in (("main", pm), ("chat", chat), ("office", chief)):
        end = await _call(sess, "end_run", note="approved")
        assert end["run_id"] == runs[slot][0] and end["verified"] is True, (slot, end)


async def _reads_return_data_and_record_nothing(name: str, sess, office_ev: str) -> None:
    for tool, args in (("get_snapshot", {"snapshot_id": "snap-exec-1"}), ("list_intelligence", {}),
                       ("get_session_summary", {"session_date": DAY}), ("get_ops_status", {}),
                       ("get_briefing", {"session_date": DAY})):  # fmt: skip
        data = await _call(sess, tool, **args)
        assert "evidence_id" not in data, (name, tool)  # data, never recorded
    failed = await sess.call_tool("get_snapshot", {"snapshot_id": "no-such-snapshot"})
    assert failed.is_error and "failure_id" not in _text(failed), name  # no tool-failure row
    # a calc ref to an office-run evidence id: no run, no ledger → refused
    ref = {"x": {"ref": office_ev, "path": "payload.deliverables_summary.on_time"}}
    calc = await sess.call_tool("calc", {"expression": "x + 1", "variables": ref})
    assert calc.is_error, (name, calc.content)


def _leaf(exc: BaseException) -> BaseException:
    while isinstance(exc, BaseExceptionGroup):
        exc = exc.exceptions[0]
    return exc


async def test_chat_reads_touch_no_run(db, client):  # noqa: F811
    try:
        await _chat_reads_touch_no_run(db, client)
    except BaseExceptionGroup as group:  # MCP sessions nest task groups: surface the real failure
        raise _leaf(group) from None


async def _chat_reads_touch_no_run(db, client):  # noqa: F811
    await _seed_exec_snapshot(client)
    async with (
        mcp_session(HERMES_TOK) as pm,
        mcp_session(CHAT_TOK) as chat,
        mcp_session(CHIEF_TOK) as chief,
        mcp_session(CHIEF_CHAT_TOK) as chief_chat,
        mcp_session(PRODUCT_CHAT_TOK) as product_chat,
    ):
        runs = await _three_runs(pm, chat, chief)
        ledgers = {slot: await _ledger_tools(run_id) for slot, (run_id, _) in runs.items()}
        before = await _counts(db)
        for name, sess in (("chief-chat", chief_chat), ("product-chat", product_chat)):
            await _reads_return_data_and_record_nothing(name, sess, runs["office"][1])
        assert await _counts(db) == before  # no evidence, tool-failure or record row
        assert {slot: await _ledger_tools(run_id) for slot, (run_id, _) in runs.items()} == ledgers
        st = service.state()
        slots = (st.active.run_id, st.chat.run_id, st.office.run_id)
        assert slots == tuple(runs[s][0] for s in ("main", "chat", "office"))
        await _finish_and_verify(pm, chat, chief, runs)  # all three still verify
    for run_id, _ in runs.values():
        assert (await AgentRunRepo(get_duck()).get(run_id))["verified"] is True


REFUSED_TOOLS = {
        "begin_run": {"skill": "session-debrief", "session_date": DAY},
        "end_run": {},
        "report_no_op": {"reason": "nothing", "evidence_ids": ["ev_x_1_abc"]},
        "publish_advisory_analysis": {"analysis_kind": "CHAT_NOTE", "summary": "x", "evidence_ids": ["ev_x_1_abc"]},
        "create_experiment": {"hypothesis": "h", "observed_problem": "p", "proposed_change": "c",
                              "evaluation_metrics": ["m"], "acceptance_criteria": ["a"],
                              "supporting_evidence": ["ev_x_1_abc"], "invalidation_conditions": ["i"],
                              "devils_advocate": "d", "challenge_evidence": ["ev_x_1_abc"], "pre_mortem": "m",
                              "prior_evidence": "e"},
        "report_capability_gap": {"what": "x", "why": "y", "evidence_ids": ["ev_x_1_abc"]},
        "record_note": {"note": {"strategy_id": POT, "text": "a note"}},
        "change_profile": {"change": {"strategy_id": POT, "label": {"old": "Swing", "new": "Mine"}}},
}  # fmt: skip
REFUSED_POSTS = (
    ("/v1/intelligence", _advisory("adv-chat-reader", None)),
    ("/v1/snapshots", {}),
    ("/v1/persons/me/changes/note", {"strategy_id": POT, "text": "x"}),
    ("/v1/analytics/levers/skip-replays", {}),
    ("/v1/ops/alerts/worker", {"text": "x"}),
    ("/v1/copilot/requests", {"text": "x"}),
)
READS = ("/v1/intelligence?environment=paper", "/v1/snapshots?environment=paper", "/v1/agent/runs", "/v1/briefing",
         "/v1/ops/freshness", "/v1/profiles")  # fmt: skip


async def _never_writes(client, name: str, tok: str, sess, office_run: bool) -> None:  # noqa: F811
    for tool, args in REFUSED_TOOLS.items():
        res = await sess.call_tool(tool, args)
        assert res.is_error, (name, tool, office_run, res.content)
    posts = list(REFUSED_POSTS)
    if office_run:  # chief's office write is chief's own: a chat reader never gets it
        posts.append(("/v1/intelligence", _advisory("adv-office", service.state().office.run_id)))
    for path, body in posts:
        r = await client.post(path, json=body, headers=H(tok))
        assert r.status_code == 403 and r.json()["detail"]["error"] == "READ_ONLY_PRINCIPAL", (name, path)
    for path in READS:
        assert (await client.get(path, headers=H(tok))).status_code == 200, (name, path)
    perf = await client.post("/v1/analytics/performance", json={"trades": []}, headers=H(tok))
    assert perf.status_code == 200, (name, perf.text)
    r = await client.get("/v1/intelligence", params={"environment": "live"}, headers=H(tok))
    assert r.status_code == 403 and r.json()["detail"]["error"] == "ENVIRONMENT_FORBIDDEN", name


async def test_chat_readers_never_write(db, client):  # noqa: F811
    try:
        await _chat_readers_never_write(db, client)
    except BaseExceptionGroup as group:
        raise _leaf(group) from None


async def _chat_readers_never_write(db, client):  # noqa: F811
    await _seed_exec_snapshot(client)
    before = await _counts(db)
    async with (
        mcp_session(CHIEF_TOK) as chief,
        mcp_session(CHIEF_CHAT_TOK) as chief_chat,
        mcp_session(PRODUCT_CHAT_TOK) as product_chat,
    ):
        for office_run in (False, True):
            if office_run:  # also while chief's office run is active
                assert not (begun := await _begin(chief, "chief-brief", "brief")).is_error, begun.content
            for (name, tok), sess in zip(READERS, (chief_chat, product_chat), strict=True):
                await _never_writes(client, name, tok, sess, office_run)
        office = service.state().office.run_id
        assert await _ledger_tools(office) == []  # no chat-reader read entered chief's office run
        await chief.call_tool("end_run", {})  # unverified (nothing published) — closes the slot
    assert service.state().office is None
    after = await _counts(db)
    assert {k: after[k] for k in _TABLES if k != "agent_evidence"} == {
        k: before[k] for k in _TABLES if k != "agent_evidence"
    }  # nothing stored by a chat reader
    assert service.state().active is None and service.state().chat is None


@pytest.fixture
def owner(monkeypatch):
    monkeypatch.setattr(settings, "OWNER_PERSON_ID", "owner")
    monkeypatch.setattr(settings, "OWNER_DISPLAY_NAME", "Owner")
    monkeypatch.setattr(settings, "OWNER_PRINCIPALS", "alt-ui,hermes-chat,chief-chat")
    monkeypatch.setattr(settings, "OWNER_STRATEGIES", "")


async def _owner_pots(client) -> None:  # noqa: F811
    from alt_agi.services.persons import ensure_owner

    assert await ensure_owner() == "created"
    for strategy_id, environment, label in ((POT, "paper", "Swing"), (LIVE_POT, "live", "Live account")):
        body = {"template": "swing_trader", "owner": "owner", "label": label, "rules": [MAX_WEIGHT],
                "environment": environment}  # fmt: skip
        r = await client.put(f"/v1/profiles/{strategy_id}", json=body, headers=H(ADMIN_TOK))
        assert r.status_code == 200, r.text


async def test_a_chat_reader_acting_for_the_owner_reads_their_pots_and_changes_nothing(db, client, owner):  # noqa: F811
    from alt_agi.main import _experiment_role_problems
    from alt_agi.services.persons import owner_config_problems
    from alt_agi.services.principals import configured_tokens

    assert owner_config_problems() == [] and _experiment_role_problems(configured_tokens()) == []
    await _owner_pots(client)
    await _seed_exec_snapshot(client)
    before = await _counts(db)
    async with mcp_session(CHIEF_CHAT_TOK) as sess, mcp_session(HERMES_TOK) as pm:
        mine = await _call(sess, "get_my_pots")
        assert mine["person"]["person_id"] == "owner" and POT in {p["strategy_id"] for p in mine["pots"]}
        overview = await _call(sess, "get_person_overview")
        assert POT in {p["strategy_id"] for p in overview["pots"]}
        assert LIVE_POT not in {p["strategy_id"] for p in overview["pots"]}  # another account environment
        reviews = await _call(sess, "get_pot_reviews", session_date=DAY)
        assert POT in {p["strategy_id"] for p in reviews["pots"]}
        assert LIVE_POT not in {p["strategy_id"] for p in reviews["pots"]}
        assert not (await sess.call_tool("get_profile", {"strategy_id": POT})).is_error
        for data in (mine, overview, reviews):
            assert "evidence_id" not in data  # nothing recorded in any ledger
        note = {"note": {"strategy_id": POT, "text": "remember this"}}
        holdings = {"change": {"strategy_id": POT, "cash": {"old": "0", "new": "100"}}}
        for main_run in (False, True):
            if main_run:  # with an active main-slot run the reader still has no run
                assert not (begun := await _begin(pm, "session-debrief")).is_error, begun.content
            for tool, args in (("record_note", note), ("change_holdings", holdings)):
                res = await sess.call_tool(tool, args)
                assert res.is_error, (tool, main_run, res.content)
        if service.state().active is not None:
            assert await _ledger_tools(service.state().active.run_id) == []
    for kind, body in (("note", note["note"]), ("holdings", holdings["change"])):
        r = await client.post(f"/v1/persons/me/changes/{kind}", json=body, headers=H(CHIEF_CHAT_TOK))
        assert r.status_code == 403 and r.json()["detail"]["error"] == "READ_ONLY_PRINCIPAL", kind
    after = await _counts(db)
    assert after["person_changes"] == before["person_changes"] and after["snapshots"] == before["snapshots"]
    assert after["agent_evidence"] == before["agent_evidence"]
    # product-chat is not an owner principal: no person data
    r = await client.get("/v1/persons/me", headers=H(PRODUCT_CHAT_TOK))
    assert r.status_code == 404, r.text


async def test_chief_desk_is_never_an_alt_agi_run(db, client):  # noqa: F811
    from alt_agi.agent_tier.schedule import parse_schedule

    for tok in (CHIEF_TOK, HERMES_TOK, CHAT_TOK, CHIEF_CHAT_TOK):
        async with mcp_session(tok) as sess:
            res = await _begin(sess, "chief-desk", subject="desk")
            assert res.is_error, (tok, res.content)
    with pytest.raises(Exception, match="chief-desk"):
        await service.start_run("chief-desk", {}, trigger="on_demand", requested_by="operator")
    r = await client.post("/v1/agent/runs", json={"skill": "chief-desk", "args": {}}, headers=H(ADMIN_TOK))
    assert r.status_code in (400, 404, 422), r.text
    with pytest.raises(ValueError, match="chief-desk"):
        parse_schedule("chief-desk@16:50")
    st = service.state()
    assert st.active is None and st.chat is None and st.office is None


async def test_production_mcp_admits_the_chat_readers(db, monkeypatch):  # noqa: F811
    from alt_agi.mcp_server.asgi import mcp_lifespan

    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    for name, tok in READERS:
        async with mcp_session(tok) as sess:
            assert not (await sess.call_tool("get_ops_status", {})).is_error, name
    async with mcp_lifespan():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
            hdr = {"Accept": "application/json, text/event-stream"}
            r = await c.post("/mcp", json=body, headers={**hdr, **H(READ_TOK)})  # a read principal of no class
            assert r.status_code == 403 and "chat reader" in r.text and "AGENT_PRINCIPAL_REQUIRED" in r.text
            for _, tok in READERS:
                assert (await c.post("/mcp", json=body, headers={**hdr, **H(tok)})).status_code != 403
