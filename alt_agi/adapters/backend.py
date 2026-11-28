"""Backend HTTP adapter — read-only intelligence export interface.

Backend endpoints now implemented in alt-backend (commit 10867c5):
  GET /api/v1/intelligence-export/capabilities
  GET /api/v1/intelligence-export/sessions/current
  GET /api/v1/intelligence-export/snapshots
  GET /api/v1/intelligence-export/snapshots/{id}

Integration status: IMPLEMENTED in alt-backend.
Deployment pending: requires the backend reader container to be rebuilt with
the updated image (commit 10867c5) and deployed on the alpharadar-basic-observe
Podman network with POSTGRES_* credentials from the reader container.

Configure via:
  ALT_AGI_BACKEND_BASE_URL=http://alt-paper-reader:8000  (within Podman network)
  ALT_AGI_BACKEND_READ_TOKEN=<paper-service-key>
"""
from __future__ import annotations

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
}


class BackendUnavailableError(Exception):
    pass


class BackendAdapter:
    """HTTP adapter for the read-only backend intelligence export interface."""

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
            h["Authorization"] = f"Bearer {self._token}"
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
        if resp.status_code == 401:
            raise BackendUnavailableError("Backend authentication failed")
        resp.raise_for_status()
        return resp.json()

    async def capabilities(self) -> dict[str, Any]:
        return await self._get(_PATHS["capabilities"])

    async def current_session(self) -> dict[str, Any]:
        return await self._get(_PATHS["sessions_current"])

    async def list_snapshots(
        self, *, snapshot_type: str | None = None, session_date: str | None = None
    ) -> list[dict[str, Any]]:
        params: dict = {}
        if snapshot_type:
            params["type"] = snapshot_type
        if session_date:
            params["session_date"] = session_date
        result = await self._get(_PATHS["snapshots"], params)
        return result.get("items", [])

    async def get_snapshot(self, snapshot_id: str) -> dict[str, Any]:
        path = _PATHS["snapshot_by_id"].format(id=snapshot_id)
        return await self._get(path)

    async def is_available(self) -> bool:
        try:
            await self.capabilities()
            return True
        except (BackendUnavailableError, httpx.HTTPError, Exception) as exc:
            logger.debug("Backend not available: %s", exc)
            return False
