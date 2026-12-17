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


class _Clock:
    """Stand-in for an adapter module's ``time`` (only monotonic is used for caching)."""

    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def monotonic(self) -> float:
        return self.now


@pytest.mark.parametrize("kind", ["timeout", "invalid"])
async def test_gap_scanner_failure_is_typed_and_negative_cached(client, monkeypatch, kind):
    from alt_agi.adapters import tradingview_screener as tv
    tv._CACHE.clear()
    clock = _Clock()
    monkeypatch.setattr(tv, "time", clock)
    calls = []

    def failing_scan(*args, **kwargs):
        calls.append(1)
        exc = TimeoutError("scanner timed out") if kind == "timeout" else de.ProviderInvalidData("bad rows")
        return de.with_errors({"available": False, "results": [], "limitations": []},
                              [de.error_from_exception("tradingview", exc, absence="gappers or movers")])
    monkeypatch.setattr(tv, "_run_scan_sync", failing_scan)
    bodies = []
    for advance in (0, 30):
        clock.now += advance
        body = (await client.get("/v1/market-data/gap-scanner")).json()
        assert body["available"] is False and body["results"] == []
        assert body["data_errors"][0]["kind"] == kind and body["data_status"] == "unavailable"
        assert "no gappers or movers" in body["data_errors"][0]["message"]
        bodies.append(body)
    assert len(calls) == 1            # one provider attempt per 45 s backoff window
    assert bodies[1]["cached_failure"] is True and bodies[1]["backoff_remaining_seconds"] == 15
    clock.now += 16                   # backoff elapsed → retried
    await client.get("/v1/market-data/gap-scanner")
    assert len(calls) == 2
    tv._CACHE.clear()


async def test_daily_bars_cache_per_symbol_with_failure_backoff(client, monkeypatch):
    from alt_agi.adapters import yahoo_finance as yf
    yf._CACHE.clear()
    clock = _Clock()
    monkeypatch.setattr(yf, "time", clock)
    calls: list[str] = []

    def fetch(symbol, days):
        calls.append(symbol)
        if symbol == "QQQ":   # persistently failing symbol
            return de.with_errors({"available": False, "symbol": symbol, "limitations": []},
                                  [de.data_error("yahoo-finance", "timeout", "t", symbol=symbol)])
        return {"available": True, "symbol": symbol, "closes": ["1"], "limitations": []}
    monkeypatch.setattr(yf, "_fetch_bars_sync", fetch)
    adapter = yf.YahooFinanceAdapter()

    first = await adapter.daily_bars(symbols=["SPY", "QQQ", "IWM"], days=10)
    assert sorted(calls) == ["IWM", "QQQ", "SPY"] and first["data_status"] == "partial"
    clock.now += 30
    second = await adapter.daily_bars(symbols=["SPY", "QQQ", "IWM"], days=10)
    assert len(calls) == 3                                  # nothing refetched inside the window
    assert second["data_status"] == "partial"               # cached failure never looks like success
    assert second["symbols"]["QQQ"]["cached_failure"] is True
    assert second["symbols"]["QQQ"]["data_errors"][0]["kind"] == "timeout"
    assert second["symbols"]["SPY"]["available"] is True and second["cache_age_seconds"] == 30
    clock.now += 20                                         # 50 s: QQQ backoff over, SPY/IWM still fresh
    await adapter.daily_bars(symbols=["SPY", "QQQ", "IWM"], days=10)
    assert calls[3:] == ["QQQ"]
    yf._CACHE.clear()


async def test_regime_polling_one_provider_attempt_per_backoff_window(client, monkeypatch):
    """Pipeline regime polls (every 30 s) must not hit a failing Yahoo more than once per window."""
    from alt_agi.adapters import yahoo_finance as yf
    yf._CACHE.clear()
    clock = _Clock()
    monkeypatch.setattr(yf, "time", clock)
    calls: list[str] = []

    class YFRateLimitError(Exception):
        pass

    def limited(symbol, days):
        calls.append(symbol)
        raise YFRateLimitError("Too Many Requests. Rate limited.")
    monkeypatch.setattr(yf, "_fetch_bars_sync", limited)
    for _ in range(10):                                     # 10 polls, 30 s apart = 270 s < 300 s
        body = (await client.get("/v1/market-data/regime-inputs", params={"days": "10"})).json()
        assert body["spy_available"] is False and body["data_status"] != "ok"
        assert {e["kind"] for e in body["data_errors"]} == {"rate_limited"}
        clock.now += 30
    assert sorted(calls) == ["QQQ", "SPY", "^VIX"]          # one attempt per symbol
    clock.now += 31                                         # 301 s: rate-limit backoff over
    await client.get("/v1/market-data/regime-inputs", params={"days": "10"})
    assert len(calls) == 6
    yf._CACHE.clear()


async def test_tickertrace_negative_cache_honours_retry_after(client, monkeypatch):
    import httpx

    from alt_agi.adapters import tickertrace as tt
    tt._CACHE.clear()
    clock = _Clock()
    monkeypatch.setattr(tt, "time", clock)
    hits: list[int] = []
    status = {"code": 429}

    def handler(request):
        hits.append(1)
        if status["code"] == 429:
            return httpx.Response(429, headers={"Retry-After": "120"})
        return httpx.Response(503)
    real = httpx.AsyncClient
    monkeypatch.setattr(tt.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    r1 = await tt._get("/etf/flows", {"ticker": "SPY"})
    assert r1["data_errors"][0]["kind"] == "rate_limited"
    assert r1["data_errors"][0]["retry_after_seconds"] == 120.0
    clock.now += 100
    r2 = await tt._get("/etf/flows", {"ticker": "SPY"})
    assert len(hits) == 1 and r2["cached_failure"] is True and r2["available"] is False
    assert r2["data_status"] == "unavailable" and r2["backoff_remaining_seconds"] == 20
    clock.now += 21
    status["code"] = 503
    r3 = await tt._get("/etf/flows", {"ticker": "SPY"})
    assert len(hits) == 2 and r3["data_errors"][0]["kind"] == "unavailable"
    clock.now += 44                                         # retryable failure: 45 s window
    await tt._get("/etf/flows", {"ticker": "SPY"})
    assert len(hits) == 2
    clock.now += 2
    await tt._get("/etf/flows", {"ticker": "SPY"})
    assert len(hits) == 3
    tt._CACHE.clear()


async def test_regime_inputs_endpoint_passes_before(client, monkeypatch):
    from datetime import date

    from alt_agi.adapters import yahoo_finance as yf
    yf._CACHE.clear()
    seen = []

    def fetch(symbol, days, before=None):
        seen.append((symbol, before))
        return {"available": True, "symbol": symbol, "closes": ["1"], "returns": [],
                "latest_close": "1", "latest_date": "2026-12-15", "limitations": []}
    monkeypatch.setattr(yf, "_fetch_bars_sync", fetch)
    body = (await client.get("/v1/market-data/regime-inputs",
                             params={"days": "10", "before": "2026-12-16"})).json()
    assert body["spy_latest_date"] == "2026-12-15"
    assert {b for _, b in seen} == {date(2026, 12, 16)}
    yf._CACHE.clear()
