"""Advise-profile checks are stored from snapshots. The opening-range gate is not."""

from __future__ import annotations

import asyncio
import os
from datetime import date
from pathlib import Path

import pytest_asyncio
from httpx import ASGITransport, AsyncClient

os.environ.setdefault("ALT_AGI_ENVIRONMENT", "test")
os.environ.setdefault("ALT_AGI_DB_PATH", ":memory:")
os.environ.setdefault("ALT_AGI_API_TOKEN", "")

from alt_agi.main import app  # noqa: E402
from alt_agi.services.profile_checks import publish_profile_check  # noqa: E402
from alt_agi.storage.duckdb_database import DuckDatabase, set_duck  # noqa: E402

_ON = date(2026, 12, 18)


def _snap(snapshot_id: str, snapshot_type: str, strategy_id: str, payload: dict) -> dict:
    return {
        "snapshot_id": snapshot_id,
        "snapshot_type": snapshot_type,
        "context": {
            "installation_id": "it",
            "environment": "paper",
            "account_ref": "acct",
            "strategy_id": strategy_id,
            "strategy_version": "1",
            "config_digest": "cd",
            "data_feed": "desk",
            "source_type": "PAPER_ACTUAL",
        },
        "source_ref": "desk",
        "observed_at": "2026-12-18T21:00:00Z",
        "available_at": "2026-12-18T21:00:00Z",
        "quality": "COMPLETE",
        "payload": payload,
    }


@pytest_asyncio.fixture
async def client():
    db = DuckDatabase(":memory:")
    await asyncio.get_event_loop().run_in_executor(None, db.connect)
    set_duck(db)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        yield http
    db.close()


async def test_a_stored_plan_is_published_and_the_gate_is_not(client):
    plan = await client.post(
        "/v1/snapshots",
        json=_snap(
            "plan-1",
            "RESEARCH",
            "ALT-RET-01",
            {"contribution": "500", "symbols": ["VTI", "BND"]},
        ),
    )
    assert plan.status_code == 201, plan.text
    book = await client.post(
        "/v1/snapshots",
        json=_snap(
            "book-1",
            "EQUITY_BOOK",
            "ALT-RET-01",
            {
                "cash": "500",
                "positions": [
                    {"symbol": "VTI", "quantity": "10", "side": "long"},
                    {"symbol": "BND", "quantity": "10", "side": "long"},
                ],
                "fills": [],
                "cash_flows": [
                    {"flow_id": "c1", "kind": "contribution", "amount": "500", "occurred_on": "2026-12-02"}
                ],
            },
        ),
    )
    assert book.status_code == 201, book.text
    stored = await publish_profile_check("ALT-RET-01", environment="paper", on=_ON)
    assert stored["published"] is True
    assert stored["clean"] is True
    fetched = await client.get(f"/v1/intelligence/{stored['intelligence_id']}", params={"environment": "paper"})
    assert fetched.status_code == 200
    assert fetched.json()["typed_output_type"] == "PlanCheck"
    assert fetched.json()["model_id"] == "deterministic"
    gate = await publish_profile_check("ALT-ORB-01", environment="paper", on=_ON)
    assert gate == {"strategy_id": "ALT-ORB-01", "published": False, "reason": "opening_range_gate"}
    text = Path("alt_agi/services/profile_checks.py").read_text()
    assert "pipeline" not in text.split("pipeline_principal_name")[0]
    assert "catalyst_veto" not in text


async def test_a_household_review_copies_the_member_check_and_a_signal_needs_closes(client, monkeypatch):
    plan = await client.post(
        "/v1/snapshots",
        json=_snap("plan-2", "RESEARCH", "ALT-RET-01", {"contribution": "500", "symbols": ["VTI"]}),
    )
    assert plan.status_code == 201, plan.text
    await publish_profile_check("ALT-RET-01", environment="paper", on=_ON)
    household = await client.post(
        "/v1/snapshots",
        json=_snap(
            "hh-2",
            "RESEARCH",
            "ALT-ADV-01",
            {
                "household_id": "hh_banda",
                "accounts": [{"account_id": "ira", "strategy_id": "ALT-RET-01"}],
            },
        ),
    )
    assert household.status_code == 201, household.text
    review = await publish_profile_check("ALT-ADV-01", environment="paper", on=_ON)
    assert review["published"] is True
    fetched = await client.get(f"/v1/intelligence/{review['intelligence_id']}", params={"environment": "paper"})
    account = fetched.json()["typed_output"]["accounts"][0]
    assert account["strategy_id"] == "ALT-RET-01"
    assert account["clean"] is False
    assert review["clean"] is False
    rule = await client.post(
        "/v1/snapshots",
        json=_snap(
            "rule-1",
            "RESEARCH",
            "ALT-TACT-01",
            {"risk_symbol": "SPY", "defensive_symbol": "BIL", "lookback_sessions": 1, "threshold": "0"},
        ),
    )
    assert rule.status_code == 201, rule.text

    async def _unavailable(*_args, **_kwargs):
        return {"symbols": {"SPY": {"available": False, "dates": [], "closes": []}}}

    monkeypatch.setattr("alt_agi.services.market_data.daily_bars", _unavailable)
    missing = await publish_profile_check("ALT-TACT-01", environment="paper", on=_ON)
    assert missing["reason"] == "bars_required"
    signal = await publish_profile_check(
        "ALT-TACT-01",
        environment="paper",
        on=_ON,
        bars=[
            {"session_date": "2026-12-17", "close": "100", "symbol": "SPY"},
            {"session_date": "2026-12-18", "close": "110", "symbol": "SPY"},
        ],
    )
    assert signal["published"] is True
    assert signal["clean"] is True


async def test_an_open_short_publishes_a_cover_note(client):
    thesis = await client.post(
        "/v1/snapshots",
        json=_snap(
            "thesis-1",
            "RESEARCH",
            "ALT-SHORT-01",
            {"symbol": "XYZ", "thesis": "The breakout failed.", "cover_trigger": "Reclaim of the high."},
        ),
    )
    assert thesis.status_code == 201, thesis.text
    book = await client.post(
        "/v1/snapshots",
        json=_snap(
            "book-short",
            "EQUITY_BOOK",
            "ALT-SHORT-01",
            {
                "cash": "1000",
                "positions": [{"symbol": "XYZ", "quantity": "10", "side": "short"}],
                "fills": [],
            },
        ),
    )
    assert book.status_code == 201, book.text
    stored = await publish_profile_check("ALT-SHORT-01", environment="paper", on=_ON)
    assert stored["published"] is True
    assert stored["typed_output_type"] == "CoverNote"
    assert stored["clean"] is False
    fetched = await client.get(f"/v1/intelligence/{stored['intelligence_id']}", params={"environment": "paper"})
    note = fetched.json()["typed_output"]
    assert note["symbol"] == "XYZ"
    assert note["position_open"] is True


async def test_the_tactical_job_reads_daily_closes_for_the_named_etf(client, monkeypatch):
    rule = await client.post(
        "/v1/snapshots",
        json=_snap(
            "rule-2",
            "RESEARCH",
            "ALT-TACT-01",
            {"risk_symbol": "SPY", "defensive_symbol": "BIL", "lookback_sessions": 1, "threshold": "0"},
        ),
    )
    assert rule.status_code == 201, rule.text

    async def _closes(symbol, _days, _before):
        assert symbol == "SPY"
        return {
            "symbols": {
                "SPY": {
                    "available": True,
                    "dates": ["2026-12-17", "2026-12-18"],
                    "closes": ["100", "90"],
                }
            }
        }

    monkeypatch.setattr("alt_agi.services.market_data.daily_bars", _closes)
    stored = await publish_profile_check("ALT-TACT-01", environment="paper", on=_ON)
    assert stored["published"] is True
    assert stored["clean"] is False
    fetched = await client.get(f"/v1/intelligence/{stored['intelligence_id']}", params={"environment": "paper"})
    signal = fetched.json()["typed_output"]
    assert signal["decision"] == "rotate"
    assert signal["defensive_symbol"] == "BIL"


async def test_recorded_marks_facts_and_payouts_are_what_the_check_uses(client):
    unmarked = await client.post(
        "/v1/snapshots",
        json=_snap(
            "policy-1",
            "RESEARCH",
            "ALT-ALLOC-01",
            {
                "sleeves": [
                    {"sleeve": "etf", "target": "0.60", "band": "0.05"},
                    {"sleeve": "bond", "target": "0.30", "band": "0.05"},
                    {"sleeve": "cash", "target": "0.10", "band": "0.05"},
                ]
            },
        ),
    )
    assert unmarked.status_code == 201, unmarked.text
    bare = await client.post(
        "/v1/snapshots",
        json=_snap(
            "book-bare",
            "EQUITY_BOOK",
            "ALT-ALLOC-01",
            {
                "cash": "1000",
                "positions": [
                    {"symbol": "VTI", "quantity": "60", "side": "long", "instrument_class": "etf"},
                    {"symbol": "BND", "quantity": "30", "side": "long", "instrument_class": "bond"},
                ],
                "fills": [],
            },
        ),
    )
    assert bare.status_code == 201, bare.text
    waiting = await publish_profile_check("ALT-ALLOC-01", environment="paper", on=_ON)
    assert waiting["reason"] == "marks_required"
    marked = _snap(
        "book-marked",
        "EQUITY_BOOK",
        "ALT-ALLOC-01",
        {
            "cash": "1000",
            "positions": [
                {"symbol": "VTI", "quantity": "60", "side": "long", "instrument_class": "etf", "mark": "100"},
                {"symbol": "BND", "quantity": "30", "side": "long", "instrument_class": "bond", "mark": "100"},
            ],
            "fills": [],
        },
    )
    assert (await client.post("/v1/snapshots", json=marked)).status_code == 201
    drift = await publish_profile_check("ALT-ALLOC-01", environment="paper", on=_ON)
    assert drift["published"] is True and drift["clean"] is True

    thesis = _snap(
        "thesis-msft",
        "RESEARCH",
        "ALT-FUND-01",
        {
            "symbol": "MSFT",
            "thesis": "The franchise still compounds free cash flow.",
            "benchmark": "SPY",
            "max_weight": "0.20",
            "reviewed_as_of": "2026-09-01",
            "facts": {"filing": "2026-11-01", "guidance": "2026-09-01"},
            "holding_result": "0.04",
            "benchmark_result": "0.02",
        },
    )
    book = _snap(
        "book-msft",
        "EQUITY_BOOK",
        "ALT-FUND-01",
        {
            "cash": "7500",
            "positions": [{"symbol": "MSFT", "quantity": "10", "side": "long", "mark": "250"}],
            "fills": [],
        },
    )
    assert (await client.post("/v1/snapshots", json=thesis)).status_code == 201
    assert (await client.post("/v1/snapshots", json=book)).status_code == 201
    review = await publish_profile_check("ALT-FUND-01", environment="paper", on=_ON)
    assert review["published"] is True
    fetched = await client.get(f"/v1/intelligence/{review['intelligence_id']}", params={"environment": "paper"})
    typed = fetched.json()["typed_output"]
    assert typed["thesis"] == "The franchise still compounds free cash flow."
    assert typed["changes"] == ["filing"]
    assert typed["weight"] == "0.25"
    assert typed["weight_breach"] is True

    bare_policy = _snap("income-bare", "RESEARCH", "ALT-INC-01", {"symbol": "KO", "min_annual_payout": "2"})
    assert (await client.post("/v1/snapshots", json=bare_policy)).status_code == 201
    waiting_income = await publish_profile_check("ALT-INC-01", environment="paper", on=_ON)
    assert waiting_income["reason"] == "payouts_required"
    policy = _snap(
        "income-1",
        "RESEARCH",
        "ALT-INC-01",
        {
            "symbol": "KO",
            "min_annual_payout": "2",
            "payouts": [
                {"ex_date": "2026-03-01", "amount": "0.50"},
                {"ex_date": "2026-06-01", "amount": "0.50"},
            ],
        },
    )
    assert (await client.post("/v1/snapshots", json=policy)).status_code == 201
    income = await publish_profile_check("ALT-INC-01", environment="paper", on=_ON)
    assert income["published"] is True and income["clean"] is False


async def test_recorded_session_hold_and_event_facts_publish_their_checks(client):
    sheet = _snap(
        "sheet-1",
        "RESEARCH",
        "ALT-DISC-01",
        {"facts": [{"symbol": "AAPL", "halt": True}]},
    )
    assert (await client.post("/v1/snapshots", json=sheet)).status_code == 201
    hazard = await publish_profile_check("ALT-DISC-01", environment="paper", on=_ON)
    assert hazard["published"] is True and hazard["clean"] is True
    hazard_row = await client.get(f"/v1/intelligence/{hazard['intelligence_id']}", params={"environment": "paper"})
    assert hazard_row.json()["typed_output"]["stand_down"] is True

    idea = _snap(
        "idea-held",
        "RESEARCH",
        "ALT-SWING-01",
        {
            "symbol": "MSFT",
            "thesis": "Trend is intact after the pullback.",
            "hold_start": "2026-12-18",
            "hold_end": "2027-01-15",
            "invalidation": "Close back under the pullback low.",
            "events": [{"label": "earnings", "event_date": "2027-01-10"}],
            "sector_overlap": False,
            "trend": "up",
            "relative_strength": True,
        },
    )
    book = _snap(
        "book-swing",
        "EQUITY_BOOK",
        "ALT-SWING-01",
        {"cash": "1000", "positions": [{"symbol": "MSFT", "quantity": "10", "side": "long"}], "fills": []},
    )
    assert (await client.post("/v1/snapshots", json=idea)).status_code == 201
    assert (await client.post("/v1/snapshots", json=book)).status_code == 201
    calendar = await publish_profile_check("ALT-SWING-01", environment="paper", on=_ON)
    assert calendar["published"] is True and calendar["clean"] is False

    card = _snap(
        "event-1",
        "RESEARCH",
        "ALT-EVENT-01",
        {"symbol": "NVDA", "event_class": "earnings", "event_date": "2026-12-18", "past_moves": []},
    )
    flat = _snap(
        "book-event",
        "EQUITY_BOOK",
        "ALT-EVENT-01",
        {"cash": "0", "positions": [], "fills": []},
    )
    assert (await client.post("/v1/snapshots", json=card)).status_code == 201
    assert (await client.post("/v1/snapshots", json=flat)).status_code == 201
    exposure = await publish_profile_check("ALT-EVENT-01", environment="paper", on=_ON)
    assert exposure["published"] is True and exposure["clean"] is True


_CALL = {
    "occ_symbol": "AAPL270115C00190000",
    "underlying": "AAPL",
    "expiry": "2027-01-15",
    "right": "call",
    "strike": "190",
    "multiplier": 100,
}


async def test_recorded_prints_and_option_events_publish_their_checks(client):
    plan = _snap(
        "fut-plan",
        "RESEARCH",
        "ALT-FUT-01",
        {"root": "ES", "prints": [{"label": "CPI", "at": "2026-12-18T13:30:00Z"}]},
    )
    assert (await client.post("/v1/snapshots", json=plan)).status_code == 201
    waiting = await publish_profile_check("ALT-FUT-01", environment="paper", on=_ON)
    assert waiting["reason"] == "book_required"
    fut_book = _snap(
        "fut-book",
        "EQUITY_BOOK",
        "ALT-FUT-01",
        {
            "cash": "10000",
            "positions": [],
            "fills": [
                {
                    "fill_id": "f1",
                    "symbol": "ES",
                    "side": "buy",
                    "quantity": "1",
                    "price": "5000",
                    "filled_at": "2026-12-18T15:00:00Z",
                }
            ],
        },
    )
    assert (await client.post("/v1/snapshots", json=fut_book)).status_code == 201
    session = await publish_profile_check("ALT-FUT-01", environment="paper", on=_ON)
    assert session["published"] is True and session["clean"] is False
    session_row = await client.get(f"/v1/intelligence/{session['intelligence_id']}", params={"environment": "paper"})
    typed = session_row.json()["typed_output"]
    assert typed["closed_windows"][0]["label"] == "CPI"
    assert typed["cash_open_closed"] is False

    calendar = _snap(
        "opt-cal",
        "RESEARCH",
        "ALT-OPT-01",
        {"events": [{"label": "earnings", "event_date": "2027-01-10"}]},
    )
    opt_book = _snap(
        "opt-book",
        "EQUITY_BOOK",
        "ALT-OPT-01",
        {
            "cash": "10000",
            "positions": [{"symbol": "AAPL", "quantity": "1", "side": "long", "contract": _CALL}],
            "fills": [
                {
                    "fill_id": "o1",
                    "symbol": "AAPL",
                    "side": "buy_to_open",
                    "quantity": "1",
                    "price": "2.5",
                    "filled_at": "2026-12-16T15:00:00Z",
                    "contract": _CALL,
                }
            ],
        },
    )
    assert (await client.post("/v1/snapshots", json=calendar)).status_code == 201
    assert (await client.post("/v1/snapshots", json=opt_book)).status_code == 201
    exposure = await publish_profile_check("ALT-OPT-01", environment="paper", on=_ON)
    assert exposure["published"] is True and exposure["clean"] is False
    opt_row = await client.get(f"/v1/intelligence/{exposure['intelligence_id']}", params={"environment": "paper"})
    assert opt_row.json()["typed_output"]["premium_at_risk"] == "250"

    prem_cal = _snap("prem-cal", "RESEARCH", "ALT-PREM-01", {"events": []})
    prem_book = _snap(
        "prem-book",
        "EQUITY_BOOK",
        "ALT-PREM-01",
        {
            "cash": "10000",
            "positions": [
                {"symbol": "AAPL", "quantity": "100", "side": "long"},
                {"symbol": "AAPL", "quantity": "1", "side": "short", "contract": _CALL},
            ],
            "fills": [],
        },
    )
    assert (await client.post("/v1/snapshots", json=prem_cal)).status_code == 201
    assert (await client.post("/v1/snapshots", json=prem_book)).status_code == 201
    cycle = await publish_profile_check("ALT-PREM-01", environment="paper", on=_ON)
    assert cycle["published"] is True and cycle["clean"] is True
