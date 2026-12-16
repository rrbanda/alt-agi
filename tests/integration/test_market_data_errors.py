"""/v1/market-data/* report provider failures as typed data errors (additive fields;
existing keys unchanged). No live network: adapters are patched."""
from __future__ import annotations

import asyncio

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from alt_agi.adapters import data_errors as de
from alt_agi.api import market_data
from alt_agi.main import app
from alt_agi.storage.duckdb_database import DuckDatabase, set_duck


@pytest_asyncio.fixture
async def client():
    db = DuckDatabase(":memory:")
    await asyncio.get_event_loop().run_in_executor(None, db.connect)
    set_duck(db)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    db.close()


async def test_sec_filings_lookup_failure_is_not_cik_not_found(client, monkeypatch):
    async def lookup(symbol):
        return None, de.data_error("sec-edgar", "timeout", "read timed out", absence="filings")
    monkeypatch.setattr(market_data._edgar, "lookup_cik", lookup)
    body = (await client.get("/v1/market-data/sec-filings", params={"symbol": "NVDA"})).json()
    assert body["available"] is False and body["filings"] == []
    assert body["data_status"] == "unavailable"
    assert body["data_errors"][0]["kind"] == "timeout" and body["data_errors"][0]["retryable"] is True
    assert not any("CIK_NOT_FOUND" in lim for lim in body["limitations"])
    assert any("NOT a fact about the market" in lim for lim in body["limitations"])


async def test_sec_filings_fetch_failure_and_success(client, monkeypatch):
    async def lookup(symbol):
        return "0001045810", None

    async def failing(cik, forms=None, max_results=10):
        return [], de.data_error("sec-edgar", "rate_limited", "HTTP 429", absence="filings")
    monkeypatch.setattr(market_data._edgar, "lookup_cik", lookup)
    monkeypatch.setattr(market_data._edgar, "fetch_filings", failing)
    body = (await client.get("/v1/market-data/sec-filings", params={"symbol": "NVDA"})).json()
    assert body["available"] is False and body["data_errors"][0]["kind"] == "rate_limited"

    async def ok(cik, forms=None, max_results=10):
        return [], None
    monkeypatch.setattr(market_data._edgar, "fetch_filings", ok)
    body = (await client.get("/v1/market-data/sec-filings", params={"symbol": "NVDA"})).json()
    # a genuine empty answer: available, no errors — "no filings" is now a real observation
    assert body["available"] is True and body["data_errors"] == [] and body["data_status"] == "ok"
    assert set(body) >= {"symbol", "cik", "filings", "limitations", "source_type"}


async def test_news_and_gap_scanner_carry_data_status(client, monkeypatch):
    body = (await client.get("/v1/market-data/news", params={"symbols": "NVDA"})).json()
    # test env has no Marketaux token: explicit not_configured, not an empty news day
    assert body["data_status"] == "unavailable"
    assert body["data_errors"][0]["reason"] == "not_configured"

    async def ok_news(symbols, max_articles=10):
        return {"available": True, "stale": False, "articles": [], "limitations": []}
    monkeypatch.setattr(market_data._marketaux, "news_for_symbols", ok_news)
    body = (await client.get("/v1/market-data/news", params={"symbols": "NVDA"})).json()
    assert body["data_status"] == "ok" and body["data_errors"] == []


@pytest.mark.parametrize("kind", ["timeout", "invalid"])
async def test_gap_scanner_failure_is_typed_and_not_cached(client, monkeypatch, kind):
    from alt_agi.adapters import tradingview_screener as tv
    tv._CACHE.clear()
    calls = []

    def failing_scan(*args, **kwargs):
        calls.append(1)
        exc = TimeoutError("scanner timed out") if kind == "timeout" else de.ProviderInvalidData("bad rows")
        return de.with_errors({"available": False, "results": [], "limitations": []},
                              [de.error_from_exception("tradingview", exc, absence="gappers or movers")])
    monkeypatch.setattr(tv, "_run_scan_sync", failing_scan)
    for _ in range(2):
        body = (await client.get("/v1/market-data/gap-scanner")).json()
        assert body["available"] is False and body["results"] == []
        assert body["data_errors"][0]["kind"] == kind and body["data_status"] == "unavailable"
        assert "no gappers or movers" in body["data_errors"][0]["message"]
    assert len(calls) == 2            # failure not served from cache
    tv._CACHE.clear()
