"""Typed data errors: provider failures are reported as unavailability, never as an
empty result that reads like "no news / no filings / no movers"."""
from __future__ import annotations

import asyncio
import json
from unittest.mock import patch

import httpx
import pytest

from alt_agi.adapters import data_errors as de
from alt_agi.adapters import marketaux as mx
from alt_agi.adapters import sec_edgar as sec_edgar_mod
from alt_agi.adapters.sec_edgar import SecEdgarAdapter


def test_data_error_shape_and_disclaimer():
    e = de.data_error("marketaux", "timeout", "read timed out", absence="news articles")
    assert e["provider"] == "marketaux" and e["kind"] == "timeout" and e["retryable"] is True
    assert "NOT a fact about the market" in e["message"] and "no news articles" in e["message"]
    assert de.data_error("x", "invalid", "bad")["retryable"] is False
    with pytest.raises(ValueError):
        de.data_error("x", "down", "m")       # kinds are a closed set


@pytest.mark.parametrize("exc,kind", [
    (httpx.ReadTimeout("t"), "timeout"),
    (asyncio.TimeoutError(), "timeout"),
    (de.ProviderRateLimited("429"), "rate_limited"),
    (httpx.HTTPStatusError("x", request=httpx.Request("GET", "http://x"),
                           response=httpx.Response(429)), "rate_limited"),
    (de.ProviderInvalidData("no list"), "invalid"),
    (json.JSONDecodeError("x", "doc", 0), "invalid"),
    (httpx.ConnectError("refused"), "unavailable"),
    (RuntimeError("server error 503"), "unavailable"),
])
def test_classify_exception(exc, kind):
    assert de.classify_exception(exc) == kind


def test_finalize_and_is_unavailable():
    ok = de.finalize({"available": True, "articles": []})
    assert ok["data_errors"] == [] and ok["data_status"] == "ok" and not de.is_unavailable(ok)
    nested = de.finalize({"symbols": {"SPY": {"available": True},
                                      "QQQ": {"available": False, "data_errors": [
                                          de.data_error("yahoo-finance", "timeout", "t")]}}},
                         nested_key="symbols")
    assert nested["data_status"] == "partial" and nested["data_errors"][0]["symbol"] == "QQQ"
    assert de.is_unavailable({"available": False}) and de.is_unavailable(None)


# ── Marketaux ────────────────────────────────────────────────────────────────

def _mock_client(monkeypatch, handler):
    real = httpx.Client
    monkeypatch.setattr(mx.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    mx._CACHE.clear()


@pytest.mark.parametrize("handler,kind", [
    (lambda req: httpx.Response(429), "rate_limited"),
    (lambda req: (_ for _ in ()).throw(httpx.ReadTimeout("slow", request=req)), "timeout"),
    (lambda req: httpx.Response(200, text="<html>not json</html>"), "invalid"),
    (lambda req: httpx.Response(200, json={"data": "nope"}), "invalid"),
    (lambda req: httpx.Response(503), "unavailable"),
])
def test_marketaux_failures_are_typed_not_empty_news(monkeypatch, handler, kind):
    _mock_client(monkeypatch, handler)
    res = mx.MarketauxAdapter(api_token="tok").news_for_symbols_sync(["NVDA"])
    assert res["available"] is False and res["articles"] == []
    assert [e["kind"] for e in res["data_errors"]] == [kind]
    assert res["data_status"] == "unavailable"
    assert any("NOT a fact about the market" in lim for lim in res["limitations"])
    assert de.is_unavailable(res)
    assert mx._CACHE == {}                     # a failure is never cached as "no news"


def test_marketaux_real_empty_result_is_ok_not_an_error(monkeypatch):
    _mock_client(monkeypatch, lambda req: httpx.Response(200, json={"data": []}))
    res = mx.MarketauxAdapter(api_token="tok").news_for_symbols_sync(["NVDA"])
    assert res["available"] is True and res["articles"] == [] and not res.get("data_errors")


def test_marketaux_not_configured_is_flagged_as_such():
    res = mx.MarketauxAdapter(api_token="").news_for_symbols_sync(["NVDA"])
    err = res["data_errors"][0]
    assert err["kind"] == "unavailable" and err["reason"] == "not_configured" and err["retryable"] is False


# ── SEC EDGAR ────────────────────────────────────────────────────────────────

def test_edgar_fetch_failure_is_not_an_empty_filing_list():
    edgar = SecEdgarAdapter()

    async def rate_limited(url, params=None):
        raise de.ProviderRateLimited("EDGAR rate-limited")
    with patch.object(edgar, "_get", side_effect=rate_limited):
        filings, err = asyncio.run(edgar.fetch_filings("1045810"))
    assert filings == [] and err["kind"] == "rate_limited" and err["provider"] == "sec-edgar"

    async def malformed(url, params=None):
        return {"filings": {"recent": "garbage"}}
    with patch.object(edgar, "_get", side_effect=malformed):
        filings, err = asyncio.run(edgar.fetch_filings("1045810"))
    assert err["kind"] == "invalid"

    async def good(url, params=None):
        return {"filings": {"recent": {"form": ["4", "8-K"], "filingDate": ["2026-12-14", "2026-12-15"],
                                       "accessionNumber": ["a", "b"]}}}
    with patch.object(edgar, "_get", side_effect=good):
        filings, err = asyncio.run(edgar.fetch_filings("1045810", forms=["8-K"]))
    assert err is None and [f["accession_no"] for f in filings] == ["b"]


def test_edgar_cik_lookup_failure_differs_from_not_found():
    edgar = SecEdgarAdapter()
    sec_edgar_mod.edgar_state().cik_cache.clear()

    async def down(url, params=None):
        raise httpx.ConnectError("refused")
    with patch.object(edgar, "_get", side_effect=down):
        cik, err = asyncio.run(edgar.lookup_cik("ZZZZ"))
    assert cik is None and err["kind"] == "unavailable"

    async def tickers(url, params=None):
        return {"0": {"ticker": "NVDA", "cik_str": 1045810}}
    with patch.object(edgar, "_get", side_effect=tickers):
        assert asyncio.run(edgar.lookup_cik("ZZZZ")) == (None, None)       # a real answer
        assert asyncio.run(edgar.lookup_cik("NVDA")) == ("0001045810", None)


# ── public_http fetch kinds ──────────────────────────────────────────────────

@pytest.mark.parametrize("behaviour,kind", [
    (httpx.Response(429), "rate_limited"),
    (httpx.Response(500), "unavailable"),
    (httpx.ConnectTimeout("t"), "timeout"),
])
def test_public_http_fetch_error_kinds(monkeypatch, behaviour, kind):
    from alt_agi.adapters import public_http

    def fake_get(url, **kw):
        if isinstance(behaviour, Exception):
            raise behaviour
        return behaviour
    monkeypatch.setattr(public_http.httpx, "get", fake_get)
    res = public_http.fetch("fed_calendar", "https://example.invalid/x")
    assert not res.ok and res.error_kind == kind
    assert res.data_error("fed_calendar")["kind"] == kind


def test_econ_calendar_failures_carry_data_errors(monkeypatch):
    from alt_agi.adapters import econ_calendar, public_http
    econ_calendar._CACHE.clear()
    monkeypatch.setattr(public_http.httpx, "get", lambda url, **kw: httpx.Response(503))
    monkeypatch.setattr(econ_calendar, "fetch",
                        lambda provider, url, headers=None: public_http.fetch(provider, url, headers=headers))
    fed = econ_calendar.fetch_fed()
    assert fed["available"] is False and fed["events"] == []
    assert {e["kind"] for e in fed["data_errors"]} == {"unavailable"}
    assert all("NOT a fact about the market" in e["message"] for e in fed["data_errors"])
    econ_calendar._CACHE.clear()


# ── pipeline: unavailable is a limitation, never a signal ────────────────────

def _research(news_result, filings_resp):
    from alt_agi.pipeline.deterministic import DeterministicSkillRunner
    runner = DeterministicSkillRunner(
        base_url="http://unused", token="t",
        strategy_context={"strategy_id": "ALT-ORB-01", "environment": "paper",
                          "source_type": "PUBLIC_OBSERVATION", "installation_id": "x",
                          "session_date": "2026-12-16"},
        session_date="2026-12-16", timeout=1.0)

    def fake_get(path, params=None):
        if path == "/v1/intelligence":
            return {"items": []}
        if path == "/v1/market-data/sec-filings":
            return filings_resp
        raise AssertionError(path)
    with patch.object(runner, "_get", side_effect=fake_get), \
         patch.object(runner, "_post", side_effect=lambda p, b: b) as post, \
         patch("alt_agi.adapters.marketaux.MarketauxAdapter.news_for_symbols_sync", return_value=news_result):
        runner.run_catalyst_research(["NVDA"])
    record = post.call_args[0][1]
    return record["typed_output"]["catalysts"][0], record["limitations"]


EDGAR_EMPTY = {"available": True, "filings": [], "data_errors": []}


def test_news_provider_down_is_not_no_news():
    news = mx._failed("MARKETAUX_UNAVAILABLE: timeout",
                      de.data_error("marketaux", "timeout", "read timed out", absence="news articles"))
    cat, lims = _research(news, EDGAR_EMPTY)
    assert cat["status"] == "UNKNOWN"                    # not NONE_FOUND
    assert "data gap" in cat["factual_summary"]
    assert any("NOT a fact about the market" in lim for lim in lims)


def test_edgar_down_is_not_no_filings():
    edgar_down = de.with_errors({"available": False, "filings": [], "limitations": []},
                                [de.data_error("sec-edgar", "rate_limited", "429", absence="filings")])
    ok_news = {"available": True, "articles": [], "limitations": []}
    cat, lims = _research(ok_news, edgar_down)
    assert cat["status"] == "UNKNOWN"
    assert any(lim.startswith("NVDA: sec-edgar rate_limited") for lim in lims)


def test_all_sources_answered_and_empty_is_none_found():
    ok_news = {"available": True, "articles": [], "limitations": []}
    cat, _ = _research(ok_news, EDGAR_EMPTY)
    assert cat["status"] == "NONE_FOUND"
    # an unconfigured news provider is reported as "not assessed", not as a failure
    cat, _ = _research(mx._not_configured(), EDGAR_EMPTY)
    assert cat["status"] == "NONE_FOUND" and "news not assessed" in cat["factual_summary"]


# ── negative caching ─────────────────────────────────────────────────────────

def test_failure_backoff_windows_and_retry_after():
    ok = {"available": True, "data_errors": []}
    assert de.failure_backoff(ok) is None
    timeout = de.with_errors({"available": False}, [de.data_error("p", "timeout", "t")])
    assert de.failure_backoff(timeout) == 45.0
    limited = de.with_errors({"available": False}, [de.data_error("p", "rate_limited", "q")])
    assert de.failure_backoff(limited) == 300.0
    req = httpx.Request("GET", "http://x")
    exc = httpx.HTTPStatusError("429", request=req,
                                response=httpx.Response(429, headers={"Retry-After": "90"}, request=req))
    err = de.error_from_exception("p", exc)
    assert err["kind"] == "rate_limited" and err["retry_after_seconds"] == 90.0
    assert de.failure_backoff(de.with_errors({"available": False}, [err])) == 90.0
    assert de.error_from_exception("p", de.ProviderRateLimited("q", retry_after=7))["retry_after_seconds"] == 7.0
    assert de.parse_retry_after("garbage") is None and de.parse_retry_after("999999") == 3600.0


def test_cache_get_keeps_failure_typed_and_expires():
    cache: dict = {}
    fail = de.with_errors({"available": False, "articles": []}, [de.data_error("p", "timeout", "t")])
    de.cache_put(cache, "k", 100.0, fail, 300.0)
    hit = de.cache_get(cache, "k", 130.0, 300.0)
    assert hit["data_status"] == "unavailable" and hit["data_errors"] == fail["data_errors"]
    assert hit["cached_failure"] is True and hit["backoff_remaining_seconds"] == 15
    assert de.cache_get(cache, "k", 145.0, 300.0) is None          # 45 s window over
    de.cache_put(cache, "ok", 100.0, {"available": True, "articles": []}, 300.0)
    assert "cached_failure" not in de.cache_get(cache, "ok", 399.0, 300.0)
    cache["legacy"] = (100.0, {"available": True})                  # two-tuple entries still work
    assert de.cache_get(cache, "legacy", 200.0, 300.0)["cache_age_seconds"] == 100
