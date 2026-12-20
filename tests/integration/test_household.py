"""An advisor read can name a linked investor profile and cannot name the opening-range gate."""

from __future__ import annotations

import asyncio
import os

import pytest
from httpx import ASGITransport, AsyncClient

os.environ.setdefault("ALT_AGI_ENVIRONMENT", "test")
os.environ.setdefault("ALT_AGI_DB_PATH", ":memory:")
os.environ.setdefault("ALT_AGI_API_TOKEN", "")

from datetime import date  # noqa: E402

from alt_agi.agent_tier.harness_runs import BeginRequest, begin_harness_run  # noqa: E402
from alt_agi.services.profile_checks import publish_profile_check  # noqa: E402
from alt_agi.agent_tier.profile_reads import bound_strategy, refuse_foreign_strategy  # noqa: E402
from alt_agi.agent_tier.scope import CALLER, AgentToolRefused  # noqa: E402
from alt_agi.agent_tier.service import state  # noqa: E402
from alt_agi.main import app  # noqa: E402
from alt_agi.storage.duckdb_database import DuckDatabase, set_duck  # noqa: E402


def _household(strategy_id: str) -> dict:
    return {
        "snapshot_id": "hh-1",
        "snapshot_type": "RESEARCH",
        "context": {
            "installation_id": "it",
            "environment": "paper",
            "account_ref": "acct",
            "strategy_id": "ALT-ADV-01",
            "strategy_version": "1",
            "config_digest": "cd",
            "data_feed": "desk",
            "source_type": "PAPER_ACTUAL",
        },
        "source_ref": "desk",
        "observed_at": "2026-12-18T21:00:00Z",
        "available_at": "2026-12-18T21:00:00Z",
        "quality": "COMPLETE",
        "payload": {
            "household_id": "hh_banda",
            "accounts": [{"account_id": "taxable", "strategy_id": strategy_id}],
        },
    }


@pytest.fixture
async def client():
    db = DuckDatabase(":memory:")
    await asyncio.get_event_loop().run_in_executor(None, db.connect)
    set_duck(db)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        yield http
    db.close()


async def test_a_linked_investor_is_readable_and_the_gate_is_not(client):
    trader = await client.post("/v1/snapshots", json=_household("ALT-SWING-01"))
    assert trader.status_code == 422
    assert "not an investor profile" in trader.text
    created = await client.post("/v1/snapshots", json=_household("ALT-FUND-01"))
    assert created.status_code == 201, created.text
    stored = await publish_profile_check("ALT-ADV-01", environment="paper", on=date(2026, 12, 18))
    assert stored["published"] is True
    st = state()
    try:
        begun = await begin_harness_run(
            "hermes", BeginRequest("household-review", "2026-12-18", strategy_id="ALT-ADV-01")
        )
        assert begun["strategy_id"] == "ALT-ADV-01"
        token = CALLER.set("hermes")
        try:
            assert await bound_strategy("ALT-FUND-01") == "ALT-FUND-01"
            assert await bound_strategy(None) == "ALT-ADV-01"
            await refuse_foreign_strategy("ALT-FUND-01")
            with pytest.raises(AgentToolRefused, match="ALT-ORB-01"):
                await bound_strategy("ALT-ORB-01")
            with pytest.raises(AgentToolRefused, match="ALT-DISC-01"):
                await refuse_foreign_strategy("ALT-DISC-01")
        finally:
            CALLER.reset(token)
    finally:
        st.active = None
        st.ledger_owner = None
