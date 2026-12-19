"""Symbol news with provider fallback (GET /v1/market-data/news, the pipeline's shadow news).

Providers, in order (``provider=auto``):

1. **Marketaux** — licensed API with entity tagging and relevance scores; used when
   ``MARKETAUX_API_TOKEN`` is configured and it answers.
2. **Yahoo headline RSS** (``adapters/yahoo_news.py``) — free and keyless, headlines only,
   relevance-filtered per symbol. Used when Marketaux is not configured or fails, unless
   ``ALT_AGI_NEWS_FALLBACK_ENABLED=false``.

``provider=marketaux`` / ``provider=yahoo`` ask for one provider only. A Marketaux that is
simply not configured is not reported as an error when the fallback answers; a Marketaux
that failed (timeout, rate limit, bad payload) stays in ``data_errors`` and the result is
``partial``. The answering provider is in ``provider``; every article carries its own.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any, Literal

from alt_agi.adapters.data_errors import finalize, with_errors
from alt_agi.adapters.sec_edgar import SecEdgarAdapter
from alt_agi.adapters.yahoo_news import YahooNewsAdapter
from alt_agi.config import settings
from alt_agi.services import market_data as md_svc

NewsProvider = Literal["auto", "marketaux", "yahoo"]


def _not_configured_only(resp: dict[str, Any]) -> bool:
    errors = resp.get("data_errors") or []
    return bool(errors) and all(e.get("reason") == "not_configured" for e in errors)


_NAMES_BUDGET_SECONDS = 4.0


async def _company_names(symbols: list[str]) -> dict[str, str | None]:
    """Registrant names for the relevance filter, within 4 s; a symbol EDGAR cannot name in
    time keeps None (ticker-only matching — stricter, never looser)."""
    if not symbols:
        return {}
    edgar = SecEdgarAdapter()

    async def _all() -> list[Any]:
        first = await edgar.company_name(symbols[0])  # one company_tickers.json download warms the cache
        rest = await asyncio.gather(*(edgar.company_name(s) for s in symbols[1:]), return_exceptions=True)
        return [first, *rest]

    try:
        names = await asyncio.wait_for(_all(), timeout=_NAMES_BUDGET_SECONDS)
    except (TimeoutError, Exception):  # noqa: BLE001 — names only sharpen the filter; never fail the news call
        return dict.fromkeys(symbols)
    return {s: (n if isinstance(n, str) else None) for s, n in zip(symbols, names, strict=True)}


async def _yahoo(symbols: list[str], max_articles: int, published_after: datetime | None) -> dict[str, Any]:
    return await YahooNewsAdapter().news_for_symbols(
        symbols, names=await _company_names(symbols), max_articles=max_articles, published_after=published_after
    )


async def symbol_news(
    symbols: list[str],
    *,
    max_articles: int = 10,
    provider: NewsProvider = "auto",
    published_after: datetime | None = None,
) -> dict[str, Any]:
    """News for ``symbols`` from the first provider that answers (see module docstring)."""
    if provider == "yahoo":
        return finalize(await _yahoo(symbols, max_articles, published_after))
    # The shared adapter (services/market_data.py): one cache for the API and the pipeline.
    window = {"published_after": published_after} if published_after is not None else {}
    primary = await md_svc.marketaux.news_for_symbols(symbols, max_articles=max_articles, **window)
    if primary.get("available"):
        return finalize({**primary, "provider": "marketaux"})
    if provider == "marketaux" or not settings.NEWS_FALLBACK_ENABLED:
        return finalize({**primary, "provider": "marketaux"})
    fallback = await _yahoo(symbols, max_articles, published_after)
    if not fallback.get("available"):
        # Neither answered: report both providers' errors (a missing token included).
        errors = list(primary.get("data_errors") or []) + list(fallback.get("data_errors") or [])
        return finalize(with_errors({**fallback, "provider": None, "articles": []}, errors))
    note = (
        "NEWS_FALLBACK: Marketaux not configured — Yahoo headline RSS used"
        if _not_configured_only(primary)
        else "NEWS_FALLBACK: Marketaux failed — Yahoo headline RSS used"
    )
    out = {**fallback, "limitations": [note, *fallback.get("limitations", [])]}
    if not _not_configured_only(primary):
        out = with_errors(out, list(primary.get("data_errors") or []))
    return finalize(out)
