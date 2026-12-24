"""Personas end to end: a profile from a template, the person's book and idea, the
deterministic check from public facts, the agent's review — and who may write what."""

from __future__ import annotations

import json
from datetime import date
from typing import Any

import pytest

from alt_agi.config import settings
from alt_agi.services import profile_checks
from alt_agi.services.profile_checks import check_strategy, latest_check
from alt_agi.services.profile_facts import FactProviders
from tests.integration.test_agent_tier import (  # noqa: F401 — fixtures
    ADMIN_TOK,
    HERMES_TOK,
    READ_TOK,
    TOKENS,
    H,
    _gateway_up,
    auth_on,
    client,
    db,
    mcp_session,
)

UI_TOK = "alt-ui-token-0123456789abcdef"
SID = "JANE-SWING"
ON = date(2026, 12, 18)
ON_S = ON.isoformat()


@pytest.fixture(autouse=True)
def ui_principal(monkeypatch, auth_on):  # noqa: F811
    tokens = [*json.loads(TOKENS), {"name": "alt-ui", "token": UI_TOK, "scopes": ["write"], "environments": ["paper"]}]
    monkeypatch.setattr(settings, "API_TOKENS", json.dumps(tokens))
    monkeypatch.setattr(settings, "COPILOT_PRINCIPALS", "alt-ui")


def _providers(close: str = "395", earnings: tuple[str, ...] = ("2027-01-27",)) -> FactProviders:
    """Recorded provider answers (Yahoo / SEC shapes) — no network in tests."""

    async def closes(symbols: list[str], days: int, on: date) -> dict[str, Any]:
        return {"symbols": {s: {"available": True, "dates": [ON_S], "closes": [float(close)]} for s in symbols}}

    async def filings(symbol: str) -> dict[str, Any]:
        return {"available": True, "filings": [{"form": "8-K", "filed_at": "2026-12-09"}]}

    return FactProviders(
        closes=closes,
        filings=filings,
        earnings=lambda s: {"available": True, "dates": list(earnings)},
        dividends=lambda s: {"available": True, "dividends": []},
        halts=lambda: {"available": True, "halts": []},
        macro=lambda: [{"available": True, "events": []}],
    )


def _ctx() -> dict[str, Any]:
    return {"installation_id": "jane", "environment": "paper", "account_ref": "jane-brokerage", "strategy_id": SID,
            "strategy_version": "1", "config_digest": "x", "data_feed": "person", "source_type": "PAPER_ACTUAL",
            "session_date": ON_S}  # fmt: skip


def _snap(sid: str, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
    return {"snapshot_id": sid, "snapshot_type": kind, "context": _ctx(), "source_ref": "jane",
            "observed_at": "2026-12-18T21:00:00Z", "available_at": "2026-12-18T21:00:00Z", "quality": "COMPLETE",
            "payload": payload}  # fmt: skip


async def _setup_swing(client) -> None:
    body = {"template": "swing_trader", "rules": [
        {"kind": "max_weight", "max_pct": "30"}, {"kind": "flat_into_events", "events": ["earnings"], "within_days": 2},
    ]}  # fmt: skip
    r = await client.put(f"/v1/profiles/{SID}", json=body, headers=H(UI_TOK))
    assert r.status_code == 200 and r.json()["created"] is True, r.text
    book = {"cash": "6000", "positions": [{"symbol": "MSFT", "quantity": "10", "side": "long"}], "fills": []}
    idea = {"symbol": "MSFT", "side": "long", "thesis": "Trend continuation after the pullback.",
            "opened_on": "2026-12-01", "hold_until": "2027-01-30", "invalidation_price": "400"}  # fmt: skip
    for snap in (_snap("jane-book-1", "EQUITY_BOOK", book), _snap("jane-idea-msft", "PROFILE_IDEA", idea)):
        r = await client.post("/v1/snapshots", json=snap, headers=H(UI_TOK))
        assert r.status_code == 201, r.text


async def test_templates_and_who_may_write_a_profile(db, client):
    templates = (await client.get("/v1/profiles/templates", headers=H(READ_TOK))).json()["templates"]
    assert {"swing_trader", "income_investor", "asset_allocator", "advisor"} <= {t["template"] for t in templates}
    body = {"template": "income_investor", "rules": [{"kind": "min_income", "annual_amount": "1200"}]}
    assert (await client.put("/v1/profiles/X-1", json=body, headers=H(HERMES_TOK))).status_code == 403  # agent
    assert (await client.put("/v1/profiles/X-1", json=body, headers=H(READ_TOK))).status_code == 403  # read only
    assert (await client.put("/v1/profiles/ALT-ORB-01", json=body, headers=H(ADMIN_TOK))).status_code == 422  # builtin
    assert (
        await client.put("/v1/profiles/X-1", json={**body, "template": "nope"}, headers=H(ADMIN_TOK))
    ).status_code == 404
    bad = {"template": "income_investor", "rules": [{"kind": "min_income", "annual_amount": "-5"}]}
    assert (await client.put("/v1/profiles/X-1", json=bad, headers=H(ADMIN_TOK))).status_code == 422
    r = await client.put("/v1/profiles/X-1", json=body, headers=H(ADMIN_TOK))
    assert r.json()["created"] is True and r.json()["profile"]["skill_ids"] == [
        "profile-review",
        "profile-copilot",
        "profile-feedback",
        "pot-preopen",
    ]
    assert (await client.put("/v1/profiles/X-1", json=body, headers=H(ADMIN_TOK))).json()["created"] is False
    listed = (await client.get("/v1/profiles", headers=H(READ_TOK))).json()["profiles"]
    assert [p["strategy_id"] for p in listed] == ["ALT-ORB-01", "X-1"]


async def test_check_from_the_book_the_idea_and_public_facts(db, client):
    await _setup_swing(client)
    out = await check_strategy(SID, ON, providers=_providers())
    assert out["published"] is True and out["clean"] is False, out
    row = await latest_check(SID, "paper", ON)
    assert row["model_id"] == "deterministic" and row["typed_output_type"] == "ProfileCheck"
    results = {r["rule"]: r for r in row["typed_output"]["results"]}
    # cash 6000 + MSFT 10 x 395 (Yahoo close) = 9950 -> MSFT 39.70% > the 30% maximum
    assert results["max_weight"]["status"] == "breach" and results["max_weight"]["values"]["MSFT"] == "39.70"
    assert results["idea:MSFT:invalidation"]["status"] == "breach"  # 395 < 400 (Yahoo close, not typed in)
    assert results["idea:MSFT:new_filing"]["status"] == "attention"  # SEC 8-K after the idea was written
    assert results["idea:MSFT:earnings_in_hold"]["status"] == "attention"
    assert row["input_snapshot_ids"] == ["jane-book-1", "jane-idea-msft"]
    # the read API returns the profile with that session's check
    got = (await client.get(f"/v1/profiles/{SID}", params={"session_date": ON_S}, headers=H(UI_TOK))).json()
    assert got["profile"]["template"] == "swing_trader" and got["check"]["intelligence_id"] == row["intelligence_id"]
    assert got["check"]["session_date"] == ON_S  # #184: was null (the date lives in the record's context)


async def test_a_rerun_with_changed_facts_supersedes(db, client):
    await _setup_swing(client)
    first = await check_strategy(SID, ON, providers=_providers(close="395"))
    second = await check_strategy(SID, ON, providers=_providers(close="420"))
    assert second["intelligence_id"].startswith(first["intelligence_id"] + "-r")
    row = await latest_check(SID, "paper", ON)
    assert row["intelligence_id"] == second["intelligence_id"]
    assert {r["rule"]: r["status"] for r in row["typed_output"]["results"]}["idea:MSFT:invalidation"] == "ok"


async def test_only_the_deterministic_producer_publishes_checks(db, client, monkeypatch):
    await _setup_swing(client)
    monkeypatch.setattr(profile_checks, "_principal", lambda: None)
    assert (await check_strategy(SID, ON, providers=_providers()))["reason"] == "no_deterministic_producer"
    forged = {"intelligence_id": "forged", "producer_run_id": "x", "skill_name": "profile-check",
              "skill_version": "1", "model_id": "deterministic", "context": _ctx(), "input_snapshot_ids": [],
              "as_of": "2026-12-18T21:00:00Z", "valid_until": "2026-12-25T21:00:00Z", "status": "COMPLETE",
              "evidence": [], "findings": [], "metrics": {}, "typed_output_type": "ProfileCheck",
              "typed_output": {"strategy_id": SID, "template": "swing_trader", "session_date": ON_S, "results": [],
                               "counts": {}, "clean": True}, "summary": "forged clean"}  # fmt: skip
    r = await client.post("/v1/intelligence", json=forged, headers=H(UI_TOK))
    assert r.status_code == 403, r.text  # a write token cannot forge a clean check


async def test_the_review_reads_the_check_and_a_clean_check_is_a_justified_no_op(db, client):
    await _setup_swing(client)
    await check_strategy(SID, ON, providers=_providers())
    async with mcp_session(HERMES_TOK) as sess:
        begun = await sess.call_tool("begin_run", {"skill": "profile-review", "session_date": ON_S, "label": "t"})
        assert begun.is_error  # the MCP begin_run is ORB's: a profile review is started with the profile's id
    from alt_agi.agent_tier.harness_runs import BeginRequest, begin_harness_run

    run = await begin_harness_run("hermes", BeginRequest("profile-review", ON_S, strategy_id=SID))
    assert run["environment"] == "paper" and run["strategy_id"] == SID
    async with mcp_session(HERMES_TOK) as sess:
        prof = await sess.call_tool("get_profile", {"session_date": ON_S})
        assert not prof.is_error, prof.content
        ev = prof.structured_content["evidence_id"]
        assert prof.structured_content["check"]["typed_output"]["clean"] is False
        noop = await sess.call_tool("report_no_op", {"reason": "nothing", "evidence_ids": [ev]})
        assert noop.is_error and "clean" in noop.content[0].text  # a dirty check is not a no-op
        pub = await sess.call_tool("publish_advisory_analysis", {
            "analysis_kind": "PROFILE_REVIEW",
            "summary": "MSFT closed below the idea's invalidation level; an 8-K arrived since the idea.",
            "observations": [{"statement": "MSFT closed below the invalidation level.", "grounded_in": [ev]}],
            "evidence_ids": [ev],
        })  # fmt: skip
        assert not pub.is_error, pub.content
        end = (await sess.call_tool("end_run", {})).structured_content
        assert end["verified"] is True and end["outcome"] == "published", end
    # an ALT-ORB-01 or foreign read from the profile run is refused (data scope)
    clean_sid = "CLEAN-INC"
    body = {"template": "income_investor", "rules": [{"kind": "contribution_plan", "monthly_amount": "1"}]}
    await client.put(f"/v1/profiles/{clean_sid}", json=body, headers=H(UI_TOK))
    snap = {**_snap("clean-book", "EQUITY_BOOK", {"cash": "10", "positions": [], "fills": [], "cash_flows": [
        {"flow_id": "c", "kind": "contribution", "amount": "5", "occurred_on": ON_S}]}),
        "context": {**_ctx(), "strategy_id": clean_sid}}  # fmt: skip
    assert (await client.post("/v1/snapshots", json=snap, headers=H(UI_TOK))).status_code == 201
    assert (await check_strategy(clean_sid, ON, providers=_providers()))["clean"] is True
    await begin_harness_run("hermes", BeginRequest("profile-review", ON_S, strategy_id=clean_sid))
    async with mcp_session(HERMES_TOK) as sess:
        foreign = await sess.call_tool("get_profile", {"strategy_id": SID})
        assert foreign.is_error  # another profile's check is outside this run
        ev = (await sess.call_tool("get_profile", {"session_date": ON_S})).structured_content["evidence_id"]
        assert not (await sess.call_tool("report_no_op", {"reason": "clean", "evidence_ids": [ev]})).is_error
        end = (await sess.call_tool("end_run", {})).structured_content
        assert end["verified"] is True and end["outcome"] == "no_op", end
