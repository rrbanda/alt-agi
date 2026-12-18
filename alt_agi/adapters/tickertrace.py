"""TickerTrace adapter — daily ETF institutional flow intelligence.

api.tickertrace.pro is deliberately open: no API key, no account, no headers.
Tracks daily holding changes across 71 actively-managed ETFs — 1-day lag vs
90-day 13F delay. Useful for detecting institutional accumulation/distribution
concurrent with ORB candidate momentum.

Cached 5 minutes to avoid upstream pressure.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, UTC
from typing import Any, Literal

import httpx

from alt_agi.contracts.core import SourceType
from alt_agi.adapters.data_errors import cache_get, cache_put, error_from_exception, with_errors
from alt_agi.config import settings

logger = logging.getLogger(__name__)

_BASE = "https://api.tickertrace.pro"
_CACHE: dict[str, tuple[float, Any]] = {}
_CACHE_TTL = 300.0

Category = Literal["active-equity", "option-income"]
Period = Literal["daily", "weekly", "monthly"]


def _now_utc_str() -> str:
    return datetime.now(UTC).isoformat()


async def _get(path: str, params: dict | None = None) -> dict[str, Any]:
    """GET from TickerTrace with 5-min cache. Never raises — returns available=False on error."""
    cache_key = f"tt:{path}:{sorted((params or {}).items())}"
    now = time.monotonic()
    cached = cache_get(_CACHE, cache_key, now, _CACHE_TTL)
    if cached is not None:
        return cached

    clean = {k: v for k, v in (params or {}).items() if v is not None}
    try:
        async with httpx.AsyncClient(timeout=settings.HTTP_TIMEOUT_SECONDS) as client:
            resp = await client.get(f"{_BASE}{path}", params=clean)
            if resp.status_code == 404:
                result: dict[str, Any] = {
                    "available": False,
                    "limitations": [f"TickerTrace: not found {path}"],
                }
                cache_put(_CACHE, cache_key, now, result, _CACHE_TTL)
                return {**result, "cache_age_seconds": 0}
            resp.raise_for_status()
            try:
                data = resp.json()
            except ValueError as parse_exc:
                logger.warning("TickerTrace %s returned non-JSON: %s", path, parse_exc)
                # a malformed answer is a provider fault: cached only for the backoff window
                return _failure(
                    cache_key,
                    now,
                    with_errors(
                        {"available": False, "limitations": [f"TICKERTRACE_NON_JSON: {parse_exc}"]},
                        [error_from_exception("tickertrace", parse_exc, absence="institutional flows")],
                    ),
                )
    except (httpx.TimeoutException, httpx.NetworkError, httpx.HTTPStatusError) as exc:
        logger.debug("TickerTrace %s failed: %s", path, exc)
        return _failure(
            cache_key,
            now,
            with_errors(
                {
                    "available": False,
                    "limitations": [f"TICKERTRACE_UNAVAILABLE: {type(exc).__name__}: {exc}"],
                },
                [error_from_exception("tickertrace", exc, absence="institutional flows")],
            ),
        )
    except Exception as exc:
        logger.debug("TickerTrace %s error: %s", path, exc)
        return _failure(
            cache_key,
            now,
            with_errors(
                {
                    "available": False,
                    "limitations": [f"TICKERTRACE_ERROR: {exc}"],
                },
                [error_from_exception("tickertrace", exc, absence="institutional flows")],
            ),
        )

    result = {
        "available": True,
        "data": data,
        "limitations": [],
        "retrieved_at": _now_utc_str(),
        "source_type": SourceType.PUBLIC_OBSERVATION.value,
    }
    cache_put(_CACHE, cache_key, now, result, _CACHE_TTL)
    return {**result, "cache_age_seconds": 0}


def _failure(cache_key: str, now: float, result: dict[str, Any]) -> dict[str, Any]:
    """Negative-cache a typed failure for its backoff window (45 s / 5 min / Retry-After)."""
    cache_put(_CACHE, cache_key, now, result, _CACHE_TTL)
    return {**result, "cache_age_seconds": 0}


class TickerTraceAdapter:
    """Institutional ETF flow from TickerTrace. No credentials required."""

    async def stock_activity(self, ticker: str) -> dict[str, Any]:
        """Daily ETF flow for a specific stock — buying/selling funds, weight changes."""
        return await _get(f"/api/v1/stock/{ticker.strip().upper()}")

    async def institutional_flow(self, period: Period = "daily", limit: int = 25) -> dict[str, Any]:
        """Top institutional moves across all 71 funds for the given period."""
        return await _get("/api/v1/institutional", {"period": period, "limit": limit})

    async def holdings_changes(
        self,
        symbols: list[str] | None = None,
        direction: Literal["buying", "selling"] | None = None,
        period: Period = "daily",
        limit: int = 50,
        category: Category | None = None,
    ) -> dict[str, Any]:
        """Holdings changes — optionally filtered by symbol list, direction, and period."""
        result = await _get(
            "/api/v1/changes",
            {"direction": direction, "period": period, "limit": limit, "category": category},
        )
        # If symbols requested, filter client-side from response
        if result.get("available") and symbols and isinstance(result.get("data"), list):
            upper_syms = {s.upper() for s in symbols}
            result["data"] = [item for item in result["data"] if str(item.get("ticker", "")).upper() in upper_syms]
        return result

    async def signals(self, category: Category | None = None) -> dict[str, Any]:
        """Current buy/sell signals across all tracked ETFs."""
        return await _get("/api/v1/signals", {"category": category})

    async def sector_flow(self, category: Category | None = None) -> dict[str, Any]:
        """Sector-level institutional flow aggregated across all funds."""
        return await _get("/api/v1/sectors", {"category": category})

    async def layering_patterns(self, window_days: int = 7, min_funds: int = 3, limit: int = 20) -> dict[str, Any]:
        """Symbols being accumulated by multiple funds over a window (layering signal)."""
        return await _get(
            "/api/v1/layering-patterns",
            {"window_days": window_days, "min_funds": min_funds, "limit": limit},
        )

    async def briefing(self) -> dict[str, Any]:
        """Daily market briefing from TickerTrace."""
        return await _get("/api/v1/briefing")
