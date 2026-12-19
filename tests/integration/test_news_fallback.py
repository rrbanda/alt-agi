"""News fallback end to end: GET /v1/market-data/news provider routing, and catalyst research
recording Yahoo-derived catalysts as news_shadow_* features without touching the decision."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from unittest.mock import patch

import httpx
import pytest

from alt_agi.adapters import marketaux as mx
from alt_agi.adapters import yahoo_news as yn
from alt_agi.adapters.data_errors import data_error
from alt_agi.config import settings
from alt_agi.main import app
from alt_agi.pipeline.deterministic import DeterministicSkillRunner
from alt_agi.services.news import symbol_news

NOW = "Wed, 16 Dec 2026 12:05:00 +0000"


def _rss(*titles: str, pub: str = NOW) -> str:
    items = "".join(
        f"<item><title>{t}</title><description></description><link>https://x.test/{i}</link>"
        f"<guid>g{t}</guid><pubDate>{pub}</pubDate></item>"
        for i, t in enumerate(titles)
    )
    return f'<?xml version="1.0"?><rss version="2.0"><channel>{items}</channel></rss>'


@pytest.fixture
def feeds(monkeypatch):
    """Fake per-symbol Yahoo feeds (no network); SEC names off (ticker-only matching)."""
    store: dict[str, str | None] = {}
    yn._CACHE.clear()

    def _fake(symbol):
        text = store.get(symbol)
        if text is None:
            err = yn.data_error(yn.PROVIDER, "unavailable", "HTTP 503", absence="news articles")
            return {"available": False, "error": err}
        return {"available": True, "items": yn.parse_rss(text)}

    async def _no_name(self, symbol):
        return None

    monkeypatch.setattr(yn, "_fetch_symbol", _fake)
    monkeypatch.setattr("alt_agi.adapters.sec_edgar.SecEdgarAdapter.company_name", _no_name)
    monkeypatch.setattr(settings, "NEWS_FALLBACK_ENABLED", True)
    return store


async def _news(params: str) -> dict:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get(f"/v1/market-data/news?{params}")
        assert r.status_code == 200, r.text
        return r.json()


async def test_unconfigured_marketaux_falls_back_to_yahoo_without_an_error(feeds, monkeypatch):
    monkeypatch.setattr(settings, "MARKETAUX_API_TOKEN", type(settings.MARKETAUX_API_TOKEN)(""))
    feeds["NVDA"] = _rss("NVDA raises guidance", "Dell demand outlook")
    out = await _news("symbols=NVDA")
    assert out["provider"] == "yahoo-rss" and out["data_status"] == "ok" and out["data_errors"] == []
    assert [a["title"] for a in out["articles"]] == ["NVDA raises guidance"]
    assert out["limitations"][0].startswith("NEWS_FALLBACK: Marketaux not configured")


async def test_failed_marketaux_falls_back_and_is_partial(feeds, monkeypatch):
    failed = mx._failed("x", data_error("marketaux", "timeout", "read timed out", absence="news articles"))

    async def _mx(self, symbols, **kw):
        return failed

    monkeypatch.setattr(mx.MarketauxAdapter, "news_for_symbols", _mx)
    feeds["NVDA"] = _rss("NVDA raises guidance")
    out = await _news("symbols=NVDA")
    assert out["provider"] == "yahoo-rss" and out["data_status"] == "partial"
    assert out["data_errors"][0]["provider"] == "marketaux"


async def test_marketaux_answers_first_and_provider_can_be_pinned(feeds, monkeypatch):
    async def _mx(self, symbols, **kw):
        return {"available": True, "articles": [{"title": "licensed", "symbols": ["NVDA"]}], "limitations": []}

    monkeypatch.setattr(mx.MarketauxAdapter, "news_for_symbols", _mx)
    feeds["NVDA"] = _rss("NVDA raises guidance")
    assert (await _news("symbols=NVDA"))["provider"] == "marketaux"
    assert (await _news("symbols=NVDA&provider=yahoo"))["provider"] == "yahoo-rss"


async def test_both_down_is_unavailable_with_both_errors(feeds, monkeypatch):
    monkeypatch.setattr(settings, "MARKETAUX_API_TOKEN", type(settings.MARKETAUX_API_TOKEN)(""))
    out = await _news("symbols=NVDA")
    assert out["data_status"] == "unavailable" and out["articles"] == []
    assert {e["provider"] for e in out["data_errors"]} == {"marketaux", "yahoo-rss"}


async def test_fallback_switch_off_keeps_marketaux_only(feeds, monkeypatch):
    monkeypatch.setattr(settings, "NEWS_FALLBACK_ENABLED", False)
    monkeypatch.setattr(settings, "MARKETAUX_API_TOKEN", type(settings.MARKETAUX_API_TOKEN)(""))
    feeds["NVDA"] = _rss("NVDA raises guidance")
    out = await _news("symbols=NVDA")
    assert out["provider"] == "marketaux" and out["data_status"] == "unavailable"


# ── catalyst research: shadow only ───────────────────────────────────────────

RUN_CLOCK = datetime(2026, 12, 16, 13, 40, tzinfo=UTC)  # 08:40 ET, the run's "now"


def _catalyst_record(feeds, monkeypatch, feed_xml: str) -> dict:
    """Run catalyst research for NVDA (no 8-K, Marketaux off) with ``feed_xml`` as its
    Yahoo feed; the pipeline's REST call is served by the real news service."""
    monkeypatch.setattr(settings, "MARKETAUX_API_TOKEN", type(settings.MARKETAUX_API_TOKEN)(""))
    feeds["NVDA"] = feed_xml
    runner = DeterministicSkillRunner(
        base_url="http://unused",
        token="t",
        strategy_context={
            "strategy_id": "ALT-ORB-01",
            "environment": "paper",
            "source_type": "PUBLIC_OBSERVATION",
            "installation_id": "x",
            "session_date": "2026-12-16",
        },
        session_date="2026-12-16",
        timeout=1.0,
    )

    def fake_get(path, params=None):
        if path == "/v1/intelligence":
            return {"items": []}
        if path == "/v1/market-data/sec-filings":
            return {"available": True, "filings": [], "data_errors": []}
        if path == "/v1/market-data/news":
            assert params["provider"] == "yahoo"
            return asyncio.run(symbol_news(params["symbols"].split(","), provider="yahoo", max_articles=50))
        raise AssertionError(path)

    with (
        patch.object(runner, "_get", side_effect=fake_get),
        patch.object(runner, "_post", side_effect=lambda p, b: b) as post,
        patch.object(runner, "now", return_value=RUN_CLOCK),
    ):
        runner.run_catalyst_research(["NVDA"])
    return post.call_args[0][1]


def test_shadow_news_never_changes_the_decision(feeds, monkeypatch):
    record = _catalyst_record(feeds, monkeypatch, _rss("NVDA beats estimates and raises guidance"))
    item = record["typed_output"]["catalysts"][0]
    # the decision: EDGAR only (no Marketaux) → NONE_FOUND, as before
    assert item["status"] == "NONE_FOUND" and item["catalyst_type"] == "NONE"
    # the shadow: the fallback headline would have changed the classification
    assert item["news_shadow_provider"] == "yahoo-rss" and item["news_shadow_articles"] == 1
    assert item["news_shadow_catalyst_type"] != "NONE" and item["news_shadow_differs"] is True
    assert item["news_shadow_headlines"] == ["NVDA beats estimates and raises guidance"]
    assert record["metrics"]["news_shadow_annotated"] == 1 and record["metrics"]["news_shadow_differs"] == 1
    assert any(lim.startswith("NEWS_SHADOW:") for lim in record["limitations"])


def test_shadow_news_ignores_articles_published_after_the_run(feeds, monkeypatch):
    later = _rss("NVDA beats estimates and raises guidance", pub="Wed, 16 Dec 2026 15:00:00 +0000")
    item = _catalyst_record(feeds, monkeypatch, later)["typed_output"]["catalysts"][0]
    assert item["news_shadow_articles"] == 0 and item["news_shadow_differs"] is False  # no look-ahead


def test_shadow_off_when_the_fallback_is_disabled(feeds, monkeypatch):
    monkeypatch.setattr(settings, "NEWS_FALLBACK_ENABLED", False)
    item = _catalyst_record(feeds, monkeypatch, _rss("NVDA beats estimates"))["typed_output"]["catalysts"][0]
    assert "news_shadow_provider" not in item
