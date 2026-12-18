"""Shared plumbing for public-data adapters (event calendar, eligibility).

- ``fetch(provider, url, ...)``: one HTTP GET with an explicit timeout and an
  honest User-Agent; every call is counted per provider in Prometheus
  (``altagi_provider_requests_total{provider,outcome}``) so a silently broken
  upstream shows up on /metrics and in alerts.
- ``TTLCache``: tiny in-process cache with a separate, shorter TTL for failures
  so a down provider is retried soon but never hammered every poll.

Nothing here raises to callers on network errors: ``fetch`` returns a
``FetchResult`` with ``ok=False`` and a short error string that adapters turn
into ``limitations`` entries.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, UTC
from typing import Any
from collections.abc import Callable

import httpx

from alt_agi import observability

DEFAULT_USER_AGENT = "alt-agi/0.2 (trading-intelligence service; public calendar reader)"


def _timeout_default() -> float:
    from alt_agi.config import settings  # noqa: PLC0415

    return min(float(settings.HTTP_TIMEOUT_SECONDS), 10.0)


def now_utc() -> datetime:
    return datetime.now(UTC)


@dataclass
class FetchResult:
    ok: bool
    url: str
    retrieved_at: datetime
    status_code: int | None = None
    text: str = ""
    error: str | None = None
    # unavailable | timeout | rate_limited (adapters add "invalid" for parse failures)
    error_kind: str | None = None

    def data_error(self, provider: str, *, absence: str = "scheduled events") -> dict[str, Any] | None:
        """Typed data error for a failed fetch (adapters/data_errors.py), else None."""
        if self.ok:
            return None
        from alt_agi.adapters.data_errors import data_error  # noqa: PLC0415

        return data_error(
            provider,
            self.error_kind or "unavailable",  # type: ignore[arg-type]
            self.error or "request failed",
            absence=absence,
        )

    def json(self) -> Any:
        import json  # noqa: PLC0415

        return json.loads(self.text.lstrip("﻿"))


def fetch(
    provider: str,
    url: str,
    *,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float | None = None,
) -> FetchResult:
    hdrs = {"User-Agent": DEFAULT_USER_AGENT, "Accept": "*/*"}
    hdrs.update(headers or {})
    retrieved_at = now_utc()
    try:
        resp = httpx.get(
            url,
            params=params,
            headers=hdrs,
            timeout=timeout if timeout is not None else _timeout_default(),
            follow_redirects=True,
        )
    except Exception as exc:  # network error, timeout, DNS
        observability.record_provider_call(provider, ok=False)
        kind = "timeout" if isinstance(exc, httpx.TimeoutException) else "unavailable"
        return FetchResult(False, url, retrieved_at, error=f"{type(exc).__name__}: {str(exc)[:120]}", error_kind=kind)
    if resp.status_code != 200:
        observability.record_provider_call(provider, ok=False)
        return FetchResult(
            False,
            url,
            retrieved_at,
            status_code=resp.status_code,
            error=f"HTTP {resp.status_code}",
            error_kind="rate_limited" if resp.status_code == 429 else "unavailable",
        )
    observability.record_provider_call(provider, ok=True)
    return FetchResult(True, url, retrieved_at, status_code=200, text=resp.text)


@dataclass
class TTLCache:
    ttl: float
    fail_ttl: float = 600.0
    _data: dict[str, tuple[float, float, Any]] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def get_or_load(self, key: str, loader: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        """``loader`` returns a dict with an ``available`` bool; failures use ``fail_ttl``."""
        now = time.monotonic()
        with self._lock:
            hit = self._data.get(key)
            if hit and now - hit[0] < hit[1]:
                return hit[2]
        value = loader()
        ttl = self.ttl if value.get("available") else self.fail_ttl
        with self._lock:
            self._data[key] = (time.monotonic(), ttl, value)
        return value

    def clear(self) -> None:
        with self._lock:
            self._data.clear()
