"""
Pre-session intelligence pipeline workflow tests.

Covers the full sequence: publish snapshots → deterministic intelligence →
agent superseding → verify consumer sees agent record (not deterministic).
"""
from __future__ import annotations

import pytest
import pytest_asyncio
from httpx import AsyncClient

from tests.workflows.conftest import (
    STRATEGY_ID,
    seed_market_snap,
    seed_candidate_snap,
    seed_deterministic_regime,
    seed_deterministic_catalyst,
    seed_deterministic_ranking,
    seed_agent_ranking,
)

pytestmark = pytest.mark.asyncio


class TestSnapshotPublishing:
    async def test_market_snapshot_accepted(self, api_client: AsyncClient):
        snap_id = await seed_market_snap(api_client)
        r = await api_client.get(f"/v1/snapshots/{snap_id}")
        assert r.status_code == 200
        body = r.json()
        assert body["snapshot_id"] == snap_id
        assert body["snapshot_type"] == "MARKET"

    async def test_candidate_snapshot_accepted(self, api_client: AsyncClient):
        snap_id = await seed_candidate_snap(api_client)
        r = await api_client.get(f"/v1/snapshots/{snap_id}")
        assert r.status_code == 200
        body = r.json()
        assert body["snapshot_id"] == snap_id
        assert body["snapshot_type"] == "CANDIDATES"
        payload = body["payload"]
        assert len(payload["candidates"]) == 2
        symbols = {c["symbol"] for c in payload["candidates"]}
        assert symbols == {"NVDA", "AMD"}

    async def test_duplicate_snapshot_is_idempotent(self, api_client: AsyncClient):
        from tests.workflows.conftest import _past, _now, _ctx
        body = {
            "snapshot_id": "wf-mkt-dup",
            "snapshot_type": "MARKET",
            "context": _ctx(),
            "source_ref": "yahoo-wf",
            "observed_at": _past(10),
            "available_at": _now(),
            "quality": "COMPLETE",
            "payload": {"spy_close": 585.0, "advance": 2100, "decline": 950},
        }
        r1 = await api_client.post("/v1/snapshots", json=body)
        assert r1.status_code == 201 and r1.json()["created"] is True
        r2 = await api_client.post("/v1/snapshots", json=body)
        assert r2.status_code in (200, 201)
        assert r2.json()["created"] is False
        assert r2.json()["canonical_digest"] == r1.json()["canonical_digest"]

    async def test_same_id_same_client_digest_different_payload_conflicts(self, api_client: AsyncClient):
        """A matching client content_digest no longer masks a changed payload."""
        from tests.workflows.conftest import _past, _now, _ctx
        body = {
            "snapshot_id": "wf-mkt-dup2",
            "snapshot_type": "MARKET",
            "context": _ctx(),
            "source_ref": "yahoo-wf",
            "content_digest": "producer-digest-1",
            "observed_at": _past(10),
            "available_at": _now(),
            "quality": "COMPLETE",
            "payload": {"spy_close": 585.0},
        }
        assert (await api_client.post("/v1/snapshots", json=body)).status_code == 201
        changed = {**body, "payload": {"spy_close": 999.0}}
        r = await api_client.post("/v1/snapshots", json=changed)
        assert r.status_code == 409
        stored = (await api_client.get("/v1/snapshots/wf-mkt-dup2")).json()
        assert stored["payload"] == {"spy_close": 585.0}
        assert stored["content_digest"] == "producer-digest-1"


class TestDeterministicIntelligence:
    async def test_market_regime_published(self, api_client: AsyncClient):
        mkt_snap = await seed_market_snap(api_client)
        regime_id = await seed_deterministic_regime(api_client, mkt_snap)

        r = await api_client.get("/v1/intelligence", params={
            "strategy_id": STRATEGY_ID,
            "typed_output_type": "MarketRegimeAssessment",
            "exclude_fixtures": "false",
        })
        assert r.status_code == 200
        records = r.json()["items"]
        ids = [rec["intelligence_id"] for rec in records]
        assert regime_id in ids

    async def test_regime_typed_output_shape(self, api_client: AsyncClient):
        mkt_snap = await seed_market_snap(api_client)
        regime_id = await seed_deterministic_regime(api_client, mkt_snap)

        r = await api_client.get(f"/v1/intelligence/{regime_id}")
        assert r.status_code == 200
        to = r.json()["typed_output"]
        assert to["direction"] in {"BULLISH", "BEARISH", "NEUTRAL", "MIXED"}
        assert to["structure"] in {"TRENDING", "RANGING", "CHOPPY", "TRANSITIONING"}
        assert to["volatility"] in {"LOW", "NORMAL", "ELEVATED", "EXTREME"}
        assert isinstance(to["tail_scenarios"], list)
        assert isinstance(to.get("orb_implications", ""), str)

    async def test_full_pre_session_chain(self, api_client: AsyncClient):
        """Market snap → regime → candidate snap → catalyst → ranking all publish cleanly."""
        mkt_snap = await seed_market_snap(api_client)
        regime_id = await seed_deterministic_regime(api_client, mkt_snap)
        cand_snap = await seed_candidate_snap(api_client)
        catalyst_id = await seed_deterministic_catalyst(api_client, cand_snap)
        ranking_id = await seed_deterministic_ranking(api_client, cand_snap)

        for intel_id in (regime_id, catalyst_id, ranking_id):
            r = await api_client.get(f"/v1/intelligence/{intel_id}")
            assert r.status_code == 200
            assert r.json()["status"] == "COMPLETE"


class TestAgentSuperseding:
    async def test_agent_record_supersedes_deterministic(self, api_client: AsyncClient):
        cand_snap = await seed_candidate_snap(api_client)
        det_id = await seed_deterministic_ranking(api_client, cand_snap)
        agent_id = await seed_agent_ranking(api_client, cand_snap, supersedes_id=det_id)

        # With exclude_superseded=true (default), only agent record visible
        r = await api_client.get("/v1/intelligence", params={
            "strategy_id": STRATEGY_ID,
            "skill_name": "opportunity-ranking",
            "exclude_fixtures": "false",
            "exclude_superseded": "true",
        })
        assert r.status_code == 200
        ids = [rec["intelligence_id"] for rec in r.json()["items"]]
        assert agent_id in ids
        assert det_id not in ids

    async def test_deterministic_visible_without_exclusion(self, api_client: AsyncClient):
        cand_snap = await seed_candidate_snap(api_client)
        det_id = await seed_deterministic_ranking(api_client, cand_snap)
        agent_id = await seed_agent_ranking(api_client, cand_snap, supersedes_id=det_id)

        # With exclude_superseded=false, both records appear
        r = await api_client.get("/v1/intelligence", params={
            "strategy_id": STRATEGY_ID,
            "skill_name": "opportunity-ranking",
            "exclude_fixtures": "false",
            "exclude_superseded": "false",
        })
        assert r.status_code == 200
        ids = [rec["intelligence_id"] for rec in r.json()["items"]]
        assert agent_id in ids
        assert det_id in ids

    async def test_agent_record_has_reasoning(self, api_client: AsyncClient):
        cand_snap = await seed_candidate_snap(api_client)
        det_id = await seed_deterministic_ranking(api_client, cand_snap)
        agent_id = await seed_agent_ranking(api_client, cand_snap, supersedes_id=det_id)

        r = await api_client.get(f"/v1/intelligence/{agent_id}")
        assert r.status_code == 200
        rankings = r.json()["typed_output"]["rankings"]
        nvda = next(e for e in rankings if e["symbol"] == "NVDA")
        assert isinstance(nvda.get("reasoning"), str)
        assert len(nvda["reasoning"]) > 0

    async def test_agent_model_id_not_deterministic(self, api_client: AsyncClient):
        cand_snap = await seed_candidate_snap(api_client)
        det_id = await seed_deterministic_ranking(api_client, cand_snap)
        agent_id = await seed_agent_ranking(api_client, cand_snap, supersedes_id=det_id)

        r = await api_client.get(f"/v1/intelligence/{agent_id}")
        assert r.status_code == 200
        assert r.json()["model_id"] != "deterministic"
