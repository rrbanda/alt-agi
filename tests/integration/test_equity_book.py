"""EQUITY_BOOK is a read-only account observation. It is not an order and not a ranking input."""

from __future__ import annotations

import asyncio
import os

import pytest_asyncio
from httpx import ASGITransport, AsyncClient

os.environ.setdefault("ALT_AGI_ENVIRONMENT", "test")
os.environ.setdefault("ALT_AGI_DB_PATH", ":memory:")
os.environ.setdefault("ALT_AGI_API_TOKEN", "")

from alt_agi.main import app  # noqa: E402
from alt_agi.services.provenance import TRADE_EVIDENCE_SNAPSHOT_TYPES  # noqa: E402
from alt_agi.storage.duckdb_database import DuckDatabase, set_duck  # noqa: E402


def _book(**payload_over: object) -> dict:
    payload = {
        "cash": "12000.50",
        "positions": [{"symbol": "AAPL", "quantity": "10", "side": "long"}],
        "fills": [
            {
                "fill_id": "f1",
                "symbol": "AAPL",
                "side": "buy",
                "quantity": "10",
                "price": "190.25",
                "filled_at": "2026-12-16T15:00:00Z",
            }
        ],
    }
    payload.update(payload_over)
    return {
        "snapshot_id": "book-1",
        "snapshot_type": "EQUITY_BOOK",
        "context": {
            "installation_id": "it",
            "environment": "paper",
            "account_ref": "acct",
            "strategy_id": "ALT-SWING-01",
            "strategy_version": "1",
            "config_digest": "cd",
            "data_feed": "broker-export",
            "source_type": "PAPER_ACTUAL",
        },
        "source_ref": "broker-export",
        "observed_at": "2026-12-16T21:00:00Z",
        "available_at": "2026-12-16T21:00:00Z",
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


def test_the_book_is_not_opening_range_evidence():
    assert "EQUITY_BOOK" not in TRADE_EVIDENCE_SNAPSHOT_TYPES


async def test_book_is_stored_and_hidden_from_public_reads(client):
    created = await client.post("/v1/snapshots", json=_book())
    assert created.status_code == 201, created.text
    assert created.json()["created"] is True
    again = await client.post("/v1/snapshots", json=_book())
    assert again.status_code == 201 and again.json()["created"] is False

    public = await client.get("/v1/snapshots", params={"snapshot_type": "EQUITY_BOOK"})
    assert public.json()["items"] == []
    paper = await client.get(
        "/v1/snapshots",
        params={"snapshot_type": "EQUITY_BOOK", "environment": "paper", "strategy_id": "ALT-SWING-01"},
    )
    assert [row["snapshot_id"] for row in paper.json()["items"]] == ["book-1"]
    ranked = await client.get(
        "/v1/snapshots", params={"snapshot_type": "CANDIDATES", "environment": "paper", "strategy_id": "ALT-SWING-01"}
    )
    assert ranked.json()["items"] == []


async def test_book_rejects_an_order_and_a_public_source(client):
    ordered = _book(orders=[{"symbol": "AAPL", "side": "buy", "quantity": "1"}])
    refused = await client.post("/v1/snapshots", json=ordered)
    assert refused.status_code == 422
    assert any("orders" in err for err in refused.json()["detail"]["errors"])

    power = _book(buying_power="50000")
    refused = await client.post("/v1/snapshots", json=power)
    assert refused.status_code == 422
    assert any("buying_power" in err for err in refused.json()["detail"]["errors"])

    public = _book()
    public["context"]["source_type"] = "PUBLIC_OBSERVATION"
    public["context"]["environment"] = "public"
    refused = await client.post("/v1/snapshots", json=public)
    assert refused.status_code == 422
    assert any("PAPER_ACTUAL or LIVE_ACTUAL" in err for err in refused.json()["detail"]["errors"])


async def test_book_accepts_a_short_and_rejects_a_duplicate_and_an_option_symbol(client):
    short = _book(
        positions=[{"symbol": "XYZ", "quantity": "4", "side": "short"}],
        fills=[
            {
                "fill_id": "s1",
                "symbol": "XYZ",
                "side": "sell_short",
                "quantity": "4",
                "price": "18.40",
                "filled_at": "2026-12-16T15:30:00Z",
            }
        ],
    )
    short["snapshot_id"] = "book-short"
    assert (await client.post("/v1/snapshots", json=short)).status_code == 201

    dup = _book(
        positions=[
            {"symbol": "AAPL", "quantity": "1", "side": "long"},
            {"symbol": "AAPL", "quantity": "2", "side": "long"},
        ]
    )
    dup["snapshot_id"] = "book-dup"
    refused = await client.post("/v1/snapshots", json=dup)
    assert refused.status_code == 422
    assert any("same symbol and side" in err for err in refused.json()["detail"]["errors"])

    option = _book(positions=[{"symbol": "AAPL260117C190", "quantity": "1", "side": "long"}])
    option["snapshot_id"] = "book-opt"
    refused = await client.post("/v1/snapshots", json=option)
    assert refused.status_code == 422
    assert any("symbol" in err for err in refused.json()["detail"]["errors"])


def _contract(**over: object) -> dict:
    row = {
        "occ_symbol": "AAPL260117C00190000",
        "underlying": "AAPL",
        "expiry": "2026-01-17",
        "right": "call",
        "strike": "190",
        "multiplier": 100,
    }
    row.update(over)
    return row


async def test_an_option_contract_stores_and_greeks_are_rejected(client):
    book = _book(
        positions=[{"symbol": "AAPL", "quantity": "1", "side": "long", "contract": _contract()}],
        fills=[
            {
                "fill_id": "c1",
                "symbol": "AAPL",
                "side": "buy_to_open",
                "quantity": "1",
                "price": "2.50",
                "filled_at": "2026-12-16T15:00:00Z",
                "contract": _contract(),
            }
        ],
    )
    book["snapshot_id"] = "book-call"
    created = await client.post("/v1/snapshots", json=book)
    assert created.status_code == 201, created.text
    fetched = await client.get("/v1/snapshots/book-call", params={"environment": "paper"})
    assert fetched.json()["payload"]["positions"][0]["contract"]["right"] == "call"

    greeks = _book(positions=[{"symbol": "AAPL", "quantity": "1", "side": "long", "contract": _contract(delta="0.5")}])
    greeks["snapshot_id"] = "book-greeks"
    refused = await client.post("/v1/snapshots", json=greeks)
    assert refused.status_code == 422
    assert any("delta" in err for err in refused.json()["detail"]["errors"])
