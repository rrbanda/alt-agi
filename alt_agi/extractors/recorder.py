"""Provenance recorders — where each extractor run row is persisted.

- ``HttpRunRecorder``: POST /v1/extractors/runs (the pipeline talks to alt-agi over
  HTTP like every other skill, so the single DuckDB writer stays in the API process).
- ``DuckConnRecorder``: direct insert on a DuckDB connection (offline eval CLI).
- ``MemoryRecorder`` / ``NullRecorder``: tests and dry runs.

``record`` returns True only when the row is durably stored; the extractor treats
an unrecorded output as unusable (no provenance → no feature).
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Protocol

import httpx

logger = logging.getLogger(__name__)


class RunRecorder(Protocol):
    def record(self, row: dict[str, Any]) -> bool: ...


class NullRecorder:
    """Records nothing. Outcomes are never ``usable`` with this recorder."""

    def record(self, row: dict[str, Any]) -> bool:
        return False


class MemoryRecorder:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    def record(self, row: dict[str, Any]) -> bool:
        with self._lock:
            self.rows.append(row)
        return True


class HttpRunRecorder:
    def __init__(
        self, base_url: str, token: str, timeout: float = 5.0, transport: httpx.BaseTransport | None = None
    ) -> None:
        self._url = base_url.rstrip("/") + "/v1/extractors/runs"
        self._headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        self._timeout = timeout
        self._transport = transport

    def record(self, row: dict[str, Any]) -> bool:
        try:
            with httpx.Client(timeout=self._timeout, transport=self._transport) as client:
                resp = client.post(self._url, json=row, headers=self._headers)
        except httpx.HTTPError as exc:
            logger.warning("extractor: run %s not recorded: %s", row.get("run_id"), type(exc).__name__)
            return False
        if resp.status_code not in (200, 201):
            logger.warning(
                "extractor: run %s not recorded: HTTP %d %s", row.get("run_id"), resp.status_code, resp.text[:200]
            )
            return False
        return True


class DuckConnRecorder:
    """Synchronous insert on an open DuckDB connection (schema must be applied)."""

    def __init__(self, conn: Any) -> None:
        self._conn = conn
        self._lock = threading.Lock()

    def record(self, row: dict[str, Any]) -> bool:
        from alt_agi.storage.repos.extractor_runs import insert_run_sync  # noqa: PLC0415

        with self._lock:
            insert_run_sync(self._conn, row)
        return True
