"""Shared fixtures and seed helpers for workflow tests."""
from __future__ import annotations

import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport

os.environ.setdefault("ALT_AGI_ENVIRONMENT", "test")
os.environ.setdefault("ALT_AGI_DB_PATH", ":memory:")
os.environ.setdefault("ALT_AGI_API_TOKEN", "")

from alt_agi.storage.duckdb_database import DuckDatabase, set_duck  # noqa: E402
from alt_agi.main import app  # noqa: E402

STRATEGY_ID = "ALT-ORB-01"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _past(seconds: int = 90) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()


def _future(hours: int = 4) -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()


def _uid() -> str:
    return uuid.uuid4().hex[:8]


def _ctx(source_type: str = "SYNTHETIC_FIXTURE", environment: str = "test") -> dict:
    return {
        "installation_id": "workflow-test",
        "environment": environment,
        "account_ref": "wf-test-acct",
        "strategy_id": STRATEGY_ID,
        "strategy_version": "1.0.0",
        "config_digest": "wf-digest",
        "data_feed": "eval",
        "source_type": source_type,
    }


@pytest_asyncio.fixture
async def api_client():
    """Fresh in-memory DuckDB + ASGITransport client per test."""
    db = DuckDatabase(":memory:")
    loop = asyncio.get_event_loop()
    await loop.run_in_executor(None, db.connect)
    set_duck(db)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client
    db.close()


# ── seed helpers ───────────────────────────────────────────────────────────────

async def seed_market_snap(
    client: AsyncClient,
    source_type: str = "SYNTHETIC_FIXTURE",
    environment: str = "test",
) -> str:
    snap_id = f"wf-mkt-{_uid()}"
    r = await client.post("/v1/snapshots", json={
        "snapshot_id": snap_id,
        "snapshot_type": "MARKET",
        "context": _ctx(source_type, environment),
        "source_ref": "yahoo-wf",
        "content_digest": f"mkt-{snap_id}",
        "observed_at": _past(10),
        "available_at": _now(),
        "quality": "COMPLETE",
        "payload": {
            "spy_close": 585.0, "spy_prev_close": 581.0,
            "qqq_close": 490.0, "vix_close": 18.5,
            "spy_returns": [0.002, -0.001, 0.003, 0.001, 0.0015,
                            -0.0005, 0.002, 0.001, 0.003, 0.001],
            "advance": 2100, "decline": 950,
        },
    })
    assert r.status_code in (200, 201), f"seed_market_snap failed: {r.text}"
    return snap_id


async def seed_candidate_snap(
    client: AsyncClient,
    source_type: str = "SYNTHETIC_FIXTURE",
    environment: str = "test",
) -> str:
    snap_id = f"wf-cand-{_uid()}"
    r = await client.post("/v1/snapshots", json={
        "snapshot_id": snap_id,
        "snapshot_type": "CANDIDATES",
        "context": _ctx(source_type, environment),
        "source_ref": "orb-wf",
        "content_digest": f"cand-{snap_id}",
        "observed_at": _past(60),
        "available_at": _past(60),
        "quality": "COMPLETE",
        "payload": {
            "candidates": [
                {"symbol": "NVDA", "gap_pct": 2.5, "relative_volume": 3.2,
                 "atr": 5.2, "or_open": 850.0, "or_low": 843.0},
                {"symbol": "AMD",  "gap_pct": 1.8, "relative_volume": 2.1,
                 "atr": 3.1, "or_open": 155.0, "or_low": 152.5},
            ],
        },
    })
    assert r.status_code in (200, 201), f"seed_candidate_snap failed: {r.text}"
    return snap_id


async def seed_deterministic_regime(
    client: AsyncClient,
    market_snap_id: str,
    source_type: str = "SYNTHETIC_FIXTURE",
    environment: str = "test",
) -> str:
    intel_id = f"wf-regime-det-{_uid()}"
    r = await client.post("/v1/intelligence", json={
        "intelligence_id": intel_id,
        "producer_run_id": f"run-{_uid()}",
        "skill_name": "market-regime",
        "skill_version": "1.1.0",
        "model_id": "deterministic",
        "context": _ctx(source_type, environment),
        "input_snapshot_ids": [market_snap_id],
        "as_of": _now(),
        "valid_until": _future(4),
        "status": "COMPLETE",
        "evidence": [],
        "findings": [{"finding": "Deterministic: BULLISH+TRENDING+NORMAL.", "evidence_ids": []}],
        "metrics": {"spy_gap_pct": 0.69},
        "typed_output_type": "MarketRegimeAssessment",
        "typed_output": {
            "direction": "BULLISH",
            "structure": "TRENDING",
            "volatility": "NORMAL",
            "methodology_id": "market-regime-v1",
            "methodology_version": "1.0.0",
            "observation_window_days": 10,
            "quantitative_features": {
                "spy_gap_pct": "0.0069",
                "realized_vol_ann": "0.138",
                "vix": "18.5",
                "advance_decline_ratio": "2.21",
            },
            "evidence_ids": [market_snap_id],
            "tail_scenarios": [],
            "orb_implications": "",
        },
        "summary": "Deterministic regime. Agent may supersede.",
    })
    assert r.status_code in (200, 201), f"seed_deterministic_regime failed: {r.text}"
    return intel_id


async def seed_deterministic_catalyst(
    client: AsyncClient,
    candidate_snap_id: str,
    source_type: str = "SYNTHETIC_FIXTURE",
    environment: str = "test",
) -> str:
    intel_id = f"wf-catalyst-det-{_uid()}"
    r = await client.post("/v1/intelligence", json={
        "intelligence_id": intel_id,
        "producer_run_id": f"run-{_uid()}",
        "skill_name": "catalyst-research",
        "skill_version": "1.0.0",
        "model_id": "deterministic",
        "context": _ctx(source_type, environment),
        "input_snapshot_ids": [candidate_snap_id],
        "as_of": _now(),
        "valid_until": _future(4),
        "status": "COMPLETE",
        "evidence": [],
        "findings": [{"finding": "Keyword classification — agent may supersede.", "evidence_ids": []}],
        "metrics": {"confirmed_count": 1},
        "typed_output_type": "CatalystAssessment",
        "typed_output": {
            "catalysts": [
                {
                    "symbol": "NVDA",
                    "status": "CONFIRMED",
                    "category": "OTHER",
                    "publication_time": _past(120),
                    "availability_time": _past(120),
                    "source_reference": "news-wf-nvda",
                    "factual_summary": "Analyst upgrade — keyword matched.",
                    "evidence_ids": [],
                    "reasoning": "",
                },
                {
                    "symbol": "AMD",
                    "status": "UNVERIFIED",
                    "category": "INDUSTRY",
                    "publication_time": None,
                    "availability_time": None,
                    "source_reference": "news-wf-amd",
                    "factual_summary": "Sector momentum — insufficient signal.",
                    "evidence_ids": [],
                    "reasoning": "",
                },
            ],
        },
        "summary": "Keyword classification.",
    })
    assert r.status_code in (200, 201), f"seed_deterministic_catalyst failed: {r.text}"
    return intel_id


async def seed_deterministic_ranking(
    client: AsyncClient,
    candidate_snap_id: str,
    source_type: str = "SYNTHETIC_FIXTURE",
    environment: str = "test",
) -> str:
    intel_id = f"wf-ranking-det-{_uid()}"
    r = await client.post("/v1/intelligence", json={
        "intelligence_id": intel_id,
        "producer_run_id": f"run-{_uid()}",
        "skill_name": "opportunity-ranking",
        "skill_version": "1.0.0",
        "model_id": "deterministic",
        "context": _ctx(source_type, environment),
        "input_snapshot_ids": [candidate_snap_id],
        "as_of": _now(),
        "valid_until": _future(4),
        "status": "COMPLETE",
        "evidence": [],
        "findings": [{"finding": "Deterministic ranking. Agent may supersede.", "evidence_ids": []}],
        "metrics": {"ranked_count": 2},
        "typed_output_type": "CandidateRanking",
        "typed_output": {
            "candidate_snapshot_id": candidate_snap_id,
            "candidate_content_digest": "wf-digest",
            "ranking_method_id": "contextual-rvol-v1",
            "ranking_method_version": "1.0.0",
            "feature_definition_version": "1.0.0",
            "completeness": "COMPLETE",
            "rankings": [
                {
                    "symbol": "NVDA",
                    "baseline_rank": 1,
                    "contextual_rank": 1,
                    "feature_contributions": {"relative_volume": 0.8, "gap_quality": 0.7},
                    "evidence_ids": [],
                    "predicted_return_pct": 1.82,
                    "risk_estimate_pct": 0.82,
                    "reasoning": "",
                },
                {
                    "symbol": "AMD",
                    "baseline_rank": 2,
                    "contextual_rank": 2,
                    "feature_contributions": {"relative_volume": 0.5, "gap_quality": 0.5},
                    "evidence_ids": [],
                    "predicted_return_pct": 1.20,
                    "risk_estimate_pct": 1.61,
                    "reasoning": "",
                },
            ],
        },
        "summary": "Ranking: NVDA #1, AMD #2.",
    })
    assert r.status_code in (200, 201), f"seed_deterministic_ranking failed: {r.text}"
    return intel_id


async def seed_agent_ranking(
    client: AsyncClient,
    candidate_snap_id: str,
    supersedes_id: str,
    source_type: str = "SYNTHETIC_FIXTURE",
    environment: str = "test",
) -> str:
    intel_id = f"wf-ranking-agent-{_uid()}"
    r = await client.post("/v1/intelligence", json={
        "intelligence_id": intel_id,
        "producer_run_id": f"run-agent-{_uid()}",
        "skill_name": "opportunity-ranking",
        "skill_version": "1.0.0",
        "model_id": "hermes-agent",
        "context": _ctx(source_type, environment),
        "input_snapshot_ids": [candidate_snap_id],
        "as_of": _now(),
        "valid_until": _future(4),
        "status": "COMPLETE",
        "evidence": [],
        "findings": [{"finding": "Agent-enhanced ranking with qualitative reasoning.", "evidence_ids": []}],
        "metrics": {"ranked_count": 2},
        "supersedes_id": supersedes_id,
        "typed_output_type": "CandidateRanking",
        "typed_output": {
            "candidate_snapshot_id": candidate_snap_id,
            "candidate_content_digest": "wf-digest",
            "ranking_method_id": "contextual-rvol-v1",
            "ranking_method_version": "1.0.0",
            "feature_definition_version": "1.0.0",
            "completeness": "COMPLETE",
            "rankings": [
                {
                    "symbol": "NVDA",
                    "baseline_rank": 1,
                    "contextual_rank": 1,
                    "feature_contributions": {"relative_volume": 0.8, "catalyst_boost": 0.3},
                    "evidence_ids": [],
                    "predicted_return_pct": 2.10,
                    "risk_estimate_pct": 0.78,
                    "reasoning": "NVDA analyst upgrade confirmed via text — high conviction.",
                },
                {
                    "symbol": "AMD",
                    "baseline_rank": 2,
                    "contextual_rank": 2,
                    "feature_contributions": {"relative_volume": 0.5, "catalyst_boost": 0.0},
                    "evidence_ids": [],
                    "predicted_return_pct": 0.95,
                    "risk_estimate_pct": 1.70,
                    "reasoning": "AMD no confirmed catalyst — sector flow only.",
                },
            ],
        },
        "summary": "Agent: NVDA #1 high conviction, AMD #2 no catalyst.",
    })
    assert r.status_code in (200, 201), f"seed_agent_ranking failed: {r.text}"
    return intel_id


async def seed_trade_outcome(
    client: AsyncClient,
    source_type: str = "PAPER_ACTUAL",
    environment: str = "paper",
) -> str:
    snap_id = f"wf-trade-{_uid()}"
    session_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    r = await client.post("/v1/snapshots", json={
        "snapshot_id": snap_id,
        "snapshot_type": "TRADE_OUTCOME",
        "context": _ctx(source_type, environment),
        "source_ref": "orb-worker-wf",
        "content_digest": f"trade-{snap_id}",
        "observed_at": _past(3600),
        "available_at": _past(60),
        "quality": "COMPLETE",
        "payload": {
            "session_date": session_date,
            "closed_trades": [
                {"symbol": "NVDA", "gross_pnl": 185.0, "costs_known": True},
                {"symbol": "AMD",  "gross_pnl": -42.0,  "costs_known": True},
            ],
        },
    })
    assert r.status_code in (200, 201), f"seed_trade_outcome failed: {r.text}"
    return snap_id
