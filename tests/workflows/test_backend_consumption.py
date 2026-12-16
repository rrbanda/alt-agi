"""
Backend consumption workflow tests.

Simulates the exact call patterns alt-backend uses to integrate with alt-agi:
  - environment isolation (LIVE_ACTUAL never visible in paper queries)
  - PUBLIC_OBSERVATION shared across environments
  - exclude_superseded=true returning only the most current intelligence
  - skill-coverage endpoint
  - gap-scanner endpoint shape
  - analytics endpoints used by alt-backend pre-session
"""
from __future__ import annotations

import pytest
from httpx import AsyncClient

from tests.workflows.conftest import (
    STRATEGY_ID,
    _ctx, _past, _now, _future, _uid,
    seed_market_snap,
    seed_candidate_snap,
    seed_deterministic_regime,
    seed_deterministic_catalyst,
    seed_deterministic_ranking,
    seed_agent_ranking,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.backend_integration]


class TestEnvironmentIsolation:
    async def test_live_actual_not_visible_in_paper_query(self, api_client: AsyncClient):
        mkt_snap = await seed_market_snap(api_client, source_type="LIVE_ACTUAL", environment="live")
        intel_id = await seed_deterministic_regime(api_client, mkt_snap, source_type="LIVE_ACTUAL", environment="live")

        r = await api_client.get("/v1/intelligence", params={
            "strategy_id": STRATEGY_ID,
            "typed_output_type": "MarketRegimeAssessment",
            "environment": "paper",
        })
        assert r.status_code == 200
        ids = [rec["intelligence_id"] for rec in r.json()["items"]]
        assert intel_id not in ids

    async def test_public_observation_visible_in_paper_query(self, api_client: AsyncClient):
        mkt_snap = await seed_market_snap(api_client, source_type="PUBLIC_OBSERVATION", environment="paper")
        intel_id = await seed_deterministic_regime(
            api_client, mkt_snap, source_type="PUBLIC_OBSERVATION", environment="paper"
        )

        r = await api_client.get("/v1/intelligence", params={
            "strategy_id": STRATEGY_ID,
            "typed_output_type": "MarketRegimeAssessment",
            "environment": "paper",
        })
        assert r.status_code == 200
        ids = [rec["intelligence_id"] for rec in r.json()["items"]]
        assert intel_id in ids

    async def test_paper_actual_not_visible_in_live_query(self, api_client: AsyncClient):
        mkt_snap = await seed_market_snap(api_client, source_type="PAPER_ACTUAL", environment="paper")
        intel_id = await seed_deterministic_regime(
            api_client, mkt_snap, source_type="PAPER_ACTUAL", environment="paper"
        )

        r = await api_client.get("/v1/intelligence", params={
            "strategy_id": STRATEGY_ID,
            "typed_output_type": "MarketRegimeAssessment",
            "environment": "live",
        })
        assert r.status_code == 200
        ids = [rec["intelligence_id"] for rec in r.json()["items"]]
        assert intel_id not in ids


class TestBackendIntelligenceRead:
    """Simulate the exact GET calls alt-backend makes to consume intelligence."""

    async def test_read_latest_regime_public_observation(self, api_client: AsyncClient):
        mkt_snap = await seed_market_snap(api_client, source_type="PUBLIC_OBSERVATION", environment="paper")
        regime_id = await seed_deterministic_regime(
            api_client, mkt_snap, source_type="PUBLIC_OBSERVATION", environment="paper"
        )

        r = await api_client.get("/v1/intelligence", params={
            "strategy_id": STRATEGY_ID,
            "typed_output_type": "MarketRegimeAssessment",
            "environment": "paper",
            "exclude_expired": "true",
            "exclude_superseded": "true",
            "limit": "1",
        })
        assert r.status_code == 200
        items = r.json()["items"]
        assert len(items) >= 1
        assert items[0]["typed_output_type"] == "MarketRegimeAssessment"
        to = items[0]["typed_output"]
        assert "direction" in to
        assert "structure" in to
        assert "volatility" in to

    async def test_read_latest_ranking_excludes_superseded(self, api_client: AsyncClient):
        cand_snap = await seed_candidate_snap(
            api_client, source_type="PUBLIC_OBSERVATION", environment="paper"
        )
        det_id = await seed_deterministic_ranking(
            api_client, cand_snap, source_type="PUBLIC_OBSERVATION", environment="paper"
        )
        agent_id = await seed_agent_ranking(
            api_client, cand_snap, supersedes_id=det_id,
            source_type="PUBLIC_OBSERVATION", environment="paper"
        )

        r = await api_client.get("/v1/intelligence", params={
            "strategy_id": STRATEGY_ID,
            "typed_output_type": "CandidateRanking",
            "environment": "paper",
            "exclude_superseded": "true",
        })
        assert r.status_code == 200
        ids = [item["intelligence_id"] for item in r.json()["items"]]
        assert agent_id in ids
        assert det_id not in ids

    async def test_read_catalyst_assessment(self, api_client: AsyncClient):
        cand_snap = await seed_candidate_snap(
            api_client, source_type="PUBLIC_OBSERVATION", environment="paper"
        )
        catalyst_id = await seed_deterministic_catalyst(
            api_client, cand_snap, source_type="PUBLIC_OBSERVATION", environment="paper"
        )

        r = await api_client.get("/v1/intelligence", params={
            "strategy_id": STRATEGY_ID,
            "typed_output_type": "CatalystAssessment",
            "environment": "paper",
            "exclude_superseded": "true",
        })
        assert r.status_code == 200
        items = r.json()["items"]
        assert any(i["intelligence_id"] == catalyst_id for i in items)

        catalyst_rec = next(i for i in items if i["intelligence_id"] == catalyst_id)
        cats = catalyst_rec["typed_output"]["catalysts"]
        assert len(cats) == 2
        nvda = next(c for c in cats if c["symbol"] == "NVDA")
        assert nvda["status"] in {"CONFIRMED", "UNVERIFIED", "CONFLICTING", "NONE_FOUND", "UNKNOWN"}
        assert nvda["category"] in {
            "EARNINGS", "GUIDANCE", "SEC_FILING", "REGULATORY", "MACRO", "INDUSTRY", "OTHER"
        }

    async def test_read_ranking_symbol_order(self, api_client: AsyncClient):
        cand_snap = await seed_candidate_snap(
            api_client, source_type="PUBLIC_OBSERVATION", environment="paper"
        )
        ranking_id = await seed_deterministic_ranking(
            api_client, cand_snap, source_type="PUBLIC_OBSERVATION", environment="paper"
        )

        r = await api_client.get(f"/v1/intelligence/{ranking_id}")
        assert r.status_code == 200
        rankings = r.json()["typed_output"]["rankings"]
        nvda = next(e for e in rankings if e["symbol"] == "NVDA")
        amd = next(e for e in rankings if e["symbol"] == "AMD")
        assert nvda["contextual_rank"] < amd["contextual_rank"]


class TestSkillCoverageEndpoint:
    async def test_skill_coverage_returns_skills(self, api_client: AsyncClient):
        mkt_snap = await seed_market_snap(api_client, source_type="PUBLIC_OBSERVATION", environment="paper")
        await seed_deterministic_regime(api_client, mkt_snap, source_type="PUBLIC_OBSERVATION", environment="paper")

        r = await api_client.get("/v1/intelligence/skill-coverage", params={
            "strategy_id": STRATEGY_ID,
        })
        assert r.status_code == 200
        body = r.json()
        assert "skills" in body
        skills = body["skills"]
        names = [s["skill_name"] for s in skills]
        assert "market-regime" in names

    async def test_skill_coverage_includes_run_count(self, api_client: AsyncClient):
        mkt_snap = await seed_market_snap(api_client, source_type="PUBLIC_OBSERVATION", environment="paper")
        await seed_deterministic_regime(api_client, mkt_snap, source_type="PUBLIC_OBSERVATION", environment="paper")
        await seed_deterministic_regime(api_client, mkt_snap, source_type="PUBLIC_OBSERVATION", environment="paper")

        r = await api_client.get("/v1/intelligence/skill-coverage", params={
            "strategy_id": STRATEGY_ID,
        })
        assert r.status_code == 200
        skills = r.json()["skills"]
        regime_entry = next((s for s in skills if s["skill_name"] == "market-regime"), None)
        assert regime_entry is not None
        # API uses record_count, not run_count
        count = regime_entry.get("record_count") or regime_entry.get("run_count", 0)
        assert count >= 2


class TestGapScannerEndpoint:
    async def test_gap_scanner_returns_valid_shape(self, api_client: AsyncClient):
        r = await api_client.get("/v1/market-data/gap-scanner")
        assert r.status_code == 200
        body = r.json()
        assert "available" in body
        assert "results" in body
        assert isinstance(body["results"], list)

    async def test_gap_scanner_accepts_params(self, api_client: AsyncClient):
        r = await api_client.get("/v1/market-data/gap-scanner", params={
            "min_gap_pct": "1.5",
            "min_rvol": "2.0",
            "limit": "10",
        })
        assert r.status_code == 200


class TestAnalyticsEndpoints:
    async def test_market_analytics_returns_metrics(self, api_client: AsyncClient):
        r = await api_client.post("/v1/analytics/market", json={
            "spy_returns": [0.002, -0.001, 0.003, 0.001, 0.0015,
                            -0.0005, 0.002, 0.001, 0.003, 0.001],
            "advance": 2100,
            "decline": 950,
        })
        assert r.status_code == 200
        body = r.json()
        # Verify at least one volatility metric is present (key may vary by version)
        vol_keys = {"realized_volatility_ann", "spy_realized_vol_annualized", "realized_vol_ann"}
        assert any(k in body for k in vol_keys), f"No vol metric found in {list(body.keys())}"
        # Verify breadth or advance/decline data present
        breadth_keys = {"breadth", "advance_decline_ratio", "advancing"}
        assert any(k in body for k in breadth_keys), f"No breadth metric in {list(body.keys())}"

    async def test_ranking_analytics(self, api_client: AsyncClient):
        r = await api_client.post("/v1/analytics/ranking", json={
            "candidates": [
                {"symbol": "NVDA", "gap_pct": 2.5, "relative_volume": 3.2, "atr": 5.2},
                {"symbol": "AMD",  "gap_pct": 1.8, "relative_volume": 2.1, "atr": 3.1},
            ],
            "weights": {"gap_pct": 0.5, "relative_volume": 0.5},
        })
        assert r.status_code == 200
        body = r.json()
        assert "rankings" in body
        assert len(body["rankings"]) == 2
