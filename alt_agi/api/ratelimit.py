"""Per-principal rate limits for endpoints that fan out to external providers.

Purpose: protect UPSTREAM providers (Yahoo Finance, SEC EDGAR, Marketaux,
TradingView, TickerTrace) from bursts that get our egress IP banned — not to
throttle normal use of alt-agi. Defaults are deliberately generous, everything
is configurable, and ``ALT_AGI_RATE_LIMIT_ENABLED=false`` turns it off.

Applied (router-level dependencies in main.py) only to:
- ``/v1/market-data/*``              → ``RATE_LIMIT_MARKET_DATA``
- ``POST /v1/analytics/performance`` → ``RATE_LIMIT_HEAVY_ANALYTICS`` (GARCH fit)
- ``/mcp`` (agent tool calls)        → ``RATE_LIMIT_MCP`` (checked in mcp_server/asgi.py)
- ``/v1/ops/alerts*``                 → ``RATE_LIMIT_OPS_ALERTS`` (route dependencies in api/ops.py)
- ``POST /v1/copilot/requests``       → ``RATE_LIMIT_COPILOT`` (checked in api/copilot.py after the
  request is validated: each accepted request starts an LLM agent run, so this one protects the
  token budget, not an upstream provider)

Key = authenticated principal name (falls back to client IP), so the pipeline,
the ORB worker and the agent each get their own budget. Storage is in-process
memory — correct for alt-agi's single-process model.
"""

from __future__ import annotations

import time
from functools import lru_cache

from fastapi import Request
from limits import parse
from limits.storage import MemoryStorage
from limits.strategies import MovingWindowRateLimiter

from alt_agi.contracts.errors import RateLimited
from alt_agi.api.auth import resolve_principal
from alt_agi.config import settings

_storage = MemoryStorage()
_limiter = MovingWindowRateLimiter(_storage)

_HEAVY_ANALYTICS_PATHS = frozenset({"/v1/analytics/performance"})


@lru_cache(maxsize=16)
def _parsed(spec: str):
    return parse(spec)


def reset() -> None:
    """Clear all counters (tests / operator use)."""
    _storage.reset()


def hit(bucket: str, spec: str, key: str) -> int | None:
    """Consume one unit for ``key``; returns Retry-After seconds when over the limit."""
    if not settings.RATE_LIMIT_ENABLED or not spec:
        return None
    item = _parsed(spec)
    if _limiter.hit(item, bucket, key):
        return None
    stats = _limiter.get_window_stats(item, bucket, key)
    return max(1, int(stats.reset_time - time.time()))


def peek(bucket: str, spec: str, key: str) -> int | None:
    """Like ``hit`` but consumes nothing: Retry-After seconds when ``key`` is at the limit."""
    if not settings.RATE_LIMIT_ENABLED or not spec:
        return None
    item = _parsed(spec)
    if _limiter.test(item, bucket, key):
        return None
    stats = _limiter.get_window_stats(item, bucket, key)
    return max(1, int(stats.reset_time - time.time()))


def _check(request: Request, bucket: str, spec: str) -> None:
    if not settings.RATE_LIMIT_ENABLED or not spec:
        return
    principal = resolve_principal(request)  # raises 401 before consuming budget
    key = principal.name if principal.authenticated else (request.client.host if request.client else "unknown")
    item = _parsed(spec)
    if not _limiter.hit(item, bucket, key):
        stats = _limiter.get_window_stats(item, bucket, key)
        retry_after = max(1, int(stats.reset_time - time.time()))
        raise RateLimited(
            detail={
                "error": "RATE_LIMITED",
                "bucket": bucket,
                "limit": spec,
                "detail": "Upstream-provider protection limit reached; retry later.",
            },
            headers={"Retry-After": str(retry_after)},
        )


async def market_data_limit(request: Request) -> None:
    _check(request, "market-data", settings.RATE_LIMIT_MARKET_DATA)


async def ops_alerts_limit(request: Request) -> None:
    _check(request, "ops-alerts", settings.RATE_LIMIT_OPS_ALERTS)


async def heavy_analytics_limit(request: Request) -> None:
    if request.url.path.rstrip("/") in _HEAVY_ANALYTICS_PATHS:
        _check(request, "heavy-analytics", settings.RATE_LIMIT_HEAVY_ANALYTICS)


def validate_limits() -> None:
    """Fail fast on unparsable limit strings (called at startup)."""
    for name in (
        "RATE_LIMIT_MARKET_DATA",
        "RATE_LIMIT_HEAVY_ANALYTICS",
        "RATE_LIMIT_MCP",
        "RATE_LIMIT_OPS_ALERTS",
        "RATE_LIMIT_COPILOT",
    ):
        spec = getattr(settings, name)
        if spec:
            try:
                _parsed(spec)
            except ValueError as exc:
                raise RuntimeError(f"ALT_AGI_{name}={spec!r} is not a valid rate limit: {exc}") from exc
