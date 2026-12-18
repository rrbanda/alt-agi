"""Typed data errors for public data providers.

When a provider fails, times out, rate-limits or returns malformed data, an empty
result looks exactly like a quiet market ("no events", "no news", "no movers"). These
helpers make the failure explicit and machine-readable instead:

    {"provider": "marketaux", "kind": "timeout", "retryable": true,
     "message": "marketaux timeout: ... This is a data-availability problem, NOT a fact
                 about the market: it does not mean there was no news."}

Negative caching (``cache_put`` / ``cache_get``): a typed-error response is cached
briefly under the same key a success would use — ``RETRYABLE_BACKOFF_SECONDS`` (45 s),
or ``RATE_LIMITED_BACKOFF_SECONDS`` (5 min) / the provider's Retry-After for
rate_limited — so a failing provider is attempted at most once per backoff window.
A cached failure keeps its data_errors / data_status (it never looks like success).

Responses keep their existing shape and add ``data_errors: [...]`` and
``data_status: ok | partial | unavailable``; each error message is also appended to
``limitations``. Consumers (the pipeline, agents) must treat a response with data
errors as UNAVAILABLE — a limitation — never as signal.
"""

from __future__ import annotations

import asyncio
import json
import math
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Literal

import httpx

DataErrorKind = Literal["unavailable", "timeout", "invalid", "rate_limited"]
KINDS: tuple[str, ...] = ("unavailable", "timeout", "invalid", "rate_limited")


RETRYABLE_BACKOFF_SECONDS = 45.0
RATE_LIMITED_BACKOFF_SECONDS = 300.0
MAX_RETRY_AFTER_SECONDS = 3600.0


class ProviderRateLimited(RuntimeError):
    """Raised by adapters when a provider answers 429 / quota exceeded."""

    def __init__(self, message: str = "", *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class ProviderInvalidData(ValueError):
    """Raised by adapters when a provider's response fails validation."""


def data_error(
    provider: str,
    kind: DataErrorKind,
    message: str,
    *,
    retryable: bool | None = None,
    absence: str = "events, news, filings or movers",
    symbol: str | None = None,
    reason: str | None = None,
    retry_after_seconds: float | None = None,
) -> dict[str, Any]:
    if kind not in KINDS:
        raise ValueError(f"unknown data error kind {kind!r}")
    if retryable is None:
        retryable = kind != "invalid"
    out: dict[str, Any] = {
        "provider": provider,
        "kind": kind,
        "retryable": retryable,
        "message": (
            f"{provider} {kind}: {message[:300]}. This is a data-availability problem, "
            f"NOT a fact about the market: it does not mean there were no {absence}."
        ),
    }
    if symbol:
        out["symbol"] = symbol
    if reason:
        out["reason"] = reason
    if retry_after_seconds is not None:
        out["retry_after_seconds"] = retry_after_seconds
    return out


def parse_retry_after(value: str | None) -> float | None:
    """Retry-After header (delta-seconds or HTTP-date) → seconds, bounded; None if absent/bad."""
    if not value:
        return None
    value = value.strip()
    try:
        seconds = float(value)
    except ValueError:
        try:
            when = parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        seconds = (when - datetime.now(timezone.utc)).total_seconds()
    if not math.isfinite(seconds):
        return None
    return min(max(seconds, 0.0), MAX_RETRY_AFTER_SECONDS)


def _retry_after_of(exc: BaseException) -> float | None:
    ra = getattr(exc, "retry_after", None)
    if isinstance(ra, (int, float)) and not isinstance(ra, bool):
        return min(max(float(ra), 0.0), MAX_RETRY_AFTER_SECONDS)
    if isinstance(exc, httpx.HTTPStatusError) and exc.response is not None:
        return parse_retry_after(exc.response.headers.get("retry-after"))
    return None


def classify_exception(exc: BaseException) -> DataErrorKind:
    if isinstance(exc, (httpx.TimeoutException, asyncio.TimeoutError, TimeoutError)):
        return "timeout"
    if isinstance(exc, ProviderRateLimited) or "ratelimit" in type(exc).__name__.lower():
        return "rate_limited"  # incl. yfinance YFRateLimitError
    if isinstance(exc, httpx.HTTPStatusError) and exc.response is not None and exc.response.status_code == 429:
        return "rate_limited"
    if isinstance(exc, (ProviderInvalidData, json.JSONDecodeError, KeyError, TypeError)):
        return "invalid"
    if isinstance(exc, ValueError) and not isinstance(exc, httpx.HTTPError):
        return "invalid"
    return "unavailable"


def error_from_exception(provider: str, exc: BaseException, **kw: Any) -> dict[str, Any]:
    kind = classify_exception(exc)
    if kind == "rate_limited" and "retry_after_seconds" not in kw:
        kw["retry_after_seconds"] = _retry_after_of(exc)
    return data_error(provider, kind, f"{type(exc).__name__}: {exc}", **kw)


def failure_backoff(resp: dict[str, Any]) -> float | None:
    """Seconds to cache a typed-error response (None when it carries no data errors)."""
    errors = [e for e in resp.get("data_errors") or [] if isinstance(e, dict)]
    if not errors:
        return None
    limited = [e for e in errors if e.get("kind") == "rate_limited"]
    if limited:
        hints = [
            float(e["retry_after_seconds"]) for e in limited if isinstance(e.get("retry_after_seconds"), (int, float))
        ]
        return min(max(hints), MAX_RETRY_AFTER_SECONDS) if hints else RATE_LIMITED_BACKOFF_SECONDS
    return RETRYABLE_BACKOFF_SECONDS


def cache_put(cache: dict, key: Any, now: float, value: dict[str, Any], ok_ttl: float) -> None:
    """Cache a success for ``ok_ttl`` and a typed failure for its backoff window."""
    backoff = failure_backoff(value)
    cache[key] = (now, value, ok_ttl if backoff is None else backoff)


def cache_get(cache: dict, key: Any, now: float, ok_ttl: float) -> dict[str, Any] | None:
    """The cached response with ``cache_age_seconds`` (None when absent/expired).

    A cached failure keeps data_errors / data_status and adds ``cached_failure`` and
    ``backoff_remaining_seconds`` so it can never be mistaken for a fresh success.
    Two-tuples ``(ts, value)`` (older callers / tests) use ``ok_ttl``.
    """
    hit = cache.get(key)
    if not hit:
        return None
    ts, value = hit[0], hit[1]
    ttl = hit[2] if len(hit) > 2 else ok_ttl
    age = now - ts
    if age >= ttl:
        return None
    out = {**value, "cache_age_seconds": int(age)}
    if value.get("data_errors"):
        out["cached_failure"] = True
        out["backoff_remaining_seconds"] = max(0, math.ceil(ttl - age))
    return out


def with_errors(resp: dict[str, Any], errors: list[dict[str, Any]]) -> dict[str, Any]:
    """Attach errors to a response (adds data_errors/data_status; mirrors into limitations)."""
    out = dict(resp)
    existing = list(out.get("data_errors") or [])
    out["data_errors"] = existing + [e for e in errors if e not in existing]
    lims = list(out.get("limitations") or [])
    for e in errors:
        if e["message"] not in lims:
            lims.append(e["message"])
    out["limitations"] = lims
    out["data_status"] = status_of(out)
    return out


def status_of(resp: dict[str, Any]) -> str:
    if not resp.get("data_errors"):
        return "unavailable" if resp.get("available") is False else "ok"
    return "unavailable" if resp.get("available") is False else "partial"


def finalize(resp: dict[str, Any], *, nested_key: str | None = None) -> dict[str, Any]:
    """Ensure data_errors / data_status exist; lift nested per-symbol errors to the top."""
    errors: list[dict[str, Any]] = list(resp.get("data_errors") or [])
    if nested_key and isinstance(resp.get(nested_key), dict):
        for sym, sub in resp[nested_key].items():
            if isinstance(sub, dict):
                for e in sub.get("data_errors") or []:
                    errors.append({**e, "symbol": e.get("symbol") or sym})
    if nested_key and isinstance(resp.get(nested_key), list):
        for sub in resp[nested_key]:
            if isinstance(sub, dict):
                errors += [e for e in sub.get("data_errors") or [] if e not in errors]
    out = dict(resp)
    out["data_errors"] = list({json.dumps(e, sort_keys=True): e for e in errors}.values())
    out["data_status"] = status_of(out)
    return out


def is_unavailable(resp: dict[str, Any] | None) -> bool:
    """True when a response must be treated as unavailable (never as 'nothing found')."""
    if not isinstance(resp, dict):
        return True
    return resp.get("available") is False or bool(resp.get("data_errors"))
