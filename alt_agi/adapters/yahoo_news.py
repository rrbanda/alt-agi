"""Yahoo Finance headline RSS — free, keyless fallback news (services/news.py).

``https://feeds.finance.yahoo.com/rss/2.0/headline?s=<SYMBOL>&region=US&lang=en-US``
returns ~15-20 recent headlines (title, description, link, pubDate, guid). It is an
unofficial public feed: no entity tags, no sentiment, no SLA. Approach after the MIT
"day-trader-skill" news reader (Jakeschincariol); this is an independent implementation.

Measured behaviour that shapes this adapter:

* A multi-symbol query mixes in unrelated stories, so every symbol is requested on its own.
* Even per symbol, only ~50-90 % of items are about the company, so each item must pass a
  **relevance filter**: the ticker as a token (``$TSLA``, ``(TSLA)``, ``NASDAQ: TSLA`` or a
  bare upper-case ``TSLA`` for tickers of 3+ letters) or the registrant's name core
  ("Tesla, Inc." → ``tesla``; from SEC company_tickers.json, passed in by the caller).
  Items that pass carry ``relevance: ticker|name``; the rest are dropped and counted.
* The XML is third-party input: documents declaring a DOCTYPE or ENTITY are refused
  (no entity expansion), and only the five plain fields are read.

Result shape = the Marketaux adapter's (``available``, ``articles[]`` with ``title``,
``description``, ``published_at``, ``source``, ``url``, ``symbols``), plus ``provider``
and per-article ``relevance``. Provider trouble is a typed ``data_errors`` entry, never
"no news".
"""

from __future__ import annotations

import asyncio
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, UTC
from email.utils import parsedate_to_datetime
from typing import Any

from alt_agi.adapters import public_http
from alt_agi.adapters.data_errors import data_error, with_errors

PROVIDER = "yahoo-rss"
_URL = "https://feeds.finance.yahoo.com/rss/2.0/headline"
_ABSENCE = "news articles"
_CACHE = public_http.TTLCache(ttl=300.0, fail_ttl=60.0)
_MAX_SYMBOLS = 25
_CONCURRENCY = 6
_REQUEST_TIMEOUT = 5.0  # seconds per RSS request
DEFAULT_BUDGET_SECONDS = 8.0  # whole call: unfinished symbols are reported as timeouts
_PER_SYMBOL_MAX = 10
_UNSAFE_XML = re.compile(r"<!DOCTYPE|<!ENTITY", re.IGNORECASE)
_MIN_BARE_TICKER = 3  # a bare upper-case ticker counts only from 3 letters ("F", "AI" are words)
_MIN_FIRST_WORD = 5  # first word of a two-word name core matched alone ("Palantir")
_MIN_CORE = 3


class UnsafeXMLError(ValueError):
    def __init__(self) -> None:
        super().__init__("RSS document declares a DOCTYPE/ENTITY — refused")


# Legal-form and generic words stripped from a registrant name before matching.
_NAME_SUFFIXES = frozenset(
    {
        "inc", "incorporated", "corp", "corporation", "co", "company", "ltd", "limited", "plc",
        "llc", "lp", "sa", "nv", "ag", "se", "holdings", "holding", "group", "the", "class",
        "common", "stock", "ordinary", "shares", "adr", "de", "new",
    }
)  # fmt: skip
# A single-word name core this generic would match unrelated stories ("Target" stays: it is
# the brand; "American", "United", "First" alone do not identify a company).
_GENERIC_CORES = frozenset(
    {"american", "united", "first", "general", "national", "international", "global", "capital", "energy"}
)


def name_core(registrant: str | None) -> str | None:
    """ "Tesla, Inc." → "tesla"; "PALANTIR TECHNOLOGIES INC." → "palantir technologies";
    None when nothing distinctive is left."""
    if not registrant:
        return None
    words = [w for w in re.findall(r"[a-z0-9&]+", registrant.lower()) if w not in _NAME_SUFFIXES]
    if not words:
        return None
    core = " ".join(words[:2]) if len(words) > 1 else words[0]
    if core in _GENERIC_CORES or len(core) < _MIN_CORE:
        return None
    return core


def _name_patterns(core: str | None) -> list[re.Pattern[str]]:
    if not core:
        return []
    pats = [re.compile(r"\b" + re.escape(core) + r"\b", re.IGNORECASE)]
    first = core.split()[0]
    if " " in core and len(first) >= _MIN_FIRST_WORD and first not in _GENERIC_CORES:
        pats.append(re.compile(r"\b" + re.escape(first) + r"\b", re.IGNORECASE))  # "Palantir"
    return pats


def relevance(text: str, symbol: str, registrant: str | None) -> str | None:
    """``ticker`` / ``name`` when ``text`` is about ``symbol``, else None."""
    sym = re.escape(symbol.upper())
    if re.search(r"(\$|\(|(?:NASDAQ|NYSE|AMEX|ARCA|OTC)\s*:\s*)" + sym + r"\b", text):
        return "ticker"
    if len(symbol) >= _MIN_BARE_TICKER and re.search(r"(?<![A-Za-z$])" + sym + r"(?![A-Za-z])", text):
        return "ticker"
    if any(p.search(text) for p in _name_patterns(name_core(registrant))):
        return "name"
    return None


def parse_rss(xml_text: str) -> list[dict[str, Any]]:
    """Items of an RSS 2.0 document (title, description, url, published_at, guid).
    Raises ValueError for a document with a DOCTYPE / ENTITY declaration or bad XML."""
    if _UNSAFE_XML.search(xml_text[:4096]):
        raise UnsafeXMLError
    root = ET.fromstring(xml_text)  # DOCTYPE/ENTITY refused above: no entity expansion
    out: list[dict[str, Any]] = []
    for item in root.iter("item"):
        published = None
        raw_date = item.findtext("pubDate")
        if raw_date:
            try:
                published = parsedate_to_datetime(raw_date).astimezone(UTC).isoformat()
            except (TypeError, ValueError):
                published = None
        out.append(
            {
                "title": (item.findtext("title") or "").strip(),
                "description": (item.findtext("description") or "").strip(),
                "url": (item.findtext("link") or "").strip(),
                "published_at": published,
                "guid": (item.findtext("guid") or item.findtext("link") or "").strip(),
            }
        )
    return out


def _fetch_symbol(symbol: str) -> dict[str, Any]:
    """One symbol's raw items (cached), or an ``available: False`` result with the error."""

    def _load() -> dict[str, Any]:
        res = public_http.fetch(
            PROVIDER,
            _URL,
            params={"s": symbol, "region": "US", "lang": "en-US"},
            headers={"Accept": "application/rss+xml, application/xml"},
            timeout=_REQUEST_TIMEOUT,
        )
        if not res.ok:
            return {"available": False, "error": res.data_error(PROVIDER, absence=_ABSENCE)}
        try:
            return {"available": True, "items": parse_rss(res.text)}
        except (ValueError, ET.ParseError) as exc:
            return {
                "available": False,
                "error": data_error(PROVIDER, "invalid", f"unparseable RSS: {str(exc)[:120]}", absence=_ABSENCE),
            }

    return _CACHE.get_or_load(f"rss:{symbol}", _load)


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


class YahooNewsAdapter:
    """Per-symbol Yahoo headline RSS with a relevance filter."""

    async def news_for_symbols(
        self,
        symbols: list[str],
        *,
        names: dict[str, str | None] | None = None,
        max_articles: int = 10,
        published_after: datetime | None = None,
        budget_seconds: float = DEFAULT_BUDGET_SECONDS,
    ) -> dict[str, Any]:
        """Bounded: every request has a 5 s timeout and the whole call ``budget_seconds`` (8 s)
        (symbols not answered by then are reported as timeouts, never as "no news")."""
        syms = list(dict.fromkeys(s.upper() for s in symbols if s))[:_MAX_SYMBOLS]
        results = await _gather(syms, budget_seconds)
        found = _collect(results, {k.upper(): v for k, v in (names or {}).items()}, published_after)
        articles = sorted(found.articles.values(), key=lambda a: a["published_at"] or "", reverse=True)
        limitations = [
            "YAHOO_RSS: unofficial headline feed — headlines only, no entity tags or sentiment; "
            f"items not naming the symbol or company were dropped ({found.dropped})"
        ]
        if len(symbols) > _MAX_SYMBOLS:
            limitations.append(f"YAHOO_RSS_SYMBOL_CAP: only the first {_MAX_SYMBOLS} symbols were queried")
        resp = {
            "available": found.answered > 0,
            "stale": False,
            "provider": PROVIDER,
            "articles": articles[:max_articles],
            "limitations": limitations,
            "symbols_answered": found.answered,
            "symbols_queried": len(syms),
        }
        return with_errors(resp, found.errors) if found.errors else resp


async def _gather(syms: list[str], budget_seconds: float) -> list[tuple[str, dict[str, Any]]]:
    """Each symbol's raw result; those not finished within the budget become timeouts."""
    sem = asyncio.Semaphore(_CONCURRENCY)

    async def _one(sym: str) -> dict[str, Any]:
        async with sem:
            return await asyncio.to_thread(_fetch_symbol, sym)

    tasks = {sym: asyncio.ensure_future(_one(sym)) for sym in syms}
    if tasks:
        await asyncio.wait(tasks.values(), timeout=budget_seconds)
    out: list[tuple[str, dict[str, Any]]] = []
    for sym, task in tasks.items():
        if task.done() and not task.cancelled() and task.exception() is None:
            out.append((sym, task.result()))
            continue
        task.cancel()
        err = data_error(PROVIDER, "timeout", f"no answer within {budget_seconds:.0f}s", absence=_ABSENCE)
        out.append((sym, {"available": False, "error": err}))
    return out


@dataclass
class _Found:
    articles: dict[str, dict[str, Any]] = field(default_factory=dict)  # by guid / url / title
    errors: list[dict[str, Any]] = field(default_factory=list)
    dropped: int = 0
    answered: int = 0


def _collect(
    results: list[tuple[str, dict[str, Any]]], names: dict[str, str | None], published_after: datetime | None
) -> _Found:
    """Relevant items per symbol (≤ _PER_SYMBOL_MAX each), merged across symbols by guid."""
    found = _Found()
    for sym, res in results:
        if not res.get("available"):
            if res.get("error"):
                found.errors.append({**res["error"], "symbol": sym})
            continue
        found.answered += 1
        kept = 0
        for item in res["items"]:
            if not _in_window(item, published_after):
                continue
            rel = relevance(f"{item['title']} {item['description']}", sym, names.get(sym))
            if rel is None:
                found.dropped += 1
            elif kept < _PER_SYMBOL_MAX:
                kept += 1
                _add_article(found, item, sym, rel)
    return found


def _in_window(item: dict[str, Any], published_after: datetime | None) -> bool:
    if published_after is None:
        return True
    when = _parse_time(item["published_at"])
    return when is not None and when >= published_after


def _add_article(found: _Found, item: dict[str, Any], sym: str, rel: str) -> None:
    key = item["guid"] or item["url"] or item["title"]
    art = found.articles.setdefault(
        key,
        {
            "title": item["title"],
            "description": item["description"],
            "published_at": item["published_at"],
            "source": "Yahoo Finance",
            "url": item["url"],
            "symbols": [],
            "relevance": rel,
            "provider": PROVIDER,
        },
    )
    if sym not in art["symbols"]:
        art["symbols"].append(sym)
