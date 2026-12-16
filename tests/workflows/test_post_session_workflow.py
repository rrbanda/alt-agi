"""
Post-session feedback loop workflow tests.

Covers: TRADE_OUTCOME snapshot publication → session-debrief inputs available
→ ExperimentResult with ranking_weight_patches → session history endpoint.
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
    seed_trade_outcome,
)

pytestmark = pytest.mark.asyncio


class TestTradeOutcomePublication:
    async def test_trade_outcome_snapshot_accepted(self, api_client: AsyncClient):
        snap_id = await seed_trade_outcome(api_client, source_type="PAPER_ACTUAL", environment="paper")
        r = await api_client.get(f"/v1/snapshots/{snap_id}")
        assert r.status_code == 200
        body = r.json()
        assert body["snapshot_type"] == "TRADE_OUTCOME"
        payload = body["payload"]
        assert len(payload["closed_trades"]) == 2
        assert any(t["symbol"] == "NVDA" for t in payload["closed_trades"])

    async def test_trade_outcome_retrievable_via_list(self, api_client: AsyncClient):
        snap_id = await seed_trade_outcome(api_client, source_type="PAPER_ACTUAL", environment="paper")
        r = await api_client.get("/v1/snapshots", params={"snapshot_type": "TRADE_OUTCOME",
                                                          "environment": "paper"})
        assert r.status_code == 200
        ids = [s["snapshot_id"] for s in r.json()["items"]]
        assert snap_id in ids
        # PAPER_ACTUAL is account-scoped: not visible to live or unscoped reads
        for params in ({"environment": "live"}, {}):
            r = await api_client.get("/v1/snapshots", params={"snapshot_type": "TRADE_OUTCOME", **params})
            assert snap_id not in [s["snapshot_id"] for s in r.json()["items"]]


def _exp_spec(exp_id: str) -> dict:
    return {
        "experiment_id": exp_id,
        "hypothesis": "Higher catalyst_boost weight improves NVDA alpha capture.",
        "baseline_strategy_id": STRATEGY_ID,
        "baseline_strategy_version": "1.0.0",
        "baseline_config_digest": "wf-digest",
        "observed_problem": "Deterministic ranking underweights confirmed catalysts.",
        "supporting_evidence": ["Session 2026-12-15: NVDA +185, AMD -42."],
        "proposed_change": "Increase catalyst_boost feature weight to 0.35.",
        "expected_mechanism": "Higher weight amplifies confirmed catalyst signal in ranking score.",
        "required_datasets": ["CandidateRanking", "CatalystAssessment", "TRADE_OUTCOME"],
        "evaluation_metrics": ["net_pnl", "win_rate", "sharpe"],
        "evaluation_periods": ["2026-11-01/2026-11-30"],
        "transaction_cost_assumptions": "1 cent/share slippage, $1 platform fee.",
        "acceptance_criteria": ["net_pnl > 0", "win_rate > 0.5"],
        "out_of_sample_methodology": "Walk-forward 30-day hold-out.",
        "created_at": _now(),
    }


class TestExperimentLifecycle:
    async def test_experiment_spec_publish(self, api_client: AsyncClient):
        exp_id = f"wf-exp-{_uid()}"
        r = await api_client.post("/v1/experiments", json=_exp_spec(exp_id))
        assert r.status_code in (200, 201), r.text
        body = r.json()
        assert body["experiment_id"] == exp_id

    async def test_experiment_result_publish(self, api_client: AsyncClient):
        exp_id = f"wf-exp-{_uid()}"
        cr = await api_client.post("/v1/experiments", json=_exp_spec(exp_id))
        assert cr.status_code in (200, 201), cr.text

        r = await api_client.post(f"/v1/experiments/{exp_id}/results", json={
            "result_id": f"wf-res-{_uid()}",
            "experiment_id": exp_id,
            "source_type": "SYNTHETIC_FIXTURE",
            "baseline_metrics": {"net_pnl": 50.0, "win_rate": 0.45},
            "variant_metrics":  {"net_pnl": 143.0, "win_rate": 0.55},
            "metrics_to_compare": ["net_pnl", "win_rate"],
            "acceptance_met": True,
            "additional_limitations": [],
        })
        assert r.status_code in (200, 201), r.text
        body = r.json()
        assert "comparison" in body

    async def test_experiment_result_retrievable(self, api_client: AsyncClient):
        exp_id = f"wf-exp-{_uid()}"
        await api_client.post("/v1/experiments", json=_exp_spec(exp_id))
        await api_client.post(f"/v1/experiments/{exp_id}/results", json={
            "result_id": f"wf-res-{_uid()}",
            "experiment_id": exp_id,
            "source_type": "SYNTHETIC_FIXTURE",
            "baseline_metrics": {"net_pnl": 10.0},
            "variant_metrics": {"net_pnl": 20.0},
        })

        r = await api_client.get(f"/v1/experiments/{exp_id}")
        assert r.status_code == 200
        body = r.json()
        assert "spec" in body
        assert body["spec"]["experiment_id"] == exp_id
        assert isinstance(body.get("results"), list)


class TestSessionDebriefInputs:
    async def test_full_post_session_data_available(self, api_client: AsyncClient):
        """Verify session-debrief inputs are all queryable after a session closes."""
        mkt_snap = await seed_market_snap(api_client)
        regime_id = await seed_deterministic_regime(api_client, mkt_snap)
        cand_snap = await seed_candidate_snap(api_client)
        catalyst_id = await seed_deterministic_catalyst(api_client, cand_snap)
        ranking_id = await seed_deterministic_ranking(api_client, cand_snap)
        trade_snap_id = await seed_trade_outcome(api_client)

        # All intelligence queryable
        for intel_id in (regime_id, catalyst_id, ranking_id):
            r = await api_client.get(f"/v1/intelligence/{intel_id}")
            assert r.status_code == 200

        # Trade outcome queryable
        r = await api_client.get(f"/v1/snapshots/{trade_snap_id}")
        assert r.status_code == 200

    async def test_session_history_records_dates(self, api_client: AsyncClient):
        mkt_snap = await seed_market_snap(api_client)
        await seed_deterministic_regime(api_client, mkt_snap)

        r = await api_client.get("/v1/session/dates", params={"strategy_id": STRATEGY_ID})
        assert r.status_code == 200
        body = r.json()
        assert "dates" in body
