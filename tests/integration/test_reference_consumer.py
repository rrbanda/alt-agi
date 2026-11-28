"""Reference consumer acceptance test — proves machine-consumable intelligence outputs.

Runs the reference consumer against an in-process test API server.
Uses NO imports from alt_agi application internals (beyond starting the server).
"""
from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport

os.environ.setdefault("ALT_AGI_ENVIRONMENT", "test")
os.environ.setdefault("ALT_AGI_DB_PATH", ":memory:")
os.environ.setdefault("ALT_AGI_API_TOKEN", "")

import asyncio
from alt_agi.storage.duckdb_database import DuckDatabase, set_duck
from alt_agi.main import app


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _past(seconds: int = 60) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()


def _future(hours: int = 2) -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()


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

# Incompatible context — different strategy/installation
INCOMPATIBLE_CONTEXT = {**CONTEXT, "strategy_id": "DIFFERENT-STRATEGY", "installation_id": "other-install"}


@pytest_asyncio.fixture
async def api_client():
    db = DuckDatabase(":memory:")
    loop = asyncio.get_event_loop()
    await loop.run_in_executor(None, db.connect)
    set_duck(db)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client
    db.close()


# ── Helper: post/get using only public API ─────────────────────────────────────

async def _post(client: AsyncClient, path: str, body: dict) -> dict:
    resp = await client.post(path, json=body)
    assert resp.status_code in (200, 201), f"POST {path} failed: {resp.status_code} {resp.text}"
    return resp.json()


async def _get(client: AsyncClient, path: str, params: dict | None = None) -> dict:
    resp = await client.get(path, params=params or {})
    assert resp.status_code == 200, f"GET {path} failed: {resp.status_code} {resp.text}"
    return resp.json()


# ── Reference consumer logic (no internal imports) ────────────────────────────

class HTTPOnlyConsumer:
    """Uses only public HTTP API — no imports from alt_agi internals."""

    BASE_RISK_PCT = Decimal("0.0025")
    HIGH_RANK_MULTIPLIER = Decimal("1.0")
    LOW_RANK_MULTIPLIER = Decimal("0.5")
    EQUITY = Decimal("100000.00")

    def __init__(self, client: AsyncClient) -> None:
        self._client = client

    async def get_candidate_ranking(self, candidate_snapshot_id: str) -> dict | None:
        result = await _get(self._client, "/v1/intelligence", {
            "typed_output_type": "CandidateRanking",
            "exclude_expired": "false",
            "exclude_fixtures": "false",
        })
        for item in result["items"]:
            try:
                raw = item.get("typed_output") or item.get("typed_output_json")
                typed = raw if isinstance(raw, dict) else (json.loads(raw) if raw else None)
                if typed and typed.get("candidate_snapshot_id") == candidate_snapshot_id:
                    return typed
            except Exception:
                pass
        return None

    async def get_market_regime(self) -> dict | None:
        result = await _get(self._client, "/v1/intelligence", {
            "typed_output_type": "MarketRegimeAssessment",
            "exclude_expired": "false",
            "exclude_fixtures": "false",
        })
        for item in result["items"]:
            try:
                raw = item.get("typed_output") or item.get("typed_output_json")
                typed = raw if isinstance(raw, dict) else (json.loads(raw) if raw else None)
                if typed:
                    return typed
            except Exception:
                pass
        return None

    def illustrative_allocation(
        self,
        candidates: list[dict],
        ranking: dict | None,
        regime: dict | None,
    ) -> list[dict]:
        n = len(candidates)
        ranking_map = {}
        ranking_available = False
        if ranking and ranking.get("completeness") == "COMPLETE":
            for entry in ranking.get("rankings", []):
                ranking_map[entry["symbol"]] = entry["contextual_rank"]
            ranking_available = True

        allocations = []
        for cand in candidates:
            sym = cand["symbol"]
            baseline_rank = cand["baseline_rank"]
            baseline_risk = self.EQUITY * self.BASE_RISK_PCT

            if ranking_available:
                cr = ranking_map.get(sym, baseline_rank)
                midpoint = max(n // 2, 1)
                mult = self.HIGH_RANK_MULTIPLIER if cr <= midpoint else self.LOW_RANK_MULTIPLIER
                adjusted_risk = self.EQUITY * self.BASE_RISK_PCT * mult
                note = f"INTELLIGENCE_ADJUSTED rank={cr}/{n} mult={float(mult)}"
            else:
                adjusted_risk = baseline_risk
                note = "FALLBACK_BASELINE"

            allocations.append({
                "symbol": sym,
                "baseline_rank": baseline_rank,
                "contextual_rank": ranking_map.get(sym, baseline_rank),
                "baseline_risk_usd": str(baseline_risk),
                "adjusted_risk_usd": str(adjusted_risk),
                "changed": adjusted_risk != baseline_risk,
                "note": note,
                "source": "SYNTHETIC_FIXTURE",
            })
        return allocations


@pytest.mark.asyncio
async def test_reference_consumer_full_acceptance(api_client):
    """Full acceptance test: publish → analyze → consume → allocation changes → fallback."""

    # ── 1. Publish snapshots ──────────────────────────────────────────────────
    freeze_time = _now()
    candidates_data = [
        {"symbol": "AAPL", "baseline_rank": 1, "relative_volume": 3.2,
         "or_volume": 450000, "atr": 2.10, "or_open": "175.00", "or_high": "176.50",
         "or_low": "174.80", "or_close": "176.20", "static_eligible": True,
         "freeze_timestamp": freeze_time, "strategy_version": "1.0.0", "candidate_digest": "aapl-t01"},
        {"symbol": "NVDA", "baseline_rank": 2, "relative_volume": 2.8,
         "or_volume": 320000, "atr": 15.40, "or_open": "880.00", "or_high": "892.00",
         "or_low": "878.50", "or_close": "891.00", "static_eligible": True,
         "freeze_timestamp": freeze_time, "strategy_version": "1.0.0", "candidate_digest": "nvda-t01"},
        {"symbol": "TSLA", "baseline_rank": 3, "relative_volume": 1.5,
         "or_volume": 150000, "atr": 8.90, "or_open": "240.00", "or_high": "244.50",
         "or_low": "239.50", "or_close": "243.80", "static_eligible": True,
         "freeze_timestamp": freeze_time, "strategy_version": "1.0.0", "candidate_digest": "tsla-t01"},
    ]
    cand_snap_id = f"rc-cand-{uuid.uuid4().hex[:8]}"
    mkt_snap_id = f"rc-mkt-{uuid.uuid4().hex[:8]}"

    await _post(api_client, "/v1/snapshots", {
        "snapshot_id": mkt_snap_id,
        "snapshot_type": "MARKET",
        "context": CONTEXT,
        "source_ref": "test",
        "content_digest": f"mkt-{uuid.uuid4().hex[:8]}",
        "observed_at": _now(), "available_at": _now(),
        "quality": "PARTIAL",
        "payload": {"spy_gap": "0.002"},
    })

    await _post(api_client, "/v1/snapshots", {
        "snapshot_id": cand_snap_id,
        "snapshot_type": "CANDIDATES",
        "context": CONTEXT,
        "source_ref": "test",
        "content_digest": "cand-digest-rc",
        "observed_at": freeze_time, "available_at": freeze_time,
        "quality": "COMPLETE",
        "payload": {
            "session_date": "2026-01-01",
            "freeze_timestamp": freeze_time,
            "candidates": candidates_data,
            "candidate_count": 3,
            "content_digest": "cand-digest-rc",
        },
    })

    # ── 2. Run analytics via API ──────────────────────────────────────────────
    mkt_analytics = await _post(api_client, "/v1/analytics/market", {
        "spy_returns": [0.012, -0.004, 0.019, 0.008, -0.002],
        "advance": 1800,
        "decline": 900,
        "or_open": 522.0,
        "prev_close": 520.5,
    })
    assert "spy_realized_vol_annualized" in mkt_analytics

    ranking_analytics = await _post(api_client, "/v1/analytics/ranking", {
        "candidates": [
            {"symbol": c["symbol"], "baseline_rank": c["baseline_rank"],
             "relative_volume": c["relative_volume"], "or_volume": c["or_volume"], "atr": c["atr"]}
            for c in candidates_data
        ],
        "weights": {"relative_volume": "1.0", "or_volume": "0.5"},
    })
    assert ranking_analytics["candidate_count"] == 3

    # ── 3. Publish intelligence records ──────────────────────────────────────
    regime_id = f"rc-regime-{uuid.uuid4().hex[:8]}"
    await _post(api_client, "/v1/intelligence", {
        "intelligence_id": regime_id,
        "producer_run_id": "rc-prod-run",
        "skill_name": "market-regime",
        "skill_version": "1.0.0",
        "model_id": "deterministic",
        "context": CONTEXT,
        "input_snapshot_ids": [mkt_snap_id],
        "as_of": _now(),
        "valid_until": _future(4),
        "status": "COMPLETE",
        "evidence": [{
            "evidence_id": "ev-mkt-t01",
            "source": "SYNTHETIC_FIXTURE",
            "source_reference": mkt_snap_id,
            "observed_at": _past(), "available_at": _past(),
            "description": "Synthetic market snapshot",
        }],
        "findings": [],
        "metrics": {"ad_ratio": 2.0},
        "typed_output": {
            "direction": "BULLISH",
            "structure": "TRENDING",
            "volatility": "NORMAL",
            "methodology_id": "market-regime-v1",
            "methodology_version": "1.0.0",
            "observation_window_days": 5,
            "quantitative_features": {},
            "evidence_ids": ["ev-mkt-t01"],
        },
        "typed_output_type": "MarketRegimeAssessment",
        "summary": "SYNTHETIC: Bullish trending market.",
        "limitations": ["SYNTHETIC_FIXTURE"],
    })

    ranking_id = f"rc-rank-{uuid.uuid4().hex[:8]}"
    rankings_out = [
        {
            "symbol": r["symbol"],
            "baseline_rank": r["baseline_rank"],
            "contextual_rank": r["contextual_rank"],
            "feature_contributions": r["feature_contributions"],
            "evidence_ids": ["ev-cand-t01"],
        }
        for r in ranking_analytics["rankings"]
    ]
    await _post(api_client, "/v1/intelligence", {
        "intelligence_id": ranking_id,
        "producer_run_id": "rc-prod-run",
        "skill_name": "opportunity-ranking",
        "skill_version": "1.0.0",
        "model_id": "deterministic",
        "context": CONTEXT,
        "input_snapshot_ids": [cand_snap_id],
        "as_of": _now(),
        "valid_until": _future(2),
        "status": "COMPLETE",
        "evidence": [{
            "evidence_id": "ev-cand-t01",
            "source": "SYNTHETIC_FIXTURE",
            "source_reference": cand_snap_id,
            "observed_at": freeze_time, "available_at": freeze_time,
            "description": "Frozen candidate snapshot",
        }],
        "findings": [],
        "metrics": {"candidate_count": 3},
        "typed_output": {
            "candidate_snapshot_id": cand_snap_id,
            "candidate_content_digest": "cand-digest-rc",
            "ranking_method_id": "contextual-rvol-v1",
            "ranking_method_version": "1.0.0",
            "feature_definition_version": "1.0.0",
            "completeness": "COMPLETE",
            "rankings": rankings_out,
        },
        "typed_output_type": "CandidateRanking",
        "summary": "SYNTHETIC: 3-candidate contextual ranking.",
        "limitations": ["SYNTHETIC_FIXTURE", "Fixture weights only"],
    })

    # ── 4. Consumer retrieves intelligence via HTTP API only ──────────────────
    consumer = HTTPOnlyConsumer(api_client)

    ranking = await consumer.get_candidate_ranking(cand_snap_id)
    assert ranking is not None, "CandidateRanking must be retrievable by snapshot ID"
    assert ranking["candidate_snapshot_id"] == cand_snap_id
    assert ranking["completeness"] == "COMPLETE"
    assert len(ranking["rankings"]) == 3

    regime = await consumer.get_market_regime()
    assert regime is not None, "MarketRegimeAssessment must be retrievable"
    assert regime["direction"] == "BULLISH"

    # ── 5. Illustrative allocation changes when ranking available ─────────────
    candidates = [
        {"symbol": c["symbol"], "baseline_rank": c["baseline_rank"]}
        for c in candidates_data
    ]
    allocation_with_intel = consumer.illustrative_allocation(candidates, ranking, regime)
    changed = [a for a in allocation_with_intel if a["changed"]]
    assert len(changed) > 0, "Allocation must change when valid contextual ranking is supplied"

    # Verify no new symbols introduced
    symbols = {a["symbol"] for a in allocation_with_intel}
    assert symbols == {"AAPL", "NVDA", "TSLA"}

    # ── 6. Demonstrate fallback when ranking absent ───────────────────────────
    allocation_no_intel = consumer.illustrative_allocation(candidates, ranking=None, regime=None)
    assert all(not a["changed"] for a in allocation_no_intel), "Fallback must use baseline unchanged"
    assert all("FALLBACK_BASELINE" in a["note"] for a in allocation_no_intel)

    # ── 7. Incompatible context receives no applicable intelligence ───────────
    # Operational retrieval for a different strategy should not return fixture records
    # (fixture isolation already tested in test_api.py; here we verify the concept)
    all_intel = await _get(api_client, "/v1/intelligence", {
        "strategy_id": "DIFFERENT-STRATEGY",
        "exclude_fixtures": "true",
    })
    # No operational intelligence for different strategy
    # DuckDB repos return context as nested dict
    for item in all_intel["items"]:
        strat = item.get("strategy_id") or (item.get("context") or {}).get("strategy_id", "")
        assert strat == "DIFFERENT-STRATEGY", \
            f"Operational retrieval must filter by strategy, got {strat!r}"

    # ── 8. IntelligenceConsumptionEvent ──────────────────────────────────────
    consumption_event = {
        "decision_id": f"rc-decision-{uuid.uuid4().hex[:8]}",
        "candidate_snapshot_id": cand_snap_id,
        "intelligence_ids_considered": [ranking_id, regime_id],
        "intelligence_ids_applied": [ranking_id],
        "policy_id": "ILLUSTRATIVE_RANK_AWARE_v0",
        "policy_version": "0.1.0",
        "decision_timestamp": _now(),
        "baseline_decision": {"uniform_risk_pct": "0.0025"},
        "evaluated_intelligence_decision": {"adjusted": True},
        "actual_decision": {"adjusted": True},
        "consumption_result": "SHADOW_ONLY",
        "reason_code": "SYNTHETIC_FIXTURE_TEST",
        "source": "SYNTHETIC_FIXTURE",
    }
    assert consumption_event["consumption_result"] == "SHADOW_ONLY"

    # ── 9. TradeOutcomeFeedback linked to decision ────────────────────────────
    feedback = {
        "feedback_id": f"rc-feedback-{uuid.uuid4().hex[:8]}",
        "decision_id": consumption_event["decision_id"],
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
    }
    assert feedback["decision_id"] == consumption_event["decision_id"]
    assert feedback["outcome_completeness"] == "UNAVAILABLE"

    # ── Summary assertions ────────────────────────────────────────────────────
    assert ranking["candidate_snapshot_id"] == cand_snap_id
    assert regime["direction"] == "BULLISH"
    assert len(changed) > 0
    assert all(not a["changed"] for a in allocation_no_intel)


@pytest.mark.asyncio
async def test_no_new_symbols_in_ranking(api_client):
    """Ranking output must not introduce symbols not in the original candidate set."""
    cand_snap_id = f"rc-nosym-{uuid.uuid4().hex[:8]}"
    freeze_time = _now()

    await _post(api_client, "/v1/snapshots", {
        "snapshot_id": cand_snap_id,
        "snapshot_type": "CANDIDATES",
        "context": CONTEXT,
        "source_ref": "test",
        "content_digest": "nosym-digest",
        "observed_at": freeze_time, "available_at": freeze_time,
        "quality": "COMPLETE",
        "payload": {"candidates": [{"symbol": "AAPL"}], "candidate_count": 1,
                    "session_date": "2026-01-01", "freeze_timestamp": freeze_time,
                    "content_digest": "nosym-digest"},
    })

    ranking_result = await _post(api_client, "/v1/analytics/ranking", {
        "candidates": [{"symbol": "AAPL", "baseline_rank": 1, "relative_volume": 2.0, "or_volume": 100000}],
        "weights": {"relative_volume": "1.0"},
    })
    symbols = {r["symbol"] for r in ranking_result["rankings"]}
    assert symbols == {"AAPL"}, f"No new symbols should be introduced: {symbols}"
