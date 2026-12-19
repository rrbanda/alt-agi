"""Yahoo headline RSS fallback — parsing, the relevance filter, safety, bounded latency."""

from __future__ import annotations

import asyncio
import time

import pytest

from alt_agi.adapters import yahoo_news as yn


def _rss(*items: tuple[str, str, str]) -> str:
    body = "".join(
        f"<item><title>{t}</title><description>{d}</description><link>https://x.test/{i}</link>"
        f"<guid>g{i}</guid><pubDate>{p}</pubDate></item>"
        for i, (t, d, p) in enumerate(items)
    )
    return f'<?xml version="1.0"?><rss version="2.0"><channel>{body}</channel></rss>'


NOW = "Fri, 18 Dec 2026 22:34:04 +0000"


def test_name_core_strips_legal_forms_and_refuses_generic_names():
    assert yn.name_core("Tesla, Inc.") == "tesla"
    assert yn.name_core("PALANTIR TECHNOLOGIES INC.") == "palantir technologies"
    assert yn.name_core("Ford Motor Co") == "ford motor"
    assert yn.name_core("American Inc") is None  # one generic word identifies nothing
    assert yn.name_core(None) is None


@pytest.mark.parametrize(
    ("text", "symbol", "name", "expected"),
    [
        ("TSLA Recovers Bulk Of Losses This Week", "TSLA", "Tesla, Inc.", "ticker"),
        ("Palantir Stock (PLTR) Could Reach a new high", "PLTR", None, "ticker"),
        ("Shares of $F jump after the report", "F", "Ford Motor Co", "ticker"),
        ("Tesla Cybercab crash is a trillion-dollar issue", "TSLA", "Tesla, Inc.", "name"),
        ("Palantir still owns the factory", "PLTR", "PALANTIR TECHNOLOGIES INC.", "name"),
        ("Does AI server demand change the bull case for Dell?", "TSLA", "Tesla, Inc.", None),
        ("F is a letter, not news about the company", "F", None, None),  # 1-letter tickers need $ / ( / exchange
        ("Stock futures slip ahead of CPI", "SPY", None, None),
    ],
)
def test_relevance_filter(text, symbol, name, expected):
    assert yn.relevance(text, symbol, name) == expected


def test_parse_rss_reads_items_and_refuses_entity_declarations():
    items = yn.parse_rss(_rss(("Tesla up", "desc", NOW)))
    assert items[0]["title"] == "Tesla up" and items[0]["published_at"].startswith("2026-12-18T22:34:04")
    with pytest.raises(ValueError, match="DOCTYPE"):
        yn.parse_rss('<?xml version="1.0"?><!DOCTYPE r [<!ENTITY a "aaaa">]><rss><channel/></rss>')


def _fake_feeds(monkeypatch, feeds: dict[str, str | None], delay: dict[str, float] | None = None):
    yn._CACHE.clear()

    def _fake(symbol: str) -> dict:
        if delay and symbol in delay:
            time.sleep(delay[symbol])
        text = feeds.get(symbol)
        if text is None:
            return {
                "available": False,
                "error": yn.data_error(yn.PROVIDER, "unavailable", "HTTP 503", absence="news articles"),
            }
        return {"available": True, "items": yn.parse_rss(text)}

    monkeypatch.setattr(yn, "_fetch_symbol", _fake)


def test_adapter_filters_irrelevant_items_and_merges_symbols(monkeypatch):
    shared = ("Tesla and Palantir lead the rally", "", NOW)
    _fake_feeds(
        monkeypatch,
        {
            "TSLA": _rss(("TSLA rallies", "", NOW), ("Dell demand outlook", "", NOW), shared),
            "PLTR": _rss(shared),
        },
    )
    out = asyncio.run(
        yn.YahooNewsAdapter().news_for_symbols(
            ["TSLA", "PLTR"], names={"TSLA": "Tesla, Inc.", "PLTR": "Palantir Technologies Inc."}
        )
    )
    assert out["available"] and out["provider"] == "yahoo-rss" and "data_errors" not in out
    titles = {a["title"]: a for a in out["articles"]}
    assert "Dell demand outlook" not in titles  # dropped: names neither symbol
    assert titles["TSLA rallies"]["relevance"] == "ticker"
    assert titles["Tesla and Palantir lead the rally"]["symbols"] == ["TSLA"]  # the same guid kept once
    assert "dropped (1)" in out["limitations"][0]


def test_provider_failure_is_a_typed_error_not_no_news(monkeypatch):
    _fake_feeds(monkeypatch, {"TSLA": None, "PLTR": _rss(("PLTR wins contract", "", NOW))})
    out = asyncio.run(yn.YahooNewsAdapter().news_for_symbols(["TSLA", "PLTR"]))
    assert out["available"] is True and out["data_status"] == "partial"
    assert out["data_errors"][0]["symbol"] == "TSLA"
    _fake_feeds(monkeypatch, {})
    out = asyncio.run(yn.YahooNewsAdapter().news_for_symbols(["TSLA"]))
    assert out["available"] is False and out["data_status"] == "unavailable"


def test_whole_call_is_bounded(monkeypatch):
    _fake_feeds(monkeypatch, {"TSLA": _rss(("TSLA up", "", NOW)), "SLOW": _rss()}, delay={"SLOW": 1.5})

    async def _timed():
        started = time.monotonic()
        result = await yn.YahooNewsAdapter().news_for_symbols(["TSLA", "SLOW"], budget_seconds=0.3)
        return result, time.monotonic() - started  # the call returns at the budget; the stray thread ends later

    out, elapsed = asyncio.run(_timed())
    assert elapsed < 1.0
    assert any(e["symbol"] == "SLOW" and e["kind"] == "timeout" for e in out["data_errors"])
    assert [a["title"] for a in out["articles"]] == ["TSLA up"]
