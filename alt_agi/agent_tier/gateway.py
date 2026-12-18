"""Agent gateway reachability — a cheap, cached ``GET {AGENT_URL}/v1/models``.

Makes the liveness of the (mandatory) agent tier observable on ``GET /v1/agent/status``,
``/health`` (cached value only) and the ``altagi_agent_gateway_up`` gauge, without making
alt-agi's own liveness depend on the gateway: ``/health`` never probes, the probe never
raises, and results are cached for ``AGENT_GATEWAY_PROBE_TTL_SECONDS``.
The API key is sent as a bearer header and never logged or returned.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, UTC
from typing import Any

import httpx

from alt_agi.agent_tier.state import GatewayProbeCache
from alt_agi.config import settings
from alt_agi.runtime import get_runtime

logger = logging.getLogger(__name__)


def state() -> GatewayProbeCache:
    """This process's cached gateway probe result."""
    return get_runtime().slot(GatewayProbeCache)


def _set_gauge(up: bool) -> None:
    try:
        from alt_agi.observability import AGENT_GATEWAY_UP  # noqa: PLC0415

        AGENT_GATEWAY_UP.set(1 if up else 0)
    except Exception:
        pass


def cached() -> dict[str, Any] | None:
    """Last probe result (None before the first probe). Never touches the network."""
    cache = state().cache
    return dict(cache) if cache is not None else None


def reset() -> None:
    st = state()
    st.cache, st.cache_mono = None, 0.0


async def probe(*, force: bool = False, transport: httpx.AsyncBaseTransport | None = None) -> dict[str, Any]:
    """Probe the gateway (or return the cached result if younger than the TTL)."""
    st = state()
    async with st.lock:
        ttl = max(0, settings.AGENT_GATEWAY_PROBE_TTL_SECONDS)
        if not force and st.cache is not None and time.monotonic() - st.cache_mono < ttl:
            return dict(st.cache)
        result: dict[str, Any] = {
            "configured": bool(settings.AGENT_URL),
            "up": False,
            "status_code": None,
            "latency_ms": None,
            "error": None,
            "checked_at": datetime.now(UTC).isoformat(),
        }
        if not settings.AGENT_URL:
            result["error"] = "ALT_AGI_AGENT_URL is not set"
        else:
            headers = {"Accept": "application/json"}
            api_key = settings.AGENT_API_KEY.get_secret_value()
            if api_key:
                headers["Authorization"] = f"Bearer {api_key}"
            t0 = time.monotonic()
            try:
                async with httpx.AsyncClient(
                    transport=transport, timeout=settings.AGENT_GATEWAY_PROBE_TIMEOUT_SECONDS
                ) as c:
                    resp = await c.get(f"{settings.AGENT_URL.rstrip('/')}/v1/models", headers=headers)
                result["status_code"] = resp.status_code
                result["up"] = 200 <= resp.status_code < 300
                if not result["up"]:
                    result["error"] = f"GET /v1/models returned HTTP {resp.status_code}"
            except Exception as exc:  # unreachable, DNS, timeout — never raise
                result["error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
            result["latency_ms"] = round((time.monotonic() - t0) * 1000)
        if st.cache is not None and st.cache.get("up") and not result["up"]:
            logger.warning("agent_tier: gateway probe failed: %s", result["error"])
        st.cache, st.cache_mono = result, time.monotonic()
        _set_gauge(result["up"])
        return dict(result)
