"""The paper import stores a book. A profile review starts only after the check exists."""

from __future__ import annotations

import asyncio
import os
from datetime import date

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

os.environ.setdefault("ALT_AGI_ENVIRONMENT", "test")
os.environ.setdefault("ALT_AGI_DB_PATH", ":memory:")
os.environ.setdefault("ALT_AGI_API_TOKEN", "")

from alt_agi.agent_tier.harness_runs import BeginRequest, NoStoredCheck, begin_harness_run  # noqa: E402
from alt_agi.config import settings  # noqa: E402
from alt_agi.main import app  # noqa: E402
from alt_agi.services.paper_book import import_paper_book  # noqa: E402
from alt_agi.storage.duckdb_database import DuckDatabase, set_duck  # noqa: E402

_ON = date(2026, 12, 18)


@pytest_asyncio.fixture
async def client():
    db = DuckDatabase(":memory:")
    await asyncio.get_event_loop().run_in_executor(None, db.connect)
    set_duck(db)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        yield http
    db.close()


async def _fetch(base_url: str, key: str, secret: str) -> tuple[dict, list, list]:
    assert base_url.startswith("https://paper-api.alpaca.markets")
    assert key and secret
    return (
        {"cash": "1000", "account_number": "PA123"},
        [{"asset_class": "us_equity", "symbol": "VTI", "qty": "10", "side": "long", "current_price": "100"}],
        [],
    )


async def test_the_import_is_paper_only_and_stores_a_marked_book(client, monkeypatch):
    monkeypatch.setattr(settings, "PAPER_ACCOUNT_STRATEGY_ID", "")
    assert (await import_paper_book(on=_ON))["status"] == "not_configured"
    monkeypatch.setattr(settings, "ALPACA_API_KEY", "paper-key")
    monkeypatch.setattr(settings, "ALPACA_API_SECRET", "paper-secret")
    monkeypatch.setattr(settings, "PAPER_ACCOUNT_STRATEGY_ID", "ALT-ORB-01")
    assert (await import_paper_book(on=_ON))["status"] == "not_configured"
    monkeypatch.setattr(settings, "ALPACA_EXPECTED_ACCOUNT_NUMBER", "PA123")
    assert (await import_paper_book(on=_ON))["status"] == "opening_range_gate"
    monkeypatch.setattr(settings, "ALPACA_BASE_URL", "https://api.alpaca.markets")
    monkeypatch.setattr(settings, "PAPER_ACCOUNT_STRATEGY_ID", "ALT-ALLOC-01")
    assert (await import_paper_book(on=_ON))["status"] == "paper_only"
    monkeypatch.setattr(settings, "ALPACA_BASE_URL", "https://paper-api.alpaca.markets")
    monkeypatch.setattr(settings, "ALPACA_EXPECTED_ACCOUNT_NUMBER", "OTHER")
    assert (await import_paper_book(on=_ON, fetch=_fetch))["status"] == "account_mismatch"
    monkeypatch.setattr(settings, "ALPACA_EXPECTED_ACCOUNT_NUMBER", "PA123")
    stored = await import_paper_book(on=_ON, fetch=_fetch)
    assert stored["status"] == "stored" and stored["created"] is True
    listed = await client.get(
        "/v1/snapshots",
        params={"snapshot_type": "EQUITY_BOOK", "strategy_id": "ALT-ALLOC-01", "environment": "paper"},
    )
    assert listed.status_code == 200
    payload = listed.json()["items"][0]["payload"]
    assert payload["positions"][0]["mark"] == "100"
    with pytest.raises(NoStoredCheck, match="no stored check"):
        await begin_harness_run("hermes", BeginRequest("rebalance-note", "2026-12-18", strategy_id="ALT-ALLOC-01"))
