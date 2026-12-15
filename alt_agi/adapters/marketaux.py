"""Marketaux financial news adapter — optional, configuration-based credentials.

Documentation: https://www.marketaux.com/documentation
Free tier: 100 API requests/day, 3 results per request.
Credentials: MARKETAUX_API_TOKEN env var (optional — returns empty if not configured).
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Any

import httpx

from alt_agi.config import settings

logger = logging.getLogger(__name__)

_BASE = "https://api.marketaux.com/v1"
_CACHE: dict[str, tuple[float, Any]] = {}  # key → (timestamp, data)
_CACHE_TTL = 300.0  # 5 minutes


class MarketauxAdapter:
    """Optional financial news retrieval via Marketaux API."""

    def __init__(self, api_token: str | None = None) -> None:
        self._token = api_token or settings.MARKETAUX_API_TOKEN

    def _available(self) -> bool:
        return bool(self._token)

    async def news_for_symbols(
        self,
        symbols: list[str],
        *,
        max_articles: int = 10,
        published_after: datetime | None = None,
    ) -> dict[str, Any]:
        """Retrieve news articles for symbols.

        Returns:
            {
                "available": bool,
                "stale": bool,
                "articles": [...],
                "limitations": [...],
            }
        """
        if not self._available():
            return {
                "available": False,
                "stale": False,
                "articles": [],
                "limitations": ["MARKETAUX_API_TOKEN not configured — news unavailable"],
            }

        symbols_str = ",".join(symbols[:10])  # limit to prevent oversized requests
        cache_key = f"news:{symbols_str}"
        now = time.monotonic()
        if cache_key in _CACHE:
            ts, cached = _CACHE[cache_key]
            age = now - ts
            if age < _CACHE_TTL:
                return {**cached, "stale": False, "cache_age_seconds": int(age)}
            else:
                old = {**cached, "stale": True}

        params: dict[str, Any] = {
            "api_token": self._token,
            "symbols": symbols_str,
            "language": "en",
            "limit": min(max_articles, 10),
        }
        if published_after:
            params["published_after"] = published_after.isoformat()

        try:
            async with httpx.AsyncClient(timeout=settings.HTTP_TIMEOUT_SECONDS) as client:
                resp = await client.get(f"{_BASE}/news/all", params=params)
            if resp.status_code == 429:
                lims = ["MARKETAUX_RATE_LIMITED — free-tier quota exceeded"]
                return {"available": False, "stale": False, "articles": [], "limitations": lims}
            if resp.status_code >= 500:
                raise RuntimeError(f"Marketaux server error {resp.status_code}")
            resp.raise_for_status()
            data = resp.json()
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            logger.debug("Marketaux timeout/network: %s", exc)
            return {
                "available": False,
                "stale": "old" in dir(),
                "articles": [],
                "limitations": [f"MARKETAUX_UNAVAILABLE: {exc}"],
            }
        except Exception as exc:
            logger.debug("Marketaux error: %s", exc)
            return {
                "available": False,
                "stale": False,
                "articles": [],
                "limitations": [f"MARKETAUX_ERROR: {exc}"],
            }

        articles = []
        for item in data.get("data", []):
            articles.append({
                "uuid": item.get("uuid"),
                "title": item.get("title"),
                "description": item.get("description"),
                "published_at": item.get("published_at"),
                "source": item.get("source"),
                "url": item.get("url"),
                "symbols": [e.get("symbol") for e in item.get("entities", [])],
                "relevance_score": item.get("entities", [{}])[0].get("relevance_score") if item.get("entities") else None,
            })

        result = {
            "available": True,
            "stale": False,
            "articles": articles,
            "limitations": [],
        }
        _CACHE[cache_key] = (time.monotonic(), result)
        return {**result, "cache_age_seconds": 0}

    def news_for_symbols_sync(
        self,
        symbols: list[str],
        *,
        max_articles: int = 10,
        published_after: datetime | None = None,
    ) -> dict[str, Any]:
        """Synchronous version of news_for_symbols — safe to call from thread executors.

        Uses httpx.Client (blocking) instead of AsyncClient.
        Returns the same shape as the async version.
        """
        if not self._available():
            return {
                "available": False,
                "stale": False,
                "articles": [],
                "limitations": ["MARKETAUX_API_TOKEN not configured — news unavailable"],
            }

        symbols_str = ",".join(symbols[:10])
        cache_key = f"news:{symbols_str}"
        now = time.monotonic()
        if cache_key in _CACHE:
            ts, cached = _CACHE[cache_key]
            if now - ts < _CACHE_TTL:
                return {**cached, "stale": False, "cache_age_seconds": int(now - ts)}

        params: dict[str, Any] = {
            "api_token": self._token,
            "symbols": symbols_str,
            "language": "en",
            "limit": min(max_articles, 10),
        }
        if published_after:
            params["published_after"] = published_after.isoformat()

        try:
            with httpx.Client(timeout=10.0) as client:
                resp = client.get(f"{_BASE}/news/all", params=params)
            if resp.status_code == 429:
                return {"available": False, "stale": False, "articles": [],
                        "limitations": ["MARKETAUX_RATE_LIMITED — free-tier quota exceeded"]}
            if resp.status_code >= 500:
                raise RuntimeError(f"Marketaux server error {resp.status_code}")
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:
            logger.debug("Marketaux sync error: %s", exc)
            return {"available": False, "stale": False, "articles": [],
                    "limitations": [f"MARKETAUX_UNAVAILABLE: {exc}"]}

        articles = []
        for item in data.get("data", []):
            articles.append({
                "uuid": item.get("uuid"),
                "title": item.get("title"),
                "description": item.get("description"),
                "published_at": item.get("published_at"),
                "source": item.get("source"),
                "url": item.get("url"),
                "symbols": [e.get("symbol") for e in item.get("entities", [])],
                "relevance_score": (
                    item.get("entities", [{}])[0].get("relevance_score")
                    if item.get("entities") else None
                ),
            })

        result = {"available": True, "stale": False, "articles": articles, "limitations": []}
        _CACHE[cache_key] = (time.monotonic(), result)
        return {**result, "cache_age_seconds": 0}
