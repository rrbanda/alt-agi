"""Per-principal rate-limit counters (in-process memory, single-process model).

The limiter state and the over-limit rule live here so HTTP (``alt_agi.api.ratelimit``,
which resolves the request principal) and in-process callers (the pipeline's in-process
transport, which acts as the pipeline principal) consume the same per-principal budget.
"""

from __future__ import annotations

import time
from functools import lru_cache

from limits import parse
from limits.storage import MemoryStorage
from limits.strategies import MovingWindowRateLimiter

from alt_agi.config import settings
from alt_agi.contracts.errors import RateLimited

_storage = MemoryStorage()
_limiter = MovingWindowRateLimiter(_storage)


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


def enforce(bucket: str, spec: str, key: str) -> None:
    """Consume one unit for ``key``; 429 RATE_LIMITED (with Retry-After) when over."""
    retry_after = hit(bucket, spec, key)
    if retry_after is None:
        return
    raise RateLimited(
        detail={
            "error": "RATE_LIMITED",
            "bucket": bucket,
            "limit": spec,
            "detail": "Upstream-provider protection limit reached; retry later.",
        },
        headers={"Retry-After": str(retry_after)},
    )
