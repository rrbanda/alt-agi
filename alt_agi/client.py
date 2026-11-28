"""Python HTTP client for the Intelligence API."""
from __future__ import annotations

from typing import Any

import httpx

from alt_agi.config import settings


class IntelligenceClient:
    def __init__(self, base_url: str | None = None, api_token: str | None = None) -> None:
        self._base = (base_url or settings.API_URL).rstrip("/")
        self._token = api_token or settings.API_TOKEN

    def _headers(self) -> dict[str, str]:
        h = {"Content-Type": "application/json"}
        if self._token:
            h["Authorization"] = f"Bearer {self._token}"
        return h

    async def health(self) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(f"{self._base}/health")
            resp.raise_for_status()
            return resp.json()

    async def list_skills(self) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(f"{self._base}/v1/skills", headers=self._headers())
            resp.raise_for_status()
            return resp.json()

    async def create_snapshot(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(
                f"{self._base}/v1/snapshots", json=snapshot, headers=self._headers()
            )
            resp.raise_for_status()
            return resp.json()

    async def get_snapshot(self, snapshot_id: str) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(
                f"{self._base}/v1/snapshots/{snapshot_id}", headers=self._headers()
            )
            resp.raise_for_status()
            return resp.json()

    async def create_intelligence(self, record: dict[str, Any]) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(
                f"{self._base}/v1/intelligence", json=record, headers=self._headers()
            )
            resp.raise_for_status()
            return resp.json()

    async def list_intelligence(self, **kwargs: Any) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(
                f"{self._base}/v1/intelligence",
                params={k: v for k, v in kwargs.items() if v is not None},
                headers=self._headers(),
            )
            resp.raise_for_status()
            return resp.json()

    async def run_market_analytics(self, payload: dict[str, Any]) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(
                f"{self._base}/v1/analytics/market", json=payload, headers=self._headers()
            )
            resp.raise_for_status()
            return resp.json()

    async def run_ranking(self, payload: dict[str, Any]) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(
                f"{self._base}/v1/analytics/ranking", json=payload, headers=self._headers()
            )
            resp.raise_for_status()
            return resp.json()

    async def run_performance(self, payload: dict[str, Any]) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(
                f"{self._base}/v1/analytics/performance", json=payload, headers=self._headers()
            )
            resp.raise_for_status()
            return resp.json()

    async def create_experiment(self, spec: dict[str, Any]) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(
                f"{self._base}/v1/experiments", json=spec, headers=self._headers()
            )
            resp.raise_for_status()
            return resp.json()

    async def add_experiment_result(
        self, experiment_id: str, result: dict[str, Any]
    ) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(
                f"{self._base}/v1/experiments/{experiment_id}/results",
                json=result,
                headers=self._headers(),
            )
            resp.raise_for_status()
            return resp.json()
