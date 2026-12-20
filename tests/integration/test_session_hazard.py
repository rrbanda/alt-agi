"""The discretionary hazard is stored as intelligence and is not an opening-range record."""

from __future__ import annotations

import asyncio
import os
from datetime import date, timedelta
from datetime import datetime as dt
from datetime import timezone as tz

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

os.environ.setdefault("ALT_AGI_ENVIRONMENT", "test")
os.environ.setdefault("ALT_AGI_DB_PATH", ":memory:")
os.environ.setdefault("ALT_AGI_API_TOKEN", "")

from alt_agi.analytics.session_hazard import build_session_hazard  # noqa: E402
from alt_agi.contracts.profile import DISC_PROFILE  # noqa: E402
from alt_agi.main import app  # noqa: E402
from alt_agi.services.profiles import ProfileSkillRefused, require_skill  # noqa: E402
from alt_agi.services.provenance import OPERATIONAL_TYPED_OUTPUTS  # noqa: E402
from alt_agi.storage.duckdb_database import DuckDatabase, set_duck  # noqa: E402


def test_the_hazard_is_not_an_operational_opening_range_type():
    assert "SessionHazard" not in OPERATIONAL_TYPED_OUTPUTS
    assert "session-plan" in DISC_PROFILE.skill_ids


@pytest_asyncio.fixture
async def client():
    db = DuckDatabase(":memory:")
    await asyncio.get_event_loop().run_in_executor(None, db.connect)
    set_duck(db)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        yield http
    db.close()


async def test_a_hazard_is_readable_and_carries_no_order(client):
    typed = build_session_hazard(
        session_date=date(2026, 12, 18),
        book=None,
        loss_limit=DISC_PROFILE.loss_limit,
        hard_stops=DISC_PROFILE.hard_stop_symbols,
        facts=[{"symbol": "AAPL", "halt": True}],
    )
    now = dt.now(tz.utc)
    body = {
        "intelligence_id": "hazard-2026-12-18",
        "producer_run_id": "session-hazard-2026-12-18",
        "skill_name": "session-hazard",
        "skill_version": "1.0.0",
        "model_id": "deterministic",
        "context": {
            "installation_id": "it",
            "environment": "paper",
            "account_ref": "acct",
            "strategy_id": "ALT-DISC-01",
            "strategy_version": "1",
            "config_digest": "cd",
            "data_feed": "broker-export",
            "source_type": "PAPER_ACTUAL",
        },
        "input_snapshot_ids": [],
        "as_of": now.isoformat(),
        "valid_until": (now + timedelta(hours=6)).isoformat(),
        "status": "COMPLETE",
        "evidence": [],
        "findings": [],
        "metrics": {},
        "typed_output_type": "SessionHazard",
        "typed_output": typed,
        "summary": "AAPL is halted and the profile marks it as a hard stop.",
    }
    created = await client.post("/v1/intelligence", json=body)
    assert created.status_code == 201, created.text
    fetched = await client.get("/v1/intelligence/hazard-2026-12-18", params={"environment": "paper"})
    assert fetched.status_code == 200
    record = fetched.json()
    assert record["typed_output"]["stand_down"] is True
    assert record["typed_output"]["clean"] is True
    assert "order" not in record["typed_output"]
    public = await client.get("/v1/intelligence", params={"strategy_id": "ALT-DISC-01"})
    assert public.json()["items"] == []
    admitted = await require_skill("ALT-DISC-01", "session-plan")
    assert admitted.decision_right == "advise"
    with pytest.raises(ProfileSkillRefused):
        await require_skill("ALT-ORB-01", "session-plan")
