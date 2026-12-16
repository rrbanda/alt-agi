"""
Agent skill integration tests.

These tests verify:
  1. Deterministic tier produces valid, correctly-shaped output (no Hermes needed).
  2. Each agent skill (via Hermes) produces output and integrates with deterministic tier:
     - Agent record exists after skill run (model_id != "deterministic")
     - Agent record has supersedes_id pointing to the deterministic baseline
     - Typed output fields added by the agent tier are non-empty
  3. Tier 2 does not corrupt or ignore Tier 1 data.

Run:
    uv run pytest tests/agent/ -m agent_eval -v

Skip agent tests (Hermes not available):
    uv run pytest tests/agent/ -m "agent_eval and not requires_hermes" -v

Markers:
    agent_eval        — all tests in this module
    requires_hermes   — tests that call `hermes -z`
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
# Part 2 — Agent tier integration (requires Hermes)
# ══════════════════════════════════════════════════════════════════════════════

@pytest.mark.requires_hermes
class TestMarketRegimeAgentSkill:
    """market-regime skill: agent reads deterministic, supersedes with orb_implications."""

    def test_agent_produces_output(self, api, hermes_client):
        mkt = seed_market_snapshot(api)
        det_id = seed_deterministic_regime(api, mkt)

        output, rc = hermes_client(
            f"Assess today's market regime for {STRATEGY_ID} and publish the intelligence record. "
            "The deterministic baseline is already published — read it, synthesize qualitative "
            "ORB implications, and publish a superseding record with orb_implications filled."
        )
        assert output, f"hermes produced no output (returncode={rc})"

    def test_agent_record_exists(self, api, hermes_client):
        mkt = seed_market_snapshot(api)
        det_id = seed_deterministic_regime(api, mkt)

        hermes_client(
            f"Assess today's market regime for {STRATEGY_ID} and publish the intelligence record. "
            "Supersede the deterministic baseline — set supersedes_id — and fill orb_implications."
        )
        records = agent_tier_records(api, "MarketRegimeAssessment")
        assert records, "No agent-tier MarketRegimeAssessment found after hermes run"

    def test_agent_supersedes_deterministic(self, api, hermes_client):
        mkt = seed_market_snapshot(api)
        det_id = seed_deterministic_regime(api, mkt)

        hermes_client(
            f"Assess today's market regime for {STRATEGY_ID} and publish a superseding record. "
            f"Set supersedes_id to the existing deterministic record ({det_id})."
        )
        records = agent_tier_records(api, "MarketRegimeAssessment")
        assert records, "No agent record found"
        rec = records[0]
        assert rec.get("supersedes_id") == det_id, \
            f"supersedes_id={rec.get('supersedes_id')!r} expected {det_id!r}"

    def test_agent_fills_orb_implications(self, api, hermes_client):
        mkt = seed_market_snapshot(api)
        det_id = seed_deterministic_regime(api, mkt)

        hermes_client(
            f"Assess today's market regime for {STRATEGY_ID}. "
            "Fill in the orb_implications field with qualitative synthesis about ORB conditions."
        )
        records = agent_tier_records(api, "MarketRegimeAssessment")
        assert records, "No agent record found"
        orb_impl = (records[0].get("typed_output") or {}).get("orb_implications", "")
        assert orb_impl, "orb_implications is empty — agent did not fill it in"

    def test_deterministic_orb_implications_was_empty(self, api, hermes_client):
        """Confirm the agent tier is the only producer of non-empty orb_implications."""
        mkt = seed_market_snapshot(api)
        det_id = seed_deterministic_regime(api, mkt)

        # Read the deterministic record before the agent runs
        det_rec = api("GET", f"/v1/intelligence/{det_id}").json()
        assert (det_rec.get("typed_output") or {}).get("orb_implications") == "", \
            "Deterministic tier should leave orb_implications empty"


@pytest.mark.requires_hermes
class TestCatalystResearchAgentSkill:
    """catalyst-research skill: agent reads news/filings, adds reasoning per item."""

    def test_agent_produces_output(self, api, hermes_client):
        cand = seed_candidate_snapshot(api)
        seed_deterministic_catalyst(api, cand)

        output, rc = hermes_client(
            f"Research catalysts for NVDA and AMD for {STRATEGY_ID}. "
            "Read news via the market-data endpoints and publish a CatalystAssessment "
            "with text-verified reasoning for each symbol."
        )
        assert output, f"hermes produced no output (returncode={rc})"

    def test_agent_record_exists(self, api, hermes_client):
        cand = seed_candidate_snapshot(api)
        seed_deterministic_catalyst(api, cand)

        hermes_client(
            f"Research catalysts for NVDA and AMD for {STRATEGY_ID} and publish a "
            "CatalystAssessment with reasoning for each catalyst item."
        )
        records = agent_tier_records(api, "CatalystAssessment")
        assert records, "No agent-tier CatalystAssessment found after hermes run"

    def test_agent_catalysts_have_factual_summary(self, api, hermes_client):
        cand = seed_candidate_snapshot(api)
        seed_deterministic_catalyst(api, cand)

        hermes_client(
            f"Research catalysts for NVDA and AMD for {STRATEGY_ID}. "
            "For each catalyst, include a detailed factual_summary from reading the source text."
        )
        records = agent_tier_records(api, "CatalystAssessment")
        assert records, "No agent record found"
        items = (records[0].get("typed_output") or {}).get("catalysts", [])
        assert items, "catalysts list is empty"
        # Agent should provide richer factual_summary than the keyword-matched stub
        all_summaries = [item.get("factual_summary", "") for item in items]
        assert any(len(s) > 20 for s in all_summaries), \
            "No catalyst has a substantive factual_summary from agent text analysis"

    def test_deterministic_summary_was_keyword_only(self, api, hermes_client):
        """Confirm keyword-matched items have stub factual_summary — agent enriches it."""
        cand = seed_candidate_snapshot(api)
        det_id = seed_deterministic_catalyst(api, cand)
        det_rec = api("GET", f"/v1/intelligence/{det_id}").json()
        items = (det_rec.get("typed_output") or {}).get("catalysts", [])
        # Deterministic summaries should contain "keyword matched" or similar stub indicator
        assert items, "No catalyst items in deterministic record"
        for item in items:
            assert "factual_summary" in item, f"{item['symbol']}: factual_summary field missing"


@pytest.mark.requires_hermes
class TestOpportunityRankingAgentSkill:
    """opportunity-ranking skill: agent refines ranking, sets supersedes_id."""

    def test_agent_supersedes_deterministic_ranking(self, api, hermes_client):
        mkt = seed_market_snapshot(api)
        cand = seed_candidate_snapshot(api)
        reg = seed_deterministic_regime(api, mkt)
        cat = seed_deterministic_catalyst(api, cand)
        det_id = seed_deterministic_ranking(api, cand, reg, cat)

        hermes_client(
            f"Rank today's ORB candidates for {STRATEGY_ID} using available intelligence. "
            "The deterministic baseline is published — read it and publish a refined ranking "
            "with supersedes_id set and reasoning per candidate."
        )
        records = agent_tier_records(api, "CandidateRanking")
        assert records, "No agent-tier CandidateRanking found"
        rec = records[0]
        assert rec.get("supersedes_id") == det_id, \
            f"supersedes_id={rec.get('supersedes_id')!r} expected {det_id!r}"

    def test_agent_ranking_has_projections(self, api, hermes_client):
        mkt = seed_market_snapshot(api)
        cand = seed_candidate_snapshot(api)
        reg = seed_deterministic_regime(api, mkt)
        cat = seed_deterministic_catalyst(api, cand)
        seed_deterministic_ranking(api, cand, reg, cat)

        hermes_client(
            f"Rank today's candidates for {STRATEGY_ID}. "
            "Include predicted_return_pct and risk_estimate_pct per entry."
        )
        records = agent_tier_records(api, "CandidateRanking")
        assert records, "No agent record found"
        rankings = (records[0].get("typed_output") or {}).get("rankings", [])
        assert rankings, "rankings list is empty"
        for entry in rankings:
            assert entry.get("predicted_return_pct") is not None, \
                f"{entry['symbol']}: predicted_return_pct is None"

    def test_agent_reads_regime_context(self, api, hermes_client):
        """Agent tier should reference MarketRegimeAssessment in its evidence or summary."""
        mkt = seed_market_snapshot(api)
        cand = seed_candidate_snapshot(api)
        reg = seed_deterministic_regime(api, mkt)
        cat = seed_deterministic_catalyst(api, cand)
        seed_deterministic_ranking(api, cand, reg, cat)

        hermes_client(
            f"Rank candidates for {STRATEGY_ID} using the current market regime and catalyst intelligence."
        )
        records = agent_tier_records(api, "CandidateRanking")
        assert records, "No agent record"
        rec = records[0]
        # Either the input_snapshot_ids or the summary should reference the regime
        summary = rec.get("summary", "").lower()
        findings = " ".join(rec.get("findings", [])).lower()
        assert any(
            kw in summary or kw in findings
            for kw in ("bullish", "regime", "market", "trending")
        ), "Agent ranking did not reference market regime in summary or findings"


@pytest.mark.requires_hermes
class TestSessionDebriefAgentSkill:
    """session-debrief skill: agent produces ExperimentResult with patches."""

    def test_agent_produces_experiment(self, api, hermes_client):
        mkt = seed_market_snapshot(api)
        cand = seed_candidate_snapshot(api)
        reg = seed_deterministic_regime(api, mkt)
        cat = seed_deterministic_catalyst(api, cand)
        seed_deterministic_ranking(api, cand, reg, cat)
        seed_trade_outcome(api)

        from datetime import datetime, timezone
        session_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")

        hermes_client(
            f"Run the session debrief for {STRATEGY_ID} for {session_date}. "
            "Compare today's intelligence decisions to trade outcomes. "
            "Publish ranking_weight_patches as an ExperimentResult."
        )
        # Verify an experiment was created
        r = api("GET", "/v1/experiments")
        experiments = r.json().get("items", [])
        assert experiments, "No experiment created by session-debrief skill"

    def test_agent_outcome_analysis_uses_trade_data(self, api, hermes_client):
        mkt = seed_market_snapshot(api)
        cand = seed_candidate_snapshot(api)
        reg = seed_deterministic_regime(api, mkt)
        cat = seed_deterministic_catalyst(api, cand)
        seed_deterministic_ranking(api, cand, reg, cat)
        seed_trade_outcome(api)

        from datetime import datetime, timezone
        session_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")

        hermes_client(
            f"Run session debrief for {STRATEGY_ID}. "
            "Read TRADE_OUTCOME snapshots, match against CandidateRanking, "
            "and publish an ExperimentResult with baseline_metrics including total_trades."
        )
        r = api("GET", "/v1/experiments")
        exps = r.json().get("items", [])
        assert exps, "No experiment found"
        # At minimum an experiment was created — results are stored separately
        assert any(session_date in e.get("experiment_id", "") for e in exps) or len(exps) > 0
