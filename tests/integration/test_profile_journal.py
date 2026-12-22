"""A profile decision and outcome stay off the ALT-ORB-01 signal path, and the host admits skills."""

from __future__ import annotations

import asyncio
from datetime import date
import os

import pytest
from httpx import ASGITransport, AsyncClient

os.environ.setdefault("ALT_AGI_ENVIRONMENT", "test")
os.environ.setdefault("ALT_AGI_DB_PATH", ":memory:")
os.environ.setdefault("ALT_AGI_API_TOKEN", "")

from alt_agi.agent_tier.harness_runs import BeginRequest, NoStoredCheck, SkillNotOnProfile, begin_harness_run  # noqa: E402
from alt_agi.agent_tier.profile_reads import bound_strategy  # noqa: E402
from alt_agi.agent_tier.scope import CALLER, AgentToolRefused  # noqa: E402
from alt_agi.agent_tier.service import state  # noqa: E402
from alt_agi.analytics.lever_value import CAVEATS  # noqa: E402
from alt_agi.contracts.profile import PersonaProfile, profile_from_template  # noqa: E402
from alt_agi.services.profile_checks import check_strategy  # noqa: E402
from alt_agi.services.profile_facts import FactProviders  # noqa: E402
from alt_agi.main import app  # noqa: E402
from alt_agi.services.profiles import ORB_GATE_ONLY, require_skill, save_profile  # noqa: E402
from alt_agi.services.provenance import TRADE_EVIDENCE_SNAPSHOT_TYPES  # noqa: E402
from alt_agi.storage.duckdb_database import DuckDatabase, set_duck  # noqa: E402


def _ctx(strategy_id: str = "ALT-SWING-01") -> dict:
    return {
        "installation_id": "it",
        "environment": "paper",
        "account_ref": "acct",
        "strategy_id": strategy_id,
        "strategy_version": "1",
        "config_digest": "cd",
        "data_feed": "broker-export",
        "source_type": "PAPER_ACTUAL",
    }


def _snap(snapshot_id: str, snapshot_type: str, payload: dict, strategy_id: str = "ALT-SWING-01") -> dict:
    return {
        "snapshot_id": snapshot_id,
        "snapshot_type": snapshot_type,
        "context": _ctx(strategy_id),
        "source_ref": "broker-export",
        "observed_at": "2020-01-16T21:00:00Z",
        "available_at": "2020-01-16T21:00:00Z",
        "quality": "COMPLETE",
        "payload": payload,
    }


def _book() -> dict:
    return {
        "cash": "1000",
        "positions": [{"symbol": "AAPL", "quantity": "10", "side": "long"}],
        "fills": [
            {
                "fill_id": "b",
                "symbol": "AAPL",
                "side": "buy",
                "quantity": "10",
                "price": "100",
                "filled_at": "2020-01-15T15:00:00Z",
            },
            {
                "fill_id": "s",
                "symbol": "AAPL",
                "side": "sell",
                "quantity": "10",
                "price": "110",
                "filled_at": "2020-01-16T15:00:00Z",
            },
        ],
    }


def _decision(**over: object) -> dict:
    payload = {
        "action": "taken",
        "symbol": "AAPL",
        "side": "buy",
        "quantity": "10",
        "decided_at": "2020-01-15T15:00:00Z",
    }
    payload.update(over)
    return payload


@pytest.fixture
async def client():
    db = DuckDatabase(":memory:")
    await asyncio.get_event_loop().run_in_executor(None, db.connect)
    set_duck(db)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        yield http
    db.close()


def test_profile_records_are_not_opening_range_evidence():
    assert "PROFILE_DECISION" not in TRADE_EVIDENCE_SNAPSHOT_TYPES
    assert "PROFILE_OUTCOME" not in TRADE_EVIDENCE_SNAPSHOT_TYPES


async def test_decision_and_outcome_are_scored_from_the_book(client):
    ordered = _snap("d-order", "PROFILE_DECISION", {**_decision(), "orders": [{"symbol": "AAPL"}]})
    refused = await client.post("/v1/snapshots", json=ordered)
    assert refused.status_code == 422 and any("orders" in err for err in refused.json()["detail"]["errors"])

    bare = _snap("d1", "PROFILE_DECISION", _decision())
    assert (await client.post("/v1/snapshots", json=bare)).status_code == 201
    again = await client.post("/v1/snapshots", json=bare)
    assert again.status_code == 201 and again.json()["created"] is False

    declined = _snap(
        "d0",
        "PROFILE_DECISION",
        {"action": "declined", "symbol": "MSFT", "side": "none", "decided_at": "2020-01-15T15:00:00Z"},
    )
    assert (await client.post("/v1/snapshots", json=declined)).status_code == 201

    orb = _snap("d-orb", "PROFILE_DECISION", _decision(), "ALT-ORB-01")
    refused = await client.post("/v1/snapshots", json=orb)
    assert refused.status_code == 422 and any("SIGNALS" in err for err in refused.json()["detail"]["errors"])

    assert (await client.post("/v1/snapshots", json=_snap("book-1", "EQUITY_BOOK", _book()))).status_code == 201
    link = {
        "decision_snapshot_id": "d1",
        "book_snapshot_id": "book-1",
        "window_start": "2020-01-01",
        "window_end": "2020-01-31",
    }
    forged = _snap("o-forge", "PROFILE_OUTCOME", {**link, "realized_pnl": "1"})
    assert (await client.post("/v1/snapshots", json=forged)).status_code == 422

    created = await client.post("/v1/snapshots", json=_snap("o1", "PROFILE_OUTCOME", link))
    assert created.status_code == 201, created.text
    got = await client.get("/v1/snapshots/o1", params={"environment": "paper"})
    assert got.json()["outcome"]["status"] == "closed"
    assert got.json()["outcome"]["realized_pnl"] == "100"
    public = await client.get("/v1/snapshots", params={"snapshot_type": "PROFILE_OUTCOME"})
    assert public.json()["items"] == []

    await client.post(
        "/v1/snapshots",
        json=_snap("d2", "PROFILE_DECISION", _decision(symbol="ZZZZ", quantity="4")),
    )
    empty = {**link, "decision_snapshot_id": "d2", "window_end": "2020-01-31"}
    assert (await client.post("/v1/snapshots", json=_snap("o-open", "PROFILE_OUTCOME", empty))).status_code == 201
    opened = await client.get("/v1/snapshots/o-open", params={"environment": "paper"})
    assert opened.json()["outcome"]["status"] == "open" and opened.json()["outcome"]["realized_pnl"] is None

    value = (await client.get("/v1/agent/value")).json()
    scored = {row["strategy_id"]: row for row in value["profile_outcomes"]}["ALT-SWING-01"]
    assert scored["verdict"] == "SCORED" and scored["realized_pnl"] == "100" and scored["open_excluded"] == 1

    # a window that has not ended yet does not hide the scored ones; it is excluded until it ends
    future = {**link, "window_start": "2099-12-01", "window_end": "2099-12-31"}
    assert (await client.post("/v1/snapshots", json=_snap("o-future", "PROFILE_OUTCOME", future))).status_code == 201
    later = {row["strategy_id"]: row for row in (await client.get("/v1/agent/value")).json()["profile_outcomes"]}
    swing = later["ALT-SWING-01"]
    assert swing["verdict"] == "SCORED" and swing["realized_pnl"] == "100" and swing["open_excluded"] == 2

    orb_levers = await client.get("/v1/analytics/levers", params={"strategy_id": "ALT-ORB-01", "environment": "paper"})
    assert orb_levers.json()["caveats"] == list(CAVEATS)
    swing = await client.get("/v1/analytics/levers", params={"strategy_id": "ALT-SWING-01", "environment": "paper"})
    assert swing.json()["levers"] == [] and swing.json()["missing"] == [ORB_GATE_ONLY]


def _advise_profile() -> PersonaProfile:
    return profile_from_template("ALT-HOST-01", "swing_trader", ())


async def test_a_skill_absent_from_the_profile_cannot_start(client):
    assert (await require_skill("ALT-ORB-01", "session-debrief")).decision_right == "gate"
    with pytest.raises(SkillNotOnProfile, match="not a skill of the ALT-ORB-01 profile"):
        await begin_harness_run("hermes", BeginRequest("profile-review", "2026-12-18"))
    await save_profile(_advise_profile())
    with pytest.raises(NoStoredCheck):  # the review needs that day's ProfileCheck
        await begin_harness_run("hermes", BeginRequest("profile-review", "2026-12-18", strategy_id="ALT-HOST-01"))
    published = await check_strategy("ALT-HOST-01", date(2026, 12, 18), providers=FactProviders())
    assert published["published"] is True, published
    st = state()
    try:
        begun = await begin_harness_run("hermes", BeginRequest("profile-review", "2026-12-18", strategy_id="ALT-HOST-01"))
        assert begun["strategy_id"] == "ALT-HOST-01" and begun["skill"] == "profile-review"
        token = CALLER.set("hermes")
        try:
            with pytest.raises(AgentToolRefused, match="ALT-ORB-01"):
                await bound_strategy("ALT-ORB-01")
            assert await bound_strategy(None) == "ALT-HOST-01"
        finally:
            CALLER.reset(token)
    finally:
        st.active = None
        st.ledger_owner = None


async def test_profile_copilot_needs_a_strategy_and_does_not_order(client, monkeypatch):
    # #144: pin the clock outside the copilot blackout (16:00-17:30 ET on trading days), which is checked first
    import alt_agi.services.copilot as copilot_svc  # noqa: PLC0415
    from datetime import datetime  # noqa: PLC0415
    from zoneinfo import ZoneInfo  # noqa: PLC0415

    monkeypatch.setattr(copilot_svc, "now_et", lambda: datetime(2030, 1, 2, 10, 0, tzinfo=ZoneInfo("America/New_York")))
    missing = await client.post("/v1/copilot/requests", json={"text": "what is on the book", "mode": "profile"})
    assert missing.status_code == 422
    targeted = await client.post(
        "/v1/copilot/requests",
        json={"text": "buy AAPL now", "mode": "propose", "strategy_id": "ALT-SWING-01"},
    )
    assert targeted.status_code == 422
