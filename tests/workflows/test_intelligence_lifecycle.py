"""
Intelligence lifecycle tests.

Covers: expiry filtering, skill-coverage counts, history pagination, snapshot
listing, session dashboard endpoint, db stats, and purge dry-run.
"""
from __future__ import annotations

import pytest
from datetime import datetime, timedelta, timezone
from httpx import AsyncClient

from tests.workflows.conftest import (
    STRATEGY_ID,
    _ctx, _past, _now, _future, _uid,
    seed_market_snap,
    seed_candidate_snap,
    seed_deterministic_regime,
    seed_deterministic_ranking,
    seed_agent_ranking,
)

pytestmark = pytest.mark.asyncio


def _past_ts(seconds: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()


async def _publish_expired_regime(client: AsyncClient, market_snap_id: str) -> str:
    """Publish a regime record that is already expired (valid_until in the past)."""
    intel_id = f"wf-expired-{_uid()}"
    r = await client.post("/v1/intelligence", json={
        "intelligence_id": intel_id,
        "producer_run_id": f"run-{_uid()}",
        "skill_name": "market-regime",
        "skill_version": "1.1.0",
        "model_id": "deterministic",
        "context": _ctx("SYNTHETIC_FIXTURE", "test"),
        "input_snapshot_ids": [market_snap_id],
        "as_of": _past_ts(7200),
        "valid_until": _past_ts(3600),
        "status": "COMPLETE",
        "evidence": [],
        "findings": [{"finding": "Expired regime.", "evidence_ids": []}],
        "metrics": {},
        "typed_output_type": "MarketRegimeAssessment",
        "typed_output": {
            "direction": "NEUTRAL",
            "structure": "RANGING",
            "volatility": "HIGH",
            "methodology_id": "market-regime-v1",
            "methodology_version": "1.0.0",
            "observation_window_days": 10,
            "quantitative_features": {},
            "evidence_ids": [],
            "tail_scenarios": [],
            "orb_implications": "",
        },
        "summary": "Expired — should be excluded.",
    })
    assert r.status_code in (200, 201), f"publish_expired_regime failed: {r.text}"
    return intel_id


class TestExpiryFiltering:
    async def test_expired_record_excluded_by_default(self, api_client: AsyncClient):
        mkt_snap = await seed_market_snap(api_client)
        expired_id = await _publish_expired_regime(api_client, mkt_snap)

        r = await api_client.get("/v1/intelligence", params={
            "strategy_id": STRATEGY_ID,
            "typed_output_type": "MarketRegimeAssessment",
            "exclude_expired": "true",
            "exclude_fixtures": "false",
        })
        assert r.status_code == 200
        ids = [item["intelligence_id"] for item in r.json()["items"]]
        assert expired_id not in ids

    async def test_expired_record_visible_when_excluded_flag_false(self, api_client: AsyncClient):
        mkt_snap = await seed_market_snap(api_client)
        expired_id = await _publish_expired_regime(api_client, mkt_snap)

        r = await api_client.get("/v1/intelligence", params={
            "strategy_id": STRATEGY_ID,
            "typed_output_type": "MarketRegimeAssessment",
            "exclude_expired": "false",
            "exclude_fixtures": "false",
        })
        assert r.status_code == 200
        ids = [item["intelligence_id"] for item in r.json()["items"]]
        assert expired_id in ids

    async def test_valid_record_survives_expiry_filter(self, api_client: AsyncClient):
        mkt_snap = await seed_market_snap(api_client)
        valid_id = await seed_deterministic_regime(api_client, mkt_snap)

        r = await api_client.get("/v1/intelligence", params={
            "strategy_id": STRATEGY_ID,
            "typed_output_type": "MarketRegimeAssessment",
            "exclude_expired": "true",
            "exclude_fixtures": "false",
        })
        assert r.status_code == 200
        ids = [item["intelligence_id"] for item in r.json()["items"]]
        assert valid_id in ids


class TestHistoryAndCoverage:
    async def test_history_returns_all_records(self, api_client: AsyncClient):
        mkt_snap = await seed_market_snap(api_client)
        ids = []
        for _ in range(3):
            ids.append(await seed_deterministic_regime(api_client, mkt_snap))

        r = await api_client.get("/v1/intelligence/history", params={
            "strategy_id": STRATEGY_ID,
            "exclude_fixtures": "false",
            "limit": "50",
        })
        assert r.status_code == 200
        returned_ids = [item["intelligence_id"] for item in r.json()["items"]]
        for intel_id in ids:
            assert intel_id in returned_ids

    async def test_history_without_audit_flag_hides_fixtures(self, api_client: AsyncClient):
        mkt_snap = await seed_market_snap(api_client)
        fixture_id = await seed_deterministic_regime(api_client, mkt_snap)
        r = await api_client.get("/v1/intelligence/history", params={"strategy_id": STRATEGY_ID})
        assert r.status_code == 200
        assert fixture_id not in [i["intelligence_id"] for i in r.json()["items"]]
        assert r.json()["isolation"]["public_only"] is True

    async def test_skill_coverage_counts_all_runs(self, api_client: AsyncClient):
        mkt_snap = await seed_market_snap(api_client)
        for _ in range(4):
            await seed_deterministic_regime(api_client, mkt_snap)

        r = await api_client.get("/v1/intelligence/skill-coverage", params={
            "strategy_id": STRATEGY_ID,
        })
        assert r.status_code == 200
        skills = r.json()["skills"]
        regime = next((s for s in skills if s["skill_name"] == "market-regime"), None)
        assert regime is not None
        count = regime.get("record_count") or regime.get("run_count", 0)
        assert count >= 4

    async def test_snapshot_list_pagination(self, api_client: AsyncClient):
        for _ in range(3):
            await seed_market_snap(api_client)

        r = await api_client.get("/v1/snapshots", params={"limit": "2"})
        assert r.status_code == 200
        body = r.json()
        assert len(body["items"]) <= 2


class TestSessionDashboard:
    async def test_session_today_endpoint(self, api_client: AsyncClient):
        r = await api_client.get("/v1/session/today", params={"strategy_id": STRATEGY_ID})
        assert r.status_code == 200
        body = r.json()
        assert "skills" in body or "intelligence" in body or "pipeline" in body

    async def test_skills_endpoint_returns_9_skills(self, api_client: AsyncClient):
        r = await api_client.get("/v1/skills")
        assert r.status_code == 200
        body = r.json()
        assert body["count"] == 9
        names = [s["name"] for s in body["skills"]]
        assert "session-debrief" in names
        # order-path skills are deterministic pipeline skills, not agent skills
        assert "market-regime" not in names
        assert "opportunity-ranking" not in names


class TestDbAdmin:
    async def test_db_stats_returns_shape(self, api_client: AsyncClient):
        r = await api_client.get("/v1/db/stats")
        assert r.status_code == 200
        body = r.json()
        assert "tables" in body or "row_counts" in body or "file_size_bytes" in body

    async def test_purge_dry_run_does_not_delete(self, api_client: AsyncClient):
        mkt_snap = await seed_market_snap(api_client)
        regime_id = await seed_deterministic_regime(api_client, mkt_snap)

        r = await api_client.post("/v1/db/purge", params={"dry_run": "true"})
        assert r.status_code == 200

        # Record still there after dry-run purge
        r2 = await api_client.get(f"/v1/intelligence/{regime_id}")
        assert r2.status_code == 200
