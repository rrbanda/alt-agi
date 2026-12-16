"""Typed data errors for public data providers.

When a provider fails, times out, rate-limits or returns malformed data, an empty
result looks exactly like a quiet market ("no events", "no news", "no movers"). These
helpers make the failure explicit and machine-readable instead:

    {"provider": "marketaux", "kind": "timeout", "retryable": true,
     "message": "marketaux timeout: ... This is a data-availability problem, NOT a fact
                 about the market: it does not mean there was no news."}

Responses keep their existing shape and add ``data_errors: [...]`` and
``data_status: ok | partial | unavailable``; each error message is also appended to
``limitations``. Consumers (the pipeline, agents) must treat a response with data
errors as UNAVAILABLE — a limitation — never as signal.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any, Literal

import httpx

DataErrorKind = Literal["unavailable", "timeout", "invalid", "rate_limited"]
KINDS: tuple[str, ...] = ("unavailable", "timeout", "invalid", "rate_limited")


class ProviderRateLimited(RuntimeError):
    """Raised by adapters when a provider answers 429 / quota exceeded."""


class ProviderInvalidData(ValueError):
    """Raised by adapters when a provider's response fails validation."""


def data_error(provider: str, kind: DataErrorKind, message: str, *, retryable: bool | None = None,
               absence: str = "events, news, filings or movers", symbol: str | None = None,
               reason: str | None = None) -> dict[str, Any]:
    if kind not in KINDS:
        raise ValueError(f"unknown data error kind {kind!r}")
    if retryable is None:
        retryable = kind != "invalid"
    out: dict[str, Any] = {
        "provider": provider,
        "kind": kind,
        "retryable": retryable,
        "message": (f"{provider} {kind}: {message[:300]}. This is a data-availability problem, "
                    f"NOT a fact about the market: it does not mean there were no {absence}."),
    }
    if symbol:
        out["symbol"] = symbol
    if reason:
        out["reason"] = reason
    return out


def classify_exception(exc: BaseException) -> DataErrorKind:
    if isinstance(exc, (httpx.TimeoutException, asyncio.TimeoutError, TimeoutError)):
        return "timeout"
    if isinstance(exc, ProviderRateLimited):
        return "rate_limited"
    if isinstance(exc, httpx.HTTPStatusError) and exc.response is not None and exc.response.status_code == 429:
        return "rate_limited"
    if isinstance(exc, (ProviderInvalidData, json.JSONDecodeError, KeyError, TypeError)):
        return "invalid"
    if isinstance(exc, ValueError) and not isinstance(exc, httpx.HTTPError):
        return "invalid"
    return "unavailable"


def error_from_exception(provider: str, exc: BaseException, **kw: Any) -> dict[str, Any]:
    return data_error(provider, classify_exception(exc), f"{type(exc).__name__}: {exc}", **kw)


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
