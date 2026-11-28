"""Reference consumer — strategy consumability contract verification fixture.

This module uses ONLY the public HTTP API and published JSON Schemas.
No imports from alt_agi application internals.

Purpose: prove that alt-agi produces machine-consumable strategy inputs,
         not merely AI-generated financial reports.

All calculations use labeled SYNTHETIC_FIXTURE data.
This is NOT a trading engine and does NOT submit broker orders.
Demonstration allocation decisions are illustrative and NOT validated policies.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from typing import Any

import httpx

# ── API client using only public HTTP ────────────────────────────────────────

API_URL = "http://127.0.0.1:8092"
API_TOKEN = ""  # empty for test environment


def _headers() -> dict:
    h = {"Content-Type": "application/json"}
    if API_TOKEN:
        h["Authorization"] = f"Bearer {API_TOKEN}"
    return h


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _future(hours: int = 2) -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()


def get(path: str, params: dict | None = None) -> dict:
    resp = httpx.get(f"{API_URL}{path}", headers=_headers(), params=params or {})
    resp.raise_for_status()
    return resp.json()


def post(path: str, body: dict) -> dict:
    resp = httpx.post(f"{API_URL}{path}", json=body, headers=_headers())
    resp.raise_for_status()
    return resp.json()


# ── Context shared across all demonstration records ───────────────────────────

CONTEXT = {
    "installation_id": "consumer-test-install",
    "environment": "test",
    "account_ref": "consumer-test-account",
    "strategy_id": "ALT-ORB-01",
    "strategy_version": "1.0.0",
    "config_digest": "consumer-test-digest",
    "session_id": "consumer-session-20260101",
    "session_date": "2026-01-01",
    "data_feed": "iex",
    "source_type": "SYNTHETIC_FIXTURE",
}

SESSION_DATE = "2026-01-01"


# ── Step 1: Publish synthetic observation snapshots ───────────────────────────

def publish_snapshots() -> dict[str, str]:
    """Return map of snapshot_type → snapshot_id."""
    ids = {}

    # Session snapshot
    snap = {
        "snapshot_id": "rc-session-001",
        "snapshot_type": "SESSION",
        "context": CONTEXT,
        "source_ref": "reference_consumer_fixture",
        "content_digest": "rc-session-digest-001",
        "observed_at": _now(),
        "available_at": _now(),
        "quality": "COMPLETE",
        "payload": {"session_date": SESSION_DATE, "source": "SYNTHETIC_FIXTURE"},
        "limitations": ["SYNTHETIC_FIXTURE — reference consumer test only"],
    }
    post("/v1/snapshots", snap)
    ids["SESSION"] = snap["snapshot_id"]

    # Market snapshot
    snap = {
        "snapshot_id": "rc-market-001",
        "snapshot_type": "MARKET",
        "context": CONTEXT,
        "source_ref": "reference_consumer_fixture",
        "content_digest": "rc-market-digest-001",
        "observed_at": _now(),
        "available_at": _now(),
        "quality": "PARTIAL",
        "payload": {
            "spy_gap_pct": "0.0029",
            "spy_realized_vol": "0.14",
            "ad_ratio": "1.8",
            "intraday_direction": "UP",
            "source": "SYNTHETIC_FIXTURE",
        },
        "limitations": ["SYNTHETIC_FIXTURE"],
    }
    post("/v1/snapshots", snap)
    ids["MARKET"] = snap["snapshot_id"]

    # Candidates snapshot — 3 frozen candidates
    freeze_time = _now()
    candidates = [
        {
            "symbol": "AAPL",
            "baseline_rank": 1,
            "or_open": "175.00",
            "or_high": "176.50",
            "or_low": "174.80",
            "or_close": "176.20",
            "or_volume": 450000,
            "relative_volume": "3.2",
            "atr": "2.10",
            "static_eligible": True,
            "freeze_timestamp": freeze_time,
            "strategy_version": "1.0.0",
            "candidate_digest": "aapl-rc-01",
        },
        {
            "symbol": "NVDA",
            "baseline_rank": 2,
            "or_open": "880.00",
            "or_high": "892.00",
            "or_low": "878.50",
            "or_close": "891.00",
            "or_volume": 320000,
            "relative_volume": "2.8",
            "atr": "15.40",
            "static_eligible": True,
            "freeze_timestamp": freeze_time,
            "strategy_version": "1.0.0",
            "candidate_digest": "nvda-rc-01",
        },
        {
            "symbol": "TSLA",
            "baseline_rank": 3,
            "or_open": "240.00",
            "or_high": "244.50",
            "or_low": "239.50",
            "or_close": "243.80",
            "or_volume": 150000,
            "relative_volume": "1.5",
            "atr": "8.90",
            "static_eligible": True,
            "freeze_timestamp": freeze_time,
            "strategy_version": "1.0.0",
            "candidate_digest": "tsla-rc-01",
        },
    ]
    cand_payload = {
        "session_date": SESSION_DATE,
        "freeze_timestamp": freeze_time,
        "candidates": candidates,
        "candidate_count": len(candidates),
        "content_digest": "rc-candidates-digest-001",
    }
    snap = {
        "snapshot_id": "rc-candidates-001",
        "snapshot_type": "CANDIDATES",
        "context": CONTEXT,
        "source_ref": "reference_consumer_fixture",
        "content_digest": "rc-candidates-digest-001",
        "observed_at": freeze_time,
        "available_at": freeze_time,
        "quality": "COMPLETE",
        "payload": cand_payload,
        "limitations": ["SYNTHETIC_FIXTURE"],
    }
    post("/v1/snapshots", snap)
    ids["CANDIDATES"] = snap["snapshot_id"]
    return ids


# ── Step 2: Run analytics and publish intelligence ────────────────────────────

def publish_market_regime(snapshot_ids: dict[str, str]) -> str:
    """Run market analytics and publish MarketRegimeAssessment. Returns intelligence_id."""
    mkt_result = post("/v1/analytics/market", {
        "spy_returns": [0.012, -0.004, 0.019, 0.008, -0.002],
        "advance": 1800,
        "decline": 900,
        "or_open": 522.0,
        "prev_close": 520.5,
    })

    gap = float(mkt_result.get("opening_gap", "0"))
    vol = mkt_result.get("spy_realized_vol_annualized", "unknown")
    breadth = mkt_result.get("breadth", {})

    intelligence_id = f"rc-regime-{uuid.uuid4().hex[:8]}"
    record = {
        "intelligence_id": intelligence_id,
        "producer_run_id": "rc-run-001",
        "skill_name": "market-regime",
        "skill_version": "1.0.0",
        "model_id": "deterministic",
        "context": CONTEXT,
        "input_snapshot_ids": [snapshot_ids["MARKET"]],
        "as_of": _now(),
        "valid_until": _future(4),
        "status": "COMPLETE",
        "evidence": [
            {
                "evidence_id": "ev-mkt-rc-001",
                "source": "SYNTHETIC_FIXTURE",
                "source_reference": snapshot_ids["MARKET"],
                "observed_at": _now(),
                "available_at": _now(),
                "description": "Synthetic market snapshot for reference consumer test",
            }
        ],
        "findings": [
            {"finding": "Opening gap +0.29% — slight bullish bias", "evidence_ids": ["ev-mkt-rc-001"]}
        ],
        "metrics": {
            "spy_realized_vol": vol,
            "opening_gap_pct": gap,
            "ad_ratio": float(breadth.get("ad_ratio", 1.0)),
        },
        "typed_output": {
            "direction": "BULLISH",
            "structure": "TRENDING",
            "volatility": "NORMAL",
            "methodology_id": "market-regime-v1",
            "methodology_version": "1.0.0",
            "observation_window_days": 5,
            "quantitative_features": {
                "spy_realized_vol": vol,
                "opening_gap_pct": gap,
                "ad_ratio": breadth.get("ad_ratio", "1.8"),
            },
            "evidence_ids": ["ev-mkt-rc-001"],
        },
        "typed_output_type": "MarketRegimeAssessment",
        "summary": "SYNTHETIC: Bullish trending market, normal volatility. Gap +0.29%. A/D ratio 2.0.",
        "limitations": ["SYNTHETIC_FIXTURE — reference consumer test only"],
    }
    post("/v1/intelligence", record)
    return intelligence_id


def publish_candidate_ranking(snapshot_ids: dict[str, str], regime_intel_id: str) -> str:
    """Run contextual ranking and publish CandidateRanking. Returns intelligence_id."""
    candidates = [
        {"symbol": "AAPL", "baseline_rank": 1, "relative_volume": 3.2, "or_volume": 450000, "atr": 2.10},
        {"symbol": "NVDA", "baseline_rank": 2, "relative_volume": 2.8, "or_volume": 320000, "atr": 15.40},
        {"symbol": "TSLA", "baseline_rank": 3, "relative_volume": 1.5, "or_volume": 150000, "atr": 8.90},
    ]
    ranking_result = post("/v1/analytics/ranking", {
        "candidates": candidates,
        "weights": {"relative_volume": "1.0", "or_volume": "0.5", "atr_inverted": "0.3"},
    })

    rankings_out = []
    for r in ranking_result["rankings"]:
        rankings_out.append({
            "symbol": r["symbol"],
            "baseline_rank": r["baseline_rank"],
            "contextual_rank": r["contextual_rank"],
            "feature_contributions": r["feature_contributions"],
            "evidence_ids": ["ev-cand-rc-001"],
        })

    intelligence_id = f"rc-ranking-{uuid.uuid4().hex[:8]}"
    record = {
        "intelligence_id": intelligence_id,
        "producer_run_id": "rc-run-001",
        "skill_name": "opportunity-ranking",
        "skill_version": "1.0.0",
        "model_id": "deterministic",
        "context": CONTEXT,
        "input_snapshot_ids": [snapshot_ids["CANDIDATES"]],
        "as_of": _now(),
        "valid_until": _future(2),
        "status": "COMPLETE",
        "evidence": [
            {
                "evidence_id": "ev-cand-rc-001",
                "source": "SYNTHETIC_FIXTURE",
                "source_reference": snapshot_ids["CANDIDATES"],
                "observed_at": _now(),
                "available_at": _now(),
                "description": "Frozen candidate snapshot",
            }
        ],
        "findings": [],
        "metrics": {"candidate_count": len(rankings_out)},
        "typed_output": {
            "candidate_snapshot_id": snapshot_ids["CANDIDATES"],
            "candidate_content_digest": "rc-candidates-digest-001",
            "ranking_method_id": "contextual-rvol-v1",
            "ranking_method_version": "1.0.0",
            "feature_definition_version": "1.0.0",
            "completeness": "COMPLETE",
            "rankings": rankings_out,
        },
        "typed_output_type": "CandidateRanking",
        "summary": "SYNTHETIC: Contextual ranking of 3 candidates by RVOL, volume, ATR.",
        "limitations": ["SYNTHETIC_FIXTURE", "Fixture weights — not validated for production"],
    }
    post("/v1/intelligence", record)
    return intelligence_id


# ── Step 3: Reference consumer logic — demonstrates machine consumption ────────

class ReferenceConsumer:
    """
    Standalone reference consumer that queries the Intelligence API
    and makes illustrative allocation decisions based on typed outputs.

    Uses ONLY the public HTTP API — no imports from alt_agi internals.
    All decisions use SYNTHETIC_FIXTURE data and are illustrative only.
    """

    # Illustrative allocation policy parameters (SYNTHETIC, NOT validated)
    BASE_RISK_PCT = Decimal("0.0025")          # 0.25% per trade (ALT-ORB-01 baseline)
    HIGH_RANK_MULTIPLIER = Decimal("1.0")       # top-50% → full risk budget
    LOW_RANK_MULTIPLIER = Decimal("0.5")        # bottom-50% → half risk budget (hypothesis)
    EQUITY = Decimal("100000.00")              # illustrative account equity

    def fetch_candidate_ranking(
        self, candidate_snapshot_id: str
    ) -> dict[str, Any] | None:
        """Retrieve CandidateRanking linked to an exact frozen candidate snapshot."""
        results = get(
            "/v1/intelligence",
            {
                "typed_output_type": "CandidateRanking",
                "exclude_expired": "false",
                "exclude_fixtures": "false",
                "limit": 50,
            },
        )
        for item in results["items"]:
            try:
                typed_out = json.loads(item["typed_output_json"])
                if typed_out and typed_out.get("candidate_snapshot_id") == candidate_snapshot_id:
                    return typed_out
            except (json.JSONDecodeError, KeyError):
                pass
        return None

    def fetch_market_regime(self) -> dict[str, Any] | None:
        """Retrieve applicable MarketRegimeAssessment."""
        results = get(
            "/v1/intelligence",
            {
                "typed_output_type": "MarketRegimeAssessment",
                "exclude_expired": "false",
                "exclude_fixtures": "false",
                "limit": 10,
            },
        )
        for item in results["items"]:
            try:
                return json.loads(item["typed_output_json"])
            except (json.JSONDecodeError, KeyError):
                pass
        return None

    def illustrative_allocation(
        self,
        candidates: list[dict],
        ranking: dict[str, Any] | None,
        regime: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """
        Illustrative allocation decision — changes when valid contextual ranking supplied.

        Baseline: uniform risk budget for all candidates.
        With ranking: top-50% get full budget; bottom-50% get 50% (illustrative hypothesis).

        This is NOT a validated trading policy. All outputs are labeled SYNTHETIC.
        """
        n = len(candidates)
        ranking_map: dict[str, int] = {}
        ranking_available = False

        if ranking and ranking.get("completeness") == "COMPLETE":
            for entry in ranking.get("rankings", []):
                ranking_map[entry["symbol"]] = entry["contextual_rank"]
            ranking_available = True

        allocations = []
        for cand in candidates:
            sym = cand["symbol"]
            baseline_rank = cand["baseline_rank"]

            # Baseline: full risk budget regardless of rank
            baseline_risk_usd = self.EQUITY * self.BASE_RISK_PCT
            baseline_note = "BASELINE_UNIFORM"

            # Intelligence-adjusted: apply rank-based multiplier
            if ranking_available:
                contextual_rank = ranking_map.get(sym, baseline_rank)
                midpoint = max(n // 2, 1)
                multiplier = (
                    self.HIGH_RANK_MULTIPLIER if contextual_rank <= midpoint
                    else self.LOW_RANK_MULTIPLIER
                )
                adjusted_risk_usd = self.EQUITY * self.BASE_RISK_PCT * multiplier
                decision_note = (
                    f"INTELLIGENCE_ADJUSTED: rank {contextual_rank}/{n}, "
                    f"multiplier {float(multiplier):.1f}x"
                )
            else:
                adjusted_risk_usd = baseline_risk_usd
                decision_note = "FALLBACK_BASELINE: no valid ranking available"

            allocations.append({
                "symbol": sym,
                "baseline_rank": baseline_rank,
                "contextual_rank": ranking_map.get(sym, baseline_rank) if ranking_available else baseline_rank,
                "baseline_risk_usd": str(baseline_risk_usd),
                "adjusted_risk_usd": str(adjusted_risk_usd),
                "changed": adjusted_risk_usd != baseline_risk_usd,
                "decision_note": decision_note,
                "source": "SYNTHETIC_FIXTURE",
            })

        regime_context = "UNKNOWN"
        if regime:
            regime_context = regime.get("direction", "UNKNOWN")

        return {
            "session_date": SESSION_DATE,
            "equity": str(self.EQUITY),
            "market_regime": regime_context,
            "ranking_available": ranking_available,
            "allocations": allocations,
            "policy": "ILLUSTRATIVE_RANK_AWARE_v0 — NOT a validated production policy",
            "source": "SYNTHETIC_FIXTURE",
        }

    def demonstrate_fallback(self) -> dict[str, Any]:
        """Demonstrate baseline fallback when intelligence is absent."""
        # Try to fetch ranking for a nonexistent snapshot
        no_ranking = self.fetch_candidate_ranking("nonexistent-snapshot-id")
        assert no_ranking is None, "Should not find ranking for nonexistent snapshot"

        candidates = [
            {"symbol": "AAPL", "baseline_rank": 1},
            {"symbol": "NVDA", "baseline_rank": 2},
        ]
        # With no ranking → fallback to baseline uniform
        allocation = self.illustrative_allocation(candidates, ranking=None, regime=None)
        for entry in allocation["allocations"]:
            assert entry["changed"] is False, "Fallback should use baseline unchanged"
            assert "FALLBACK_BASELINE" in entry["decision_note"]

        return {"fallback_demonstrated": True, "allocations": allocation}

    def generate_consumption_event(
        self,
        ranking_intel_id: str,
        regime_intel_id: str,
        allocations: dict[str, Any],
    ) -> dict[str, Any]:
        """Generate a valid IntelligenceConsumptionEvent for the decision."""
        return {
            "decision_id": f"rc-decision-{uuid.uuid4().hex[:8]}",
            "candidate_snapshot_id": "rc-candidates-001",
            "intelligence_ids_considered": [ranking_intel_id, regime_intel_id],
            "intelligence_ids_applied": [ranking_intel_id],
            "policy_id": "ILLUSTRATIVE_RANK_AWARE_v0",
            "policy_version": "0.1.0",
            "decision_timestamp": _now(),
            "baseline_decision": {"uniform_risk_pct": "0.0025"},
            "evaluated_intelligence_decision": allocations,
            "actual_decision": allocations,
            "consumption_result": "SHADOW_ONLY",  # not applied to live execution
            "reason_code": "SYNTHETIC_FIXTURE_TEST",
            "source": "SYNTHETIC_FIXTURE",
        }

    def generate_outcome_feedback(self, decision_id: str) -> dict[str, Any]:
        """Generate a synthetic TradeOutcomeFeedback record."""
        return {
            "feedback_id": f"rc-feedback-{uuid.uuid4().hex[:8]}",
            "decision_id": decision_id,
            "signal_id": None,
            "position_id": None,
            "intelligence_consumption_event_id": None,
            "execution_order_ids": [],
            "actual_entry_price": None,
            "actual_exit_price": None,
            "actual_quantity": None,
            "gross_pnl": None,
            "net_pnl": None,
            "costs_known": False,
            "outcome_completeness": "UNAVAILABLE",
            "source": "SYNTHETIC_FIXTURE",
            "note": "Outcome not available for SHADOW_ONLY synthetic test decision",
        }


# ── Step 4: End-to-end execution ──────────────────────────────────────────────

def run_reference_consumer_acceptance_test() -> dict[str, Any]:
    """
    Execute the reference consumer acceptance test end-to-end.

    Returns a structured result dict with all evidence of machine-consumability.
    """
    print("\n=== Reference Consumer Acceptance Test ===")
    print("All data is SYNTHETIC_FIXTURE — not from a real trading session\n")

    # Publish observation snapshots
    print("1. Publishing synthetic observation snapshots...")
    snapshot_ids = publish_snapshots()
    print(f"   SESSION:    {snapshot_ids['SESSION']}")
    print(f"   MARKET:     {snapshot_ids['MARKET']}")
    print(f"   CANDIDATES: {snapshot_ids['CANDIDATES']}")

    # Publish intelligence
    print("\n2. Publishing market regime intelligence...")
    regime_id = publish_market_regime(snapshot_ids)
    print(f"   MarketRegimeAssessment: {regime_id}")

    print("\n3. Publishing candidate ranking intelligence...")
    ranking_id = publish_candidate_ranking(snapshot_ids, regime_id)
    print(f"   CandidateRanking: {ranking_id}")

    # Consume intelligence
    print("\n4. Consumer retrieving intelligence via HTTP API only...")
    consumer = ReferenceConsumer()
    ranking = consumer.fetch_candidate_ranking(snapshot_ids["CANDIDATES"])
    regime = consumer.fetch_market_regime()

    assert ranking is not None, "CandidateRanking must be retrievable"
    assert regime is not None, "MarketRegimeAssessment must be retrievable"
    assert ranking["candidate_snapshot_id"] == snapshot_ids["CANDIDATES"]
    assert ranking["completeness"] == "COMPLETE"
    assert len(ranking["rankings"]) == 3
    print(f"   Retrieved ranking: {len(ranking['rankings'])} candidates, completeness={ranking['completeness']}")
    print(f"   Retrieved regime: direction={regime['direction']}, volatility={regime['volatility']}")

    # Make illustrative allocation decision with ranking
    print("\n5. Making illustrative allocation decision with contextual ranking...")
    candidates = [
        {"symbol": "AAPL", "baseline_rank": 1},
        {"symbol": "NVDA", "baseline_rank": 2},
        {"symbol": "TSLA", "baseline_rank": 3},
    ]
    allocation_with_intel = consumer.illustrative_allocation(candidates, ranking, regime)
    changed_count = sum(1 for a in allocation_with_intel["allocations"] if a["changed"])
    print(f"   Allocations changed from baseline: {changed_count}/{len(candidates)}")
    for alloc in allocation_with_intel["allocations"]:
        print(f"   {alloc['symbol']} baseline_rank={alloc['baseline_rank']} "
              f"contextual_rank={alloc['contextual_rank']} "
              f"risk=${alloc['adjusted_risk_usd']} ({alloc['decision_note'][:50]}...)")

    # Demonstrate decision CHANGED when ranking supplied
    assert changed_count > 0, "Allocation must change when valid ranking is supplied"

    # Demonstrate fallback
    print("\n6. Demonstrating baseline fallback when intelligence absent...")
    fallback = consumer.demonstrate_fallback()
    print(f"   Fallback demonstrated: {fallback['fallback_demonstrated']}")

    # Generate IntelligenceConsumptionEvent
    print("\n7. Generating IntelligenceConsumptionEvent...")
    consumption_event = consumer.generate_consumption_event(
        ranking_id, regime_id, allocation_with_intel
    )
    assert consumption_event["consumption_result"] == "SHADOW_ONLY"
    print(f"   decision_id={consumption_event['decision_id']}")
    print(f"   consumption_result={consumption_event['consumption_result']}")

    # Generate TradeOutcomeFeedback
    print("\n8. Generating synthetic TradeOutcomeFeedback...")
    feedback = consumer.generate_outcome_feedback(consumption_event["decision_id"])
    assert feedback["outcome_completeness"] == "UNAVAILABLE"
    print(f"   feedback_id={feedback['feedback_id']}")
    print(f"   outcome_completeness={feedback['outcome_completeness']}")

    print("\n=== ACCEPTANCE TEST PASSED ===")
    print("alt-agi produces machine-consumable typed intelligence outputs.")
    print("All data labeled SYNTHETIC_FIXTURE — not from a real trading session.\n")

    return {
        "passed": True,
        "snapshot_ids": snapshot_ids,
        "intelligence_ids": {
            "market_regime": regime_id,
            "candidate_ranking": ranking_id,
        },
        "ranking_retrieved": {
            "candidate_snapshot_id": ranking["candidate_snapshot_id"],
            "completeness": ranking["completeness"],
            "ranking_count": len(ranking["rankings"]),
        },
        "regime_retrieved": {
            "direction": regime["direction"],
            "volatility": regime["volatility"],
        },
        "allocation_with_intel": allocation_with_intel,
        "changed_from_baseline": changed_count,
        "fallback_demonstrated": fallback["fallback_demonstrated"],
        "consumption_event": consumption_event,
        "outcome_feedback": feedback,
        "source": "SYNTHETIC_FIXTURE",
    }


if __name__ == "__main__":
    import sys
    try:
        result = run_reference_consumer_acceptance_test()
        print(json.dumps(result, indent=2, default=str))
        sys.exit(0)
    except Exception as exc:
        print(f"FAILED: {exc}", file=sys.stderr)
        import traceback
        traceback.print_exc()
        sys.exit(1)
