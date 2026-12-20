"""A swing idea is research on ALT-SWING-01. It is not ranked and it is not public."""

from __future__ import annotations

import asyncio
import os

import pytest_asyncio
from httpx import ASGITransport, AsyncClient

os.environ.setdefault("ALT_AGI_ENVIRONMENT", "test")
os.environ.setdefault("ALT_AGI_DB_PATH", ":memory:")
os.environ.setdefault("ALT_AGI_API_TOKEN", "")

from alt_agi.main import app  # noqa: E402
from alt_agi.services.provenance import OPERATIONAL_TYPED_OUTPUTS  # noqa: E402
from alt_agi.storage.duckdb_database import DuckDatabase, set_duck  # noqa: E402


def test_the_hold_calendar_is_not_an_operational_type():
    assert "HoldCalendar" not in OPERATIONAL_TYPED_OUTPUTS


def _idea(strategy_id: str = "ALT-SWING-01", **payload_over: object) -> dict:
    payload = {
        "symbol": "MSFT",
        "thesis": "Trend is intact after the pullback.",
        "hold_start": "2026-12-18",
        "hold_end": "2027-01-15",
        "invalidation": "Close back under the pullback low.",
    }
    payload.update(payload_over)
    return {
        "snapshot_id": "idea-1",
        "snapshot_type": "RESEARCH",
        "context": {
            "installation_id": "it",
            "environment": "paper",
            "account_ref": "acct",
            "strategy_id": strategy_id,
            "strategy_version": "1",
            "config_digest": "cd",
            "data_feed": "desk",
            "source_type": "PAPER_ACTUAL",
        },
        "source_ref": "desk",
        "observed_at": "2026-12-18T21:00:00Z",
        "available_at": "2026-12-18T21:00:00Z",
        "quality": "COMPLETE",
        "payload": payload,
    }


@pytest_asyncio.fixture
async def client():
    db = DuckDatabase(":memory:")
    await asyncio.get_event_loop().run_in_executor(None, db.connect)
    set_duck(db)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        yield http
    db.close()


async def test_a_swing_idea_stores_and_an_order_is_rejected(client):
    created = await client.post("/v1/snapshots", json=_idea())
    assert created.status_code == 201, created.text
    fetched = await client.get("/v1/snapshots/idea-1", params={"environment": "paper"})
    assert fetched.json()["payload"]["thesis"] == "Trend is intact after the pullback."
    rejected = await client.post("/v1/snapshots", json=_idea(**{"order": {"side": "buy"}}))
    assert rejected.status_code == 422
    public = await client.get("/v1/snapshots", params={"snapshot_type": "RESEARCH"})
    assert public.json()["items"] == []


async def test_research_for_another_strategy_is_not_forced_into_a_swing_idea(client):
    body = _idea("ALT-OTHER-01")
    body["snapshot_id"] = "note-1"
    body["payload"] = {"note": "unstructured research"}
    created = await client.post("/v1/snapshots", json=body)
    assert created.status_code == 201, created.text
