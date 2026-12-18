"""Backend HTTP adapter — read-only intelligence export interface.

Backend endpoints implemented in alt-backend intelligence_export.py router:
  GET /api/v1/intelligence-export/capabilities
  GET /api/v1/intelligence-export/sessions/current
  GET /api/v1/intelligence-export/snapshots
  GET /api/v1/intelligence-export/snapshots/{id}

Authentication: X-API-Key or Authorization: Bearer header with AGENT_API_KEY.

Configuration:
  ALT_AGI_BACKEND_BASE_URL=http://alt-paper-reader:8000
  ALT_AGI_BACKEND_READ_TOKEN=<AGENT_API_KEY value>

The adapter always retrieves full snapshot detail via /snapshots/{id} after
listing — it does not attempt to construct snapshots from listing metadata alone.
"""
from __future__ import annotations

import json
import logging
from typing import Any

import httpx

from alt_agi.config import settings

logger = logging.getLogger(__name__)

_PATHS = {
    "capabilities": "/api/v1/intelligence-export/capabilities",
    "sessions_current": "/api/v1/intelligence-export/sessions/current",
    "snapshots": "/api/v1/intelligence-export/snapshots",
    "snapshot_by_id": "/api/v1/intelligence-export/snapshots/{id}",
    # Additional observation endpoints (session_id query param required)
    "executions": "/api/v1/intelligence-export/executions",
    "performance": "/api/v1/intelligence-export/performance",
    "decisions": "/api/v1/intelligence-export/decisions",
    "signals": "/api/v1/intelligence-export/signals",
}


class BackendUnavailableError(Exception):
    pass


class BackendAdapter:
    """HTTP adapter for the read-only backend intelligence export interface.

    Uses the corrected parameter names and two-step retrieval:
    1. List snapshots (lightweight metadata)
    2. Fetch each full snapshot by ID via /snapshots/{id}
    """

    def __init__(
        self,
        base_url: str | None = None,
        read_token: str | None = None,
        timeout: float | None = None,
    ) -> None:
        self._base = (base_url or settings.BACKEND_BASE_URL).rstrip("/")
        self._token = read_token or settings.BACKEND_READ_TOKEN
        self._timeout = timeout or settings.HTTP_TIMEOUT_SECONDS

    def _headers(self) -> dict[str, str]:
        h: dict[str, str] = {"Accept": "application/json"}
        if self._token:
            # Backend accepts X-API-Key or Authorization: Bearer
            h["X-API-Key"] = self._token
        return h

    async def _get(self, path: str, params: dict | None = None) -> Any:
        if not self._base:
            raise BackendUnavailableError("BACKEND_BASE_URL not configured")
        url = self._base + path
        async with httpx.AsyncClient(timeout=self._timeout, follow_redirects=False) as client:
            resp = await client.get(url, headers=self._headers(), params=params or {})
        if resp.status_code == 429:
            raise BackendUnavailableError(f"Backend rate-limited: {resp.status_code}")
        if resp.status_code >= 500:
            raise BackendUnavailableError(f"Backend server error: {resp.status_code}")
        if resp.status_code in (401, 403):
            raise BackendUnavailableError("Backend authentication failed")
        resp.raise_for_status()
        return resp.json()

    async def capabilities(self) -> dict[str, Any]:
        return await self._get(_PATHS["capabilities"])

    async def current_session(self) -> dict[str, Any]:
        return await self._get(_PATHS["sessions_current"])

    async def list_snapshots(
        self,
        *,
        snapshot_type: str | None = None,
        session_date: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """Return lightweight listing items. Callers must fetch full detail via get_snapshot()."""
        params: dict = {"limit": limit, "offset": offset}
        if snapshot_type:
            params["snapshot_type"] = snapshot_type  # corrected param name
        if session_date:
            params["session_date"] = session_date
        result = await self._get(_PATHS["snapshots"], params)
        return result.get("items", [])

    async def get_snapshot(self, snapshot_id: str) -> dict[str, Any]:
        """Retrieve full canonical snapshot payload by deterministic ID."""
        path = _PATHS["snapshot_by_id"].format(id=snapshot_id)
        return await self._get(path)

    async def import_snapshots(
        self,
        *,
        snapshot_type: str | None = None,
        session_date: str | None = None,
    ) -> list[dict[str, Any]]:
        """List snapshots then fetch each full payload. Returns complete snapshot dicts.

        Each returned dict is suitable for direct ingestion into alt-agi.
        """
        listing = await self.list_snapshots(
            snapshot_type=snapshot_type, session_date=session_date
        )
        full_snapshots = []
        for item in listing:
            snap_id = item.get("snapshot_id")
            if not snap_id:
                continue
            try:
                full = await self.get_snapshot(snap_id)
                full_snapshots.append(full)
            except Exception as exc:
                logger.warning("Failed to fetch snapshot %s: %s", snap_id, exc)
        return full_snapshots

    async def get_executions(self, session_id: str) -> dict[str, Any]:
        """Retrieve EXECUTIONS snapshot for a session."""
        return await self._get(_PATHS["executions"], {"session_id": session_id})

    async def get_performance(self, session_id: str) -> dict[str, Any]:
        """Retrieve PERFORMANCE snapshot for a session."""
        return await self._get(_PATHS["performance"], {"session_id": session_id})

    async def get_decisions(self, session_id: str) -> dict[str, Any]:
        """Retrieve DECISION snapshot from decision attribution for a session."""
        return await self._get(_PATHS["decisions"], {"session_id": session_id})

    async def get_signals(self, session_id: str) -> dict[str, Any]:
        """Retrieve the SIGNALS snapshot (every breakout signal, accepted and refused)."""
        return await self._get(_PATHS["signals"], {"session_id": session_id})

    async def is_available(self) -> bool:
        try:
            await self.capabilities()
            return True
        except (BackendUnavailableError, httpx.HTTPError, Exception) as exc:
            logger.debug("Backend not available: %s", exc)
            return False
