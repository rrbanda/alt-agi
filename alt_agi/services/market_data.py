"""Public market-data reads (Yahoo Finance, SEC EDGAR) — the use cases behind
``/v1/market-data/{daily,regime-inputs,sec-filings,intraday}``.

The adapter singletons live here (they carry the in-process provider caches) so the
HTTP router and in-process callers (the pipeline's in-process transport) share one cache
and one EDGAR throttle. Every response is ``source_type=PUBLIC_OBSERVATION``.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from alt_agi.adapters.data_errors import finalize, with_errors
from alt_agi.adapters.marketaux import MarketauxAdapter
from alt_agi.adapters.sec_edgar import SecEdgarAdapter
from alt_agi.adapters.tickertrace import TickerTraceAdapter
from alt_agi.adapters.tradingview_screener import TradingViewScreenerAdapter
from alt_agi.adapters.yahoo_finance import _TICKER_MAP, YahooFinanceAdapter
from alt_agi.contracts.core import SourceType
from alt_agi.contracts.errors import ValidationFailed

# Module-level singletons — adapters are stateless except for in-process cache
yahoo = YahooFinanceAdapter()
edgar = SecEdgarAdapter()
marketaux = MarketauxAdapter()
tickertrace = TickerTraceAdapter()
tv_screener = TradingViewScreenerAdapter()

VALID_INTERVALS = {"1m", "5m", "15m", "30m", "60m"}


async def daily_bars(symbols: str, days: int, before: date | None) -> dict[str, Any]:
    """Daily OHLCV bars; VIX is normalised to ^VIX so callers can use either form."""
    symbol_list = [_TICKER_MAP.get(s.strip().upper(), s.strip().upper()) for s in symbols.split(",") if s.strip()]
    return finalize(await yahoo.daily_bars(symbols=symbol_list, days=days, before=before), nested_key="symbols")


async def regime_inputs(days: int, before: date | None) -> dict[str, Any]:
    """Pre-formatted SPY + QQQ + VIX inputs for POST /v1/analytics/market."""
    return finalize(await yahoo.spy_regime_inputs(days=days, before=before))


def _no_filings(symbol: str, limitations: list[str]) -> dict[str, Any]:
    return {
        "available": False,
        "symbol": symbol,
        "cik": None,
        "filings": [],
        "limitations": limitations,
        "source_type": SourceType.PUBLIC_OBSERVATION.value,
    }


async def sec_filings(symbol: str, forms: str, max_results: int) -> dict[str, Any]:
    """Recent SEC filings for a symbol via EDGAR (rate-throttled)."""
    form_list = [f.strip() for f in forms.split(",") if f.strip()]
    cik, cik_error = await edgar.lookup_cik(symbol)
    if cik_error:
        # The lookup failed: that says nothing about whether the company files.
        return with_errors(_no_filings(symbol, []), [cik_error])
    if not cik:
        return finalize(_no_filings(symbol, [f"CIK_NOT_FOUND: SEC EDGAR has no CIK for {symbol!r}"]))
    filings, fetch_error = await edgar.fetch_filings(cik, forms=form_list, max_results=max_results)
    resp = {
        "available": fetch_error is None,
        "symbol": symbol,
        "cik": cik,
        "filings": filings,
        "limitations": [],
        "source_type": SourceType.PUBLIC_OBSERVATION.value,
    }
    return with_errors(resp, [fetch_error]) if fetch_error else finalize(resp)


async def intraday_bars(symbol: str, interval: str, days: int) -> dict[str, Any]:
    """Intraday OHLCV bars ``[{t, o, h, l, c, v}]``; 422 for an unknown interval."""
    if interval not in VALID_INTERVALS:
        raise ValidationFailed(detail=f"Invalid interval {interval!r}. Must be one of: {sorted(VALID_INTERVALS)}")
    return finalize(await yahoo.intraday_bars(symbol.strip().upper(), interval=interval, days=days))
