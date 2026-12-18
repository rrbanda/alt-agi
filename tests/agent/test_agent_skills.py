"""
Agent skill integration tests.

Part 1 — deterministic tier output (no agent): seeded records are API-readable and
         schema-correct.
Part 2 — real Hermes gateway (requires_hermes): alt-agi starts a run via
         POST /v1/agent/runs with the skill text in the run instructions; Hermes uses the
         alt-agi MCP tools. Assertions are on alt-agi's own ledger and records:
           - the run is verified (completed, skill loaded, records produced)
           - every produced record carries producer_run_id = the alt-agi run id
           - agent records are advisory (AdvisoryAnalysis / experiments) and never
             supersede deterministic records
See tests/agent/conftest.py for gateway setup.

Run:
    uv run pytest tests/agent/ -m agent_eval -v
    uv run pytest tests/agent/ -m "agent_eval and not requires_hermes" -v
"""
import pytest

from tests.agent.conftest import (
    STRATEGY_ID,
    agent_tier_records,
    get_intelligence,
    seed_candidate_snapshot,
    seed_deterministic_catalyst,
    seed_deterministic_ranking,
    seed_deterministic_regime,
    seed_market_snapshot,
    seed_trade_outcome,
)

pytestmark = pytest.mark.agent_eval


# ══════════════════════════════════════════════════════════════════════════════
# Part 1 — Deterministic tier output (no Hermes)
# ══════════════════════════════════════════════════════════════════════════════

class TestDeterministicOutputs:
    """Verify seeded deterministic records are API-readable and schema-correct."""

    def test_market_regime_readable(self, api):
        mkt = seed_market_snapshot(api)
        intel_id = seed_deterministic_regime(api, mkt)
        r = api("GET", f"/v1/intelligence/{intel_id}")
        assert r.status_code == 200
        rec = r.json()
        assert rec["model_id"] == "deterministic"
        assert rec["status"] == "COMPLETE"
        assert rec["typed_output_type"] == "MarketRegimeAssessment"

    def test_market_regime_has_new_fields(self, api):
        mkt = seed_market_snapshot(api)
        intel_id = seed_deterministic_regime(api, mkt)
        rec = api("GET", f"/v1/intelligence/{intel_id}").json()
        to = rec["typed_output"]
        assert "tail_scenarios" in to, "tail_scenarios field missing from MarketRegimeAssessment"
        assert "orb_implications" in to, "orb_implications field missing from MarketRegimeAssessment"
        assert isinstance(to["tail_scenarios"], list)
        # orb_implications is empty string from deterministic tier — that's correct
        assert to["orb_implications"] == ""

    def test_candidate_ranking_has_projections(self, api):
        mkt = seed_market_snapshot(api)
        cand = seed_candidate_snapshot(api)
        reg = seed_deterministic_regime(api, mkt)
        cat = seed_deterministic_catalyst(api, cand)
        rank_id = seed_deterministic_ranking(api, cand, reg, cat)
        rec = api("GET", f"/v1/intelligence/{rank_id}").json()
        to = rec["typed_output"]
        assert "rankings" in to
        for entry in to["rankings"]:
            assert entry.get("predicted_return_pct") is not None, \
                f"{entry['symbol']}: predicted_return_pct is None"
            assert entry.get("risk_estimate_pct") is not None, \
                f"{entry['symbol']}: risk_estimate_pct is None"

    def test_catalyst_assessment_has_items(self, api):
        cand = seed_candidate_snapshot(api)
        intel_id = seed_deterministic_catalyst(api, cand)
        rec = api("GET", f"/v1/intelligence/{intel_id}").json()
        to = rec["typed_output"]
        assert "catalysts" in to
        assert len(to["catalysts"]) >= 1

    def test_deterministic_regime_not_returned_as_agent_record(self, api):
        mkt = seed_market_snapshot(api)
        seed_deterministic_regime(api, mkt)
        agent_records = agent_tier_records(api, "MarketRegimeAssessment")
        # All records returned by the API should be from this test only;
        # since we only seeded deterministic, there should be no agent records.
        for rec in agent_records:
            # If a previous test produced agent records, they'd appear here.
            # Only fail if the model_id is explicitly "deterministic" in the agent list.
            assert rec["model_id"] != "deterministic", \
                "Deterministic record incorrectly appeared in agent tier filter"

    def test_execution_analytics_market_impact(self, api):
        r = api("POST", "/v1/analytics/execution", json={
            "orders": [],
            "participation_rate": 0.005,
            "daily_volatility_pct": 0.02,
        })
        assert r.status_code == 200
        body = r.json()
        assert "market_impact_estimate_bps" in body
        impact = float(body["market_impact_estimate_bps"])
        assert 5.0 < impact < 15.0, f"Unexpected market impact: {impact} bps"

    def test_execution_analytics_market_impact_zero_participation(self, api):
        r = api("POST", "/v1/analytics/execution", json={
            "orders": [],
            "participation_rate": 0.0,
            "daily_volatility_pct": 0.02,
        })
        assert r.status_code == 200
        body = r.json()
        assert float(body["market_impact_estimate_bps"]) == 0.0

    def test_analytics_performance_sortino(self, api):
        r = api("POST", "/v1/analytics/performance", json={
            "returns": [0.02, -0.01, 0.015, 0.03, -0.005, 0.01, 0.025, -0.008],
            "risk_free_rate": 0.05,
            "periods_per_year": 252,
        })
        assert r.status_code == 200
        body = r.json()
        assert "sortino_ratio" in body
        assert body["sortino_ratio"] is not None


# ══════════════════════════════════════════════════════════════════════════════
# Part 2 — Real Hermes gateway (advisory agent tier, off the order path)
# ══════════════════════════════════════════════════════════════════════════════

def _session_date() -> str:
    from datetime import datetime
    from zoneinfo import ZoneInfo
    return datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")


def _assert_advisory_provenance(api, row: dict) -> list[dict]:
    assert row["status"] == "completed", row
    assert row["skill_loaded"] is True, row
    assert row["verified"] is True, row
    records = []
    for rid in row["produced_record_ids"]:
        if rid.startswith("experiment"):
            continue
        rec = api("GET", f"/v1/intelligence/{rid}").json()
        assert rec["producer_run_id"] == row["run_id"]
        assert rec["produced_by"] == "hermes"
        assert rec["model_id"] != "deterministic"
        assert not rec.get("supersedes_id"), "agent records never supersede"
        assert rec["typed_output_type"] in ("AdvisoryAnalysis", "ExecutionAnalysis")
        records.append(rec)
    return records


@pytest.mark.requires_hermes
class TestSessionDebriefOnRealGateway:
    def test_debrief_is_verified_and_advisory(self, api, agent_run):
        mkt = seed_market_snapshot(api)
        cand = seed_candidate_snapshot(api)
        reg = seed_deterministic_regime(api, mkt)
        cat = seed_deterministic_catalyst(api, cand)
        rank = seed_deterministic_ranking(api, cand, reg, cat)
        seed_trade_outcome(api)

        row = agent_run("session-debrief", {"session_date": _session_date(),
                                            "strategy_id": STRATEGY_ID, "environment": "paper"})
        records = _assert_advisory_provenance(api, row)
        assert records, "debrief produced no advisory record"
        assert any(r["typed_output"]["analysis_kind"] == "SESSION_DEBRIEF" for r in records)
        # deterministic records are untouched and still current
        for det_id in (reg, cat, rank):
            det = api("GET", f"/v1/intelligence/{det_id}").json()
            assert det["model_id"] == "deterministic"


@pytest.mark.requires_hermes
class TestRegimeReviewOnRealGateway:
    def test_review_uses_public_scope(self, api, agent_run):
        mkt = seed_market_snapshot(api)
        seed_deterministic_regime(api, mkt)
        row = agent_run("regime-review", {"session_date": _session_date(), "strategy_id": STRATEGY_ID})
        records = _assert_advisory_provenance(api, row)
        assert all(r["context"]["source_type"] == "PUBLIC_OBSERVATION" for r in records)
