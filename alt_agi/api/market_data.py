"""Market data endpoints — public data proxy with caching.

Exposes Yahoo Finance, SEC EDGAR, and Marketaux via REST so Hermes skills
can access external data sources through the alt-agi API without managing
credentials, rate limiting, or caching themselves.

All endpoints return source_type=PUBLIC_OBSERVATION — no account scope,
shareable across paper, live, and test environments.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query

from alt_agi.api.auth import require_token
from alt_agi.adapters.yahoo_finance import YahooFinanceAdapter
from alt_agi.adapters.sec_edgar import SecEdgarAdapter
from alt_agi.adapters.marketaux import MarketauxAdapter

router = APIRouter(prefix="/v1/market-data", tags=["market-data"])

# Module-level singletons — adapters are stateless except for in-process cache
_yahoo = YahooFinanceAdapter()
_edgar = SecEdgarAdapter()
_marketaux = MarketauxAdapter()


@router.get("/daily")
async def daily_bars(
    symbols: str = Query(
        "SPY,QQQ,IWM,VIX",
        description="Comma-separated ticker symbols",
    ),
    days: int = Query(
        10,
        ge=5,
        le=252,
        description="Number of trading days to return (5–252)",
    ),
    _auth=Depends(require_token),
) -> dict:
    """Daily OHLCV bars from Yahoo Finance for market regime inputs.

    Returns adjusted closes, daily returns, realized annualized vol, and
    50/200-day SMAs for each requested symbol.

    source_type=PUBLIC_OBSERVATION — shareable across all environments.
    Results cached 5 minutes. Free, no credentials required.

    Example:
        GET /v1/market-data/daily?symbols=SPY,QQQ&days=10
    """
    # Normalize VIX → ^VIX transparently so callers can use either form
    from alt_agi.adapters.yahoo_finance import _TICKER_MAP  # noqa: PLC0415
    symbol_list = [
        _TICKER_MAP.get(s.strip().upper(), s.strip().upper())
        for s in symbols.split(",") if s.strip()
    ]
    return await _yahoo.daily_bars(symbols=symbol_list, days=days)


@router.get("/regime-inputs")
async def regime_inputs(
    days: int = Query(
        10,
        ge=5,
        le=252,
        description="Number of trading days of history",
    ),
    _auth=Depends(require_token),
) -> dict:
    """Pre-formatted SPY + QQQ + VIX inputs for POST /v1/analytics/market.

    Returns spy_returns, qqq_returns, spy_realized_vol_annualized, spy_sma_50,
    spy_sma_200, spy_above_sma_50, spy_above_sma_200, vix_latest_close — all
    ready to pass directly to the market analytics endpoint.

    Use this when no MARKET snapshot has been submitted by the ORB worker yet.
    source_type=PUBLIC_OBSERVATION — these are confirmed daily closes, not
    intraday or pre-market quotes.

    Example:
        GET /v1/market-data/regime-inputs?days=10
    """
    return await _yahoo.spy_regime_inputs(days=days)


@router.get("/sec-filings")
async def sec_filings(
    symbol: str = Query(..., description="Ticker symbol, e.g. NVDA"),
    forms: str = Query(
        "8-K,10-Q,10-K",
        description="Comma-separated SEC form types to filter",
    ),
    max_results: int = Query(10, ge=1, le=50),
    _auth=Depends(require_token),
) -> dict:
    """Recent SEC filings for a symbol via EDGAR.

    Rate-throttled (100ms between requests per EDGAR courtesy guidelines).
    Returns filing accession numbers, form types, and filing dates.
    Use for catalyst confirmation in the catalyst-research skill.

    Returns available=False with limitation note when CIK cannot be resolved.
    source_type=PUBLIC_OBSERVATION.

    Example:
        GET /v1/market-data/sec-filings?symbol=NVDA&forms=8-K&max_results=5
    """
    form_list = [f.strip() for f in forms.split(",") if f.strip()]
    cik = await _edgar.cik_for_ticker(symbol)
    if not cik:
        return {
            "available": False,
            "symbol": symbol,
            "cik": None,
            "filings": [],
            "limitations": [f"CIK_NOT_FOUND: SEC EDGAR has no CIK for {symbol!r}"],
            "source_type": "PUBLIC_OBSERVATION",
        }
    filings = await _edgar.recent_filings(cik, forms=form_list, max_results=max_results)
    return {
        "available": True,
        "symbol": symbol,
        "cik": cik,
        "filings": filings,
        "limitations": [],
        "source_type": "PUBLIC_OBSERVATION",
    }


@router.get("/news")
async def financial_news(
    symbols: str = Query(..., description="Comma-separated ticker symbols"),
    max_articles: int = Query(10, ge=1, le=50),
    _auth=Depends(require_token),
) -> dict:
    """Financial news for symbols via Marketaux.

    Requires MARKETAUX_API_TOKEN env var. Returns available=False with a
    limitation note when the token is not configured — this is not an error.
    Free tier: 100 requests/day, 3 results per request. Results cached 5 minutes.

    Example:
        GET /v1/market-data/news?symbols=NVDA,AMD&max_articles=10
    """
    symbol_list = [s.strip().upper() for s in symbols.split(",") if s.strip()]
    return await _marketaux.news_for_symbols(symbol_list, max_articles=max_articles)
