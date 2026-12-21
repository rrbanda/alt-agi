"""A person changes their own pots as diff cards: ``old`` is verified against what is stored,
explicit changes (rules, holdings, ideas) and implicit ones (journal decisions, undo within 24 h)
land in the person_changes ledger; an agent writes only from a chat-action run for that pot, and
nobody writes a pot they do not own (or ALT-ORB-01)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from alt_agi.agent_tier import service
from alt_agi.config import settings
from alt_agi.services import profile_facts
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
UI_TOK = "alt-ui-token-0123456789abcdef"
OTHER_TOK = "other-ui-token-0123456789abcdef"
POT = "RAGHU-SWING"
DAY = "2026-12-15"
ME = {"person_id": "raghu", "display_name": "Raghu", "principals": ["hermes-chat", "alt-ui"], "strategies": []}
MAX_WEIGHT = {"kind": "max_weight", "max_pct": "30"}
_REAL_PROVIDERS = profile_facts.FactProviders


def _offline_providers() -> profile_facts.FactProviders:
    async def closes(symbols: list[str], days: int, on: Any) -> dict[str, Any]:
        return {"symbols": {s: {"available": False} for s in symbols}}

    async def filings(symbol: str) -> dict[str, Any]:
        return {"available": True, "filings": []}

    return _REAL_PROVIDERS(
        closes=closes,
        filings=filings,
        earnings=lambda s: {"available": True, "dates": []},
        dividends=lambda s: {"available": True, "dividends": []},
        halts=lambda: {"available": True, "halts": []},
        macro=lambda: [{"available": True, "events": []}],
    )


@pytest.fixture(autouse=True)
def chat_on(monkeypatch, auth_on):  # noqa: F811
    tokens = [
        *json.loads(TOKENS),
        {"name": "hermes-chat", "token": CHAT_TOK, "scopes": ["write"], "environments": ["paper"]},
        {"name": "alt-ui", "token": UI_TOK, "scopes": ["write"], "environments": ["paper"]},
        {"name": "other-ui", "token": OTHER_TOK, "scopes": ["write"], "environments": ["paper"]},
    ]
    monkeypatch.setattr(settings, "API_TOKENS", json.dumps(tokens))
    monkeypatch.setattr(settings, "AGENT_PRINCIPALS", "hermes,hermes-chat")
    monkeypatch.setattr(settings, "AGENT_CHAT_PRINCIPALS", "hermes-chat")
    monkeypatch.setattr(settings, "COPILOT_PRINCIPALS", "alt-ui,other-ui")
    # a trading pot's change re-checks it (spec 0004): recorded provider answers, no network
    monkeypatch.setattr(profile_facts, "FactProviders", _offline_providers)
    service.state().chat = None
    yield
    service.state().chat = None


async def _setup(client) -> None:  # noqa: F811
    assert (await client.put("/v1/persons/raghu", json=ME, headers=H(ADMIN_TOK))).status_code == 200
    other = {"person_id": "sam", "display_name": "Sam", "principals": ["other-ui"], "strategies": []}
    assert (await client.put("/v1/persons/sam", json=other, headers=H(ADMIN_TOK))).status_code == 200
    body = {"template": "swing_trader", "owner": "raghu", "label": "Swing account", "rules": [MAX_WEIGHT]}
    assert (await client.put(f"/v1/profiles/{POT}", json=body, headers=H(UI_TOK))).status_code == 200


async def test_rules_change_only_from_the_stored_old_value(client, db):  # noqa: F811
    await _setup(client)
    stale = {"strategy_id": POT, "rules": [{"kind": "max_weight", "old": {"max_pct": "25"}, "new": {"max_pct": "20"}}]}
    r = await client.post("/v1/persons/me/changes/profile", json=stale, headers=H(UI_TOK))
    assert r.status_code == 409 and r.json()["detail"]["error"] == "STALE_CHANGE"
    assert r.json()["detail"]["current"]["max_pct"] == "30"
    change = {"strategy_id": POT, "source_message": "tighten my max position to 20%", "rules": [
        {"kind": "max_weight", "old": MAX_WEIGHT, "new": {"max_pct": "20"}},
        {"kind": "loss_limit", "new": {"amount": "500"}},
    ]}  # fmt: skip
    r = await client.post("/v1/persons/me/changes/profile", json=change, headers=H(UI_TOK))
    assert r.status_code == 200, r.text
    card = r.json()
    assert card["tier"] == "explicit" and card["pot_label"] == "Swing account" and card["requested_by"] == "alt-ui"
    assert [d["field"] for d in card["diff"]] == ["rule:max_weight", "rule:loss_limit"]
    assert card["diff"][0]["old"]["max_pct"] == "30" and card["diff"][0]["new"]["max_pct"] == "20"
    profile = (await client.get(f"/v1/profiles/{POT}", headers=H(READ_TOK))).json()["profile"]
    assert {r["kind"] for r in profile["rules"]} == {"max_weight", "loss_limit"}
    assert profile["owner"] == "raghu"  # ownership survives a change


async def test_only_the_owner_writes_and_never_orb(client, db):  # noqa: F811
    await _setup(client)
    change = {"strategy_id": POT, "label": {"old": "Swing account", "new": "Mine now"}}
    r = await client.post("/v1/persons/me/changes/profile", json=change, headers=H(OTHER_TOK))
    assert r.status_code == 403 and r.json()["detail"]["error"] == "POT_FORBIDDEN"
    r = await client.post(
        "/v1/persons/me/changes/profile", json={**change, "strategy_id": "ALT-ORB-01"}, headers=H(UI_TOK)
    )
    assert r.status_code == 403
    r = await client.post("/v1/persons/me/changes/profile", json=change, headers=H(READ_TOK))
    assert r.status_code == 403  # read scope / unmapped
    # an agent outside a chat-action run cannot write a pot
    r = await client.post("/v1/persons/me/changes/profile", json=change, headers=H(CHAT_TOK))
    assert r.status_code == 403 and r.json()["detail"]["error"] == "AGENT_WRITE_FORBIDDEN"
    r = await client.post("/v1/persons/me/changes/profile", json=change, headers=H(HERMES_TOK))
    assert r.status_code == 403


async def test_holdings_and_ideas_write_new_snapshots(client, db):  # noqa: F811
    await _setup(client)
    buy = {"strategy_id": POT, "positions": [{"symbol": "MSFT", "new": {"quantity": "50", "side": "long"}}],
           "cash": {"old": "0", "new": "-22600"},
           "fills_added": [{"fill_id": "f1", "symbol": "MSFT", "side": "buy", "quantity": "50", "price": "452",
                            "filled_at": "2026-12-15T15:00:00Z"}]}  # fmt: skip
    r = await client.post("/v1/persons/me/changes/holdings", json=buy, headers=H(UI_TOK))
    assert r.status_code == 200, r.text
    book_id = r.json()["applied_ref"]
    book = (await client.get(f"/v1/snapshots/{book_id}", headers=H(UI_TOK))).json()
    assert book["snapshot_type"] == "EQUITY_BOOK" and book["payload"]["positions"][0]["symbol"] == "MSFT"
    again = await client.post("/v1/persons/me/changes/holdings", json=buy, headers=H(UI_TOK))
    assert again.status_code == 409  # MSFT is held now: "old: none" is stale
    trim = {
        "strategy_id": POT,
        "positions": [
            {"symbol": "MSFT", "old": {"quantity": "50", "side": "long"}, "new": {"quantity": "20", "side": "long"}}
        ],
    }
    assert (await client.post("/v1/persons/me/changes/holdings", json=trim, headers=H(UI_TOK))).status_code == 200
    idea = {"symbol": "MSFT", "side": "long", "thesis": "Cloud growth.", "opened_on": DAY, "invalidation_price": "420"}
    r = await client.post("/v1/persons/me/changes/idea", json={"strategy_id": POT, "symbol": "MSFT", "new": idea},
                          headers=H(UI_TOK))  # fmt: skip
    assert r.status_code == 200, r.text
    closed = {**idea, "status": "closed"}
    stale = await client.post("/v1/persons/me/changes/idea", json={"strategy_id": POT, "symbol": "MSFT", "new": closed},
                              headers=H(UI_TOK))  # fmt: skip
    assert stale.status_code == 409
    r = await client.post("/v1/persons/me/changes/idea",
                          json={"strategy_id": POT, "symbol": "MSFT", "old": idea, "new": closed}, headers=H(UI_TOK))  # fmt: skip
    assert r.status_code == 200
    kinds = [c["kind"] for c in (await client.get("/v1/persons/me/changes", headers=H(UI_TOK))).json()["changes"]]
    assert kinds == ["idea", "idea", "holdings", "holdings"]


async def test_a_journal_decision_is_undone_within_the_window(client, db):  # noqa: F811
    await _setup(client)
    decision = {
        "action": "taken",
        "symbol": "AAPL",
        "side": "buy",
        "quantity": "10",
        "decided_at": "2026-12-15T15:00:00Z",
    }
    r = await client.post("/v1/persons/me/changes/decision", json={"strategy_id": POT, "decision": decision},
                          headers=H(UI_TOK))  # fmt: skip
    assert r.status_code == 200 and r.json()["tier"] == "implicit" and r.json()["undo_until"]
    card = r.json()
    assert (await client.post("/v1/persons/me/changes/undo", json={"change_id": card["change_id"]},
                              headers=H(OTHER_TOK))).status_code == 403  # fmt: skip
    r = await client.post("/v1/persons/me/changes/undo", json={"change_id": card["change_id"]}, headers=H(UI_TOK))
    assert r.status_code == 200 and r.json()["kind"] == "undo"
    gone = (await client.get(f"/v1/snapshots/{card['applied_ref']}", headers=H(ADMIN_TOK))).json()
    assert gone["context"]["source_type"] == "QUARANTINED_FIXTURE"  # kept for audit, out of every read
    again = await client.post("/v1/persons/me/changes/undo", json={"change_id": card["change_id"]}, headers=H(UI_TOK))
    assert again.status_code == 409
    changes = (await client.get("/v1/persons/me/changes", headers=H(UI_TOK))).json()["changes"]
    assert [(c["kind"], c["status"]) for c in changes] == [("undo", "applied"), ("decision", "undone")]


async def test_chat_writes_a_pot_change_in_a_pot_scoped_chat_run(client, db):  # noqa: F811
    await _setup(client)
    async with mcp_session(CHAT_TOK) as chat:
        pots = (await chat.call_tool("get_my_pots", {})).structured_content
        assert [p["strategy_id"] for p in pots["pots"]] == [POT]
        foreign = await chat.call_tool("begin_run", {"skill": "chat-action", "subject": "SAM-POT", "label": "t"})
        assert foreign.is_error
        begun = await chat.call_tool("begin_run", {"skill": "chat-action", "session_date": DAY, "subject": POT,
                                                   "label": "tighten max weight"})  # fmt: skip
        assert not begun.is_error, begun.content
        assert begun.structured_content["strategy_id"] == POT and begun.structured_content["environment"] == "paper"
        prof = await chat.call_tool("get_profile", {})  # the old value comes from a read in this run
        assert not prof.is_error, prof.content
        assert prof.structured_content["profile"]["rules"] == [MAX_WEIGHT]
        stale = await chat.call_tool("change_profile", {"change": {"strategy_id": POT, "rules": [
            {"kind": "max_weight", "old": {"max_pct": "10"}, "new": {"max_pct": "20"}}]}})  # fmt: skip
        assert stale.is_error and "STALE_CHANGE" in stale.content[0].text
        res = await chat.call_tool("change_profile", {"change": {"strategy_id": POT, "source_message": "make it 20%",
            "rules": [{"kind": "max_weight", "old": MAX_WEIGHT, "new": {"max_pct": "20"}}]}})  # fmt: skip
        assert not res.is_error, res.content
        card = res.structured_content
        assert card["requested_by"] == "hermes-chat" and card["producer_run_id"] == begun.structured_content["run_id"]
        end = (await chat.call_tool("end_run", {"note": "approved"})).structured_content
        assert end["verified"] is True and end["outcome"] == "published", end
    row = await AgentRunRepo(get_duck()).get(begun.structured_content["run_id"])
    assert row["runtime"]["expected_records"] == [f"change:{card['change_id']}"]


async def test_the_cron_principal_never_gets_pot_tools(client, db):  # noqa: F811
    await _setup(client)
    async with mcp_session(HERMES_TOK) as cron:
        await cron.call_tool("begin_run", {"skill": "regime-review", "session_date": DAY, "label": "t"})
        res = await cron.call_tool("record_decision", {"entry": {"strategy_id": POT, "decision": {
            "action": "declined", "symbol": "AAPL", "side": "none", "decided_at": "2026-12-15T15:00:00Z"}}})  # fmt: skip
        assert res.is_error  # not a chat principal → AGENT_WRITE_FORBIDDEN


async def test_the_menu_is_the_same_for_everyone_and_never_ranked(client, db):  # noqa: F811
    await _setup(client)
    mine = (await client.get("/v1/onboarding", headers=H(UI_TOK))).json()
    theirs = (await client.get("/v1/onboarding", headers=H(READ_TOK))).json()
    assert mine == theirs and "never" in mine["notice"]
    ids = [a["approach_id"] for a in mine["approaches"]]
    assert ids[0] == "day_trader" and ids[-1] == "ALT-ORB-01" and "advisor" not in ids
    day = mine["approaches"][0]
    assert any("97%" in b["statement"] and "Chague" in b["source"] for b in day["base_rates"])
    assert {q["key"] for q in mine["questions"]} >= {"purpose", "loss_scenario", "drawdown_plan", "rules"}
    assert not any(
        "suit" in a["what_it_is"].lower() or "recommend" in a["what_it_is"].lower() for a in mine["approaches"]
    )


async def test_a_new_pot_from_the_menu_with_the_persons_plan(client, db):  # noqa: F811
    await _setup(client)
    plan = {"purpose": "retirement in 25 years", "drawdown_plan": "keep contributing; do not sell in a fall"}
    body = {"template": "asset_allocator", "label": "Retirement IRA", "plan": plan,
            "rules": [{"kind": "target_allocation", "targets": {"VTI": "60", "BND": "40"}, "band_pct": "5"}]}  # fmt: skip
    r = await client.post("/v1/persons/me/changes/pot", json=body, headers=H(UI_TOK))
    assert r.status_code == 200, r.text
    card = r.json()
    assert card["kind"] == "pot" and card["strategy_id"] == "RAGHU-RETIREMENT-IRA" and card["tier"] == "explicit"
    profile = (await client.get("/v1/profiles/RAGHU-RETIREMENT-IRA", headers=H(READ_TOK))).json()["profile"]
    assert profile["owner"] == "raghu" and profile["plan"]["drawdown_plan"] == plan["drawdown_plan"]
    assert (await client.post("/v1/persons/me/changes/pot", json=body, headers=H(UI_TOK))).status_code == 409
    assert (await client.post("/v1/persons/me/changes/pot", json={**body, "template": "advisor"},
                              headers=H(UI_TOK))).status_code == 422  # fmt: skip
    pots = (await client.get("/v1/persons/me", headers=H(UI_TOK))).json()["pots"]
    assert {p["strategy_id"] for p in pots} == {POT, "RAGHU-RETIREMENT-IRA"}
    # the plan is the person's: changed only as a card naming the stored plan
    stale = {"strategy_id": "RAGHU-RETIREMENT-IRA", "plan": {"new": {"purpose": "house"}}}
    assert (await client.post("/v1/persons/me/changes/profile", json=stale, headers=H(UI_TOK))).status_code == 409
    ok = {**stale, "plan": {"old": plan, "new": {**plan, "purpose": "house in 5 years"}}}
    assert (await client.post("/v1/persons/me/changes/profile", json=ok, headers=H(UI_TOK))).status_code == 200


async def test_the_agent_never_sets_a_threshold_the_person_did_not_say(client, db):  # noqa: F811
    await _setup(client)
    rules = [{"kind": "max_weight", "max_pct": "15"}]
    async with mcp_session(CHAT_TOK) as chat:
        begun = await chat.call_tool("begin_run", {"skill": "chat-action", "session_date": DAY, "label": "onboard"})
        assert not begun.is_error, begun.content
        pot = {"template": "swing_trader", "label": "Fun money", "rules": rules,
               "source_message": "I want a small swing account, keep positions small"}  # fmt: skip
        refused = await chat.call_tool("create_pot", {"pot": pot})
        assert (
            refused.is_error and "THRESHOLD_NOT_STATED" in refused.content[0].text and "15" in refused.content[0].text
        )
        ok = await chat.call_tool("create_pot", {"pot": {**pot, "source_message": "no single stock over 15% please"}})
        assert not ok.is_error, ok.content
        assert ok.structured_content["strategy_id"] == "RAGHU-FUN-MONEY"
        end = (await chat.call_tool("end_run", {"note": "approved"})).structured_content
        assert end["verified"] is True and end["outcome"] == "published", end
        await chat.call_tool("begin_run", {"skill": "chat-action", "session_date": DAY, "subject": POT, "label": "t"})
        change = {"strategy_id": POT, "source_message": "lower it please",
                  "rules": [{"kind": "max_weight", "old": MAX_WEIGHT, "new": {"max_pct": "10"}}]}  # fmt: skip
        res = await chat.call_tool("change_profile", {"change": change})
        assert res.is_error and "THRESHOLD_NOT_STATED" in res.content[0].text
        await chat.call_tool("end_run", {"note": "declined"})


async def test_a_note_is_kept_at_once_and_undone_within_the_window(client, db):  # noqa: F811
    await _setup(client)
    note = {"strategy_id": POT, "text": "Felt rushed on the AAPL entry.", "tags": ["fomo"], "symbol": "AAPL"}
    assert (await client.post("/v1/persons/me/changes/note", json={**note, "tags": ["Bad Tag"]},
                              headers=H(UI_TOK))).status_code == 422  # fmt: skip
    r = await client.post("/v1/persons/me/changes/note", json=note, headers=H(UI_TOK))
    assert r.status_code == 200 and r.json()["tier"] == "implicit" and r.json()["undo_until"]
    card = r.json()
    notes = (await client.get("/v1/persons/me/changes", params={"kind": "note"}, headers=H(UI_TOK))).json()["changes"]
    assert [n["diff"][0]["new"]["text"] for n in notes] == ["Felt rushed on the AAPL entry."]
    r = await client.post("/v1/persons/me/changes/undo", json={"change_id": card["change_id"]}, headers=H(UI_TOK))
    assert r.status_code == 200
    notes = (await client.get("/v1/persons/me/changes", params={"kind": "note"}, headers=H(UI_TOK))).json()["changes"]
    assert notes[0]["status"] == "undone", notes
    async with mcp_session(CHAT_TOK) as chat:
        await chat.call_tool("begin_run", {"skill": "chat-action", "session_date": DAY, "subject": POT, "label": "n"})
        res = await chat.call_tool("record_note", {"note": {"strategy_id": POT, "text": "Patience paid off."}})
        assert not res.is_error, res.content
        listed = (await chat.call_tool("list_my_changes", {"kind": "note"})).structured_content
        assert listed["changes"][0]["diff"][0]["new"]["text"] == "Patience paid off."
        end = (await chat.call_tool("end_run", {})).structured_content
        assert end["verified"] is True, end


async def test_the_plans_trigger_is_the_persons_number_too(client, db):  # noqa: F811
    await _setup(client)
    async with mcp_session(CHAT_TOK) as chat:
        await chat.call_tool("begin_run", {"skill": "chat-action", "session_date": DAY, "subject": POT, "label": "p"})
        plan = {"drawdown_plan": "keep calm", "drawdown_trigger_pct": "20"}
        change = {"strategy_id": POT, "plan": {"new": plan}, "source_message": "remind me of my plan in a big fall"}
        refused = await chat.call_tool("change_profile", {"change": change})
        assert refused.is_error and "THRESHOLD_NOT_STATED" in refused.content[0].text
        ok = await chat.call_tool("change_profile", {"change": {**change, "source_message":
                                  "show me my plan if I'm down 20% from the high over the last 63 days"}})  # fmt: skip
        assert not ok.is_error, ok.content
        await chat.call_tool("end_run", {})


async def test_rules_are_reconfirmed_on_the_weekly_heartbeat_after_a_quarter(client, db):  # noqa: F811
    await _setup(client)  # a PUT profile carries no confirmation date: asked until confirmed
    gate = (await client.get("/v1/profiles/reviews", headers=H(ADMIN_TOK))).json()
    assert gate["reconfirm"] == [POT] and gate["pots"][0]["rules_confirmed_on"] is None
    r = await client.post("/v1/persons/me/changes/confirm",
                          json={"strategy_id": POT, "source_message": "still good"}, headers=H(UI_TOK))  # fmt: skip
    assert r.status_code == 200 and r.json()["kind"] == "confirm" and r.json()["tier"] == "implicit"
    gate = (await client.get("/v1/profiles/reviews", headers=H(ADMIN_TOK))).json()
    assert gate["reconfirm"] == [] and gate["pots"][0]["rules_confirmed_on"] is not None
    later = (await client.get("/v1/profiles/reviews", params={"session_date": "2027-06-01"},
                              headers=H(ADMIN_TOK))).json()  # fmt: skip
    assert later["reconfirm"] == [POT]  # a quarter on
    change = {"strategy_id": POT, "rules": [{"kind": "max_weight", "old": MAX_WEIGHT, "new": {"max_pct": "25"}}]}
    assert (await client.post("/v1/persons/me/changes/profile", json=change, headers=H(UI_TOK))).status_code == 200
    profile = (await client.get(f"/v1/profiles/{POT}", headers=H(READ_TOK))).json()["profile"]
    assert profile["rules_confirmed_on"] is not None  # a rule change is a confirmation too


async def test_approval_health_counts_approved_and_declined_cards(client, db):  # noqa: F811
    await _setup(client)
    async with mcp_session(CHAT_TOK) as chat:
        await chat.call_tool("begin_run", {"skill": "chat-action", "session_date": DAY, "subject": POT, "label": "a"})
        change = {"strategy_id": POT, "source_message": "20% max",
                  "rules": [{"kind": "max_weight", "old": MAX_WEIGHT, "new": {"max_pct": "20"}}]}  # fmt: skip
        assert not (await chat.call_tool("change_profile", {"change": change})).is_error
        assert (await chat.call_tool("end_run", {"note": "approved"})).structured_content["verified"] is True
        await chat.call_tool("begin_run", {"skill": "chat-action", "session_date": DAY, "subject": POT, "label": "b"})
        await chat.call_tool("end_run", {"note": "declined"})  # the person said no in the thread
        await chat.call_tool("begin_run", {"skill": "chat-action", "session_date": DAY, "subject": POT, "label": "c"})
        assert not (await chat.call_tool("record_note", {"note": {"strategy_id": POT, "text": "calm day"}})).is_error
        await chat.call_tool("end_run", {})
    health = (await client.get("/v1/persons/me/approvals", headers=H(UI_TOK))).json()
    assert (health["chat_actions"], health["explicit_approved"], health["declined_or_not_written"]) == (3, 1, 1)
    assert health["approve_rate"] == "0.50" and health["explicit_cards"] == 1 and health["implicit_entries"] == 1
    assert health["rubber_stamp_risk"] is False
    assert (await client.get("/v1/persons/me/approvals", headers=H(ADMIN_TOK))).status_code == 404
