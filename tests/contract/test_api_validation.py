"""Behavioral tests: submit invalid data through the real HTTP API and verify rejection.

Schema-generation tests alone are insufficient. These tests send invalid payloads
to live endpoints and verify the actual 422 responses.
"""
from __future__ import annotations

import os
import uuid
from datetime import datetime, timezone, timedelta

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


def _future(h: int = 2) -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=h)).isoformat()


def _past(h: int = 1) -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=h)).isoformat()


VALID_CONTEXT = {
    "installation_id": "test",
    "environment": "test",
    "account_ref": "test-acct",
    "strategy_id": "ALT-ORB-01",
    "strategy_version": "1.0.0",
    "config_digest": "test-digest",
    "data_feed": "iex",
    "source_type": "SYNTHETIC_FIXTURE",
}


@pytest_asyncio.fixture
async def client():
    db = DuckDatabase(":memory:")
    await asyncio.get_event_loop().run_in_executor(None, db.connect)
    set_duck(db)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    db.close()


# ── Snapshot validation tests ─────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_snapshot_missing_snapshot_id(client):
    resp = await client.post("/v1/snapshots", json={
        "snapshot_type": "MARKET",
        "content_digest": "abc",
        "observed_at": _now(),
        "available_at": _now(),
        "quality": "COMPLETE",
        "payload": {},
        "context": VALID_CONTEXT,
    })
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_snapshot_invalid_type(client):
    resp = await client.post("/v1/snapshots", json={
        "snapshot_id": f"snap-{uuid.uuid4().hex[:8]}",
        "snapshot_type": "INVALID_TYPE",
        "content_digest": "abc",
        "observed_at": _now(),
        "available_at": _now(),
        "quality": "COMPLETE",
        "payload": {},
        "context": VALID_CONTEXT,
    })
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_snapshot_naive_timestamp_rejected(client):
    resp = await client.post("/v1/snapshots", json={
        "snapshot_id": f"snap-{uuid.uuid4().hex[:8]}",
        "snapshot_type": "MARKET",
        "content_digest": "abc",
        "observed_at": "2026-01-01T09:30:00",  # no timezone
        "available_at": "2026-01-01T09:31:00",
        "quality": "COMPLETE",
        "payload": {},
        "context": VALID_CONTEXT,
    })
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_snapshot_available_before_observed_rejected(client):
    now = _now()
    past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    resp = await client.post("/v1/snapshots", json={
        "snapshot_id": f"snap-{uuid.uuid4().hex[:8]}",
        "snapshot_type": "MARKET",
        "content_digest": "abc",
        "observed_at": now,
        "available_at": past,  # before observed_at
        "quality": "COMPLETE",
        "payload": {},
        "context": VALID_CONTEXT,
    })
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_snapshot_invalid_quality(client):
    resp = await client.post("/v1/snapshots", json={
        "snapshot_id": f"snap-{uuid.uuid4().hex[:8]}",
        "snapshot_type": "MARKET",
        "content_digest": "abc",
        "observed_at": _now(),
        "available_at": _now(),
        "quality": "UNKNOWN_QUALITY",
        "payload": {},
        "context": VALID_CONTEXT,
    })
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_snapshot_missing_context_fields(client):
    resp = await client.post("/v1/snapshots", json={
        "snapshot_id": f"snap-{uuid.uuid4().hex[:8]}",
        "snapshot_type": "MARKET",
        "content_digest": "abc",
        "observed_at": _now(),
        "available_at": _now(),
        "quality": "COMPLETE",
        "payload": {},
        "context": {"installation_id": "only-this"},  # missing most fields
    })
    assert resp.status_code == 422


# ── Intelligence record validation tests ──────────────────────────────────────

@pytest.mark.asyncio
async def test_intelligence_unknown_snapshot_reference(client):
    """Intelligence record referencing nonexistent snapshot must be rejected."""
    resp = await client.post("/v1/intelligence", json={
        "intelligence_id": f"intel-{uuid.uuid4().hex[:8]}",
        "producer_run_id": "run-001",
        "skill_name": "market-regime",
        "skill_version": "1.0.0",
        "model_id": "deterministic",
        "context": VALID_CONTEXT,
        "input_snapshot_ids": ["snapshot-that-does-not-exist"],
        "as_of": _now(),
        "valid_until": _future(),
        "status": "INSUFFICIENT_DATA",
        "evidence": [],
        "findings": [],
        "metrics": {},
        "typed_output": None,
        "typed_output_type": "MarketRegimeAssessment",
        "summary": "test",
    })
    assert resp.status_code == 422
    data = resp.json()
    assert any("snapshot" in str(e).lower() for e in data.get("detail", {}).get("errors", []))


@pytest.mark.asyncio
async def test_intelligence_invalid_status_rejected(client):
    resp = await client.post("/v1/intelligence", json={
        "intelligence_id": f"intel-{uuid.uuid4().hex[:8]}",
        "skill_name": "market-regime",
        "as_of": _now(),
        "valid_until": _future(),
        "status": "GARBAGE_STATUS",
        "context": VALID_CONTEXT,
    })
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_intelligence_valid_until_before_as_of(client):
    now = _now()
    past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    resp = await client.post("/v1/intelligence", json={
        "intelligence_id": f"intel-{uuid.uuid4().hex[:8]}",
        "producer_run_id": "run-001",
        "skill_name": "market-regime",
        "skill_version": "1.0.0",
        "model_id": "deterministic",
        "context": VALID_CONTEXT,
        "input_snapshot_ids": [],
        "as_of": now,
        "valid_until": past,  # before as_of
        "status": "INSUFFICIENT_DATA",
        "evidence": [],
        "findings": [],
        "metrics": {},
        "typed_output": None,
        "typed_output_type": "MarketRegimeAssessment",
        "summary": "test",
    })
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_intelligence_duplicate_evidence_ids_rejected(client):
    snap_id = f"snap-dup-{uuid.uuid4().hex[:8]}"
    await client.post("/v1/snapshots", json={
        "snapshot_id": snap_id,
        "snapshot_type": "MARKET",
        "context": VALID_CONTEXT,
        "source_ref": "test",
        "content_digest": f"d-{uuid.uuid4().hex[:8]}",
        "observed_at": _now(),
        "available_at": _now(),
        "quality": "PARTIAL",
        "payload": {},
    })
    resp = await client.post("/v1/intelligence", json={
        "intelligence_id": f"intel-{uuid.uuid4().hex[:8]}",
        "producer_run_id": "run-001",
        "skill_name": "market-regime",
        "skill_version": "1.0.0",
        "model_id": "deterministic",
        "context": VALID_CONTEXT,
        "input_snapshot_ids": [snap_id],
        "as_of": _now(),
        "valid_until": _future(),
        "status": "COMPLETE",
        "evidence": [
            {"evidence_id": "ev-DUP", "source": "test", "source_reference": snap_id,
             "observed_at": _now(), "available_at": _now(), "description": "first"},
            {"evidence_id": "ev-DUP", "source": "test", "source_reference": snap_id,
             "observed_at": _now(), "available_at": _now(), "description": "duplicate"},
        ],
        "findings": [],
        "metrics": {},
        "typed_output": None,
        "typed_output_type": "MarketRegimeAssessment",
        "summary": "test",
    })
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_intelligence_unsupported_typed_output_type(client):
    resp = await client.post("/v1/intelligence", json={
        "intelligence_id": f"intel-{uuid.uuid4().hex[:8]}",
        "skill_name": "market-regime",
        "as_of": _now(),
        "valid_until": _future(),
        "status": "INSUFFICIENT_DATA",
        "context": VALID_CONTEXT,
        "input_snapshot_ids": [],
        "evidence": [],
        "findings": [],
        "metrics": {},
        "typed_output": None,
        "typed_output_type": "NonExistentOutputType",
        "summary": "test",
    })
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_intelligence_conflict_detection(client):
    """Submitting the same intelligence_id twice returns idempotent result, not 409 error."""
    snap_id = f"snap-conflict-{uuid.uuid4().hex[:8]}"
    await client.post("/v1/snapshots", json={
        "snapshot_id": snap_id,
        "snapshot_type": "MARKET",
        "context": VALID_CONTEXT,
        "source_ref": "test",
        "content_digest": f"d-{uuid.uuid4().hex[:8]}",
        "observed_at": _now(),
        "available_at": _now(),
        "quality": "PARTIAL",
        "payload": {},
    })
    record = {
        "intelligence_id": f"intel-conflict-{uuid.uuid4().hex[:8]}",
        "producer_run_id": "run-001",
        "skill_name": "market-regime",
        "skill_version": "1.0.0",
        "model_id": "deterministic",
        "context": VALID_CONTEXT,
        "input_snapshot_ids": [snap_id],
        "as_of": _now(),
        "valid_until": _future(),
        "status": "INSUFFICIENT_DATA",
        "evidence": [],
        "findings": [],
        "metrics": {},
        "typed_output": None,
        "typed_output_type": "MarketRegimeAssessment",
        "summary": "test",
    }
    r1 = await client.post("/v1/intelligence", json=record)
    assert r1.status_code == 201
    assert r1.json()["created"] is True

    r2 = await client.post("/v1/intelligence", json=record)
    assert r2.status_code == 201
    assert r2.json()["created"] is False  # idempotent, not error


# ── Contextual feature demonstration ─────────────────────────────────────────

@pytest.mark.asyncio
async def test_catalyst_boost_changes_ranking(client):
    """Agent-derived catalyst_boost changes ranking even when mathematical inputs are identical.

    This demonstrates that AI contributes something beyond the existing mathematical strategy:
    without catalyst intelligence, candidates rank by RVOL/volume/ATR only.
    With CONFIRMED catalyst on NVDA, NVDA's rank improves relative to baseline.

    The test uses one candidate with RVOL advantage (AAPL) vs one with CONFIRMED catalyst (NVDA)
    with lower RVOL, to verify that the catalyst_boost can overcome a RVOL disadvantage.
    """
    # AAPL: higher RVOL (math advantage); no catalyst
    # NVDA: lower RVOL (math disadvantage); CONFIRMED catalyst
    candidates_no_catalyst = [
        {"symbol": "AAPL", "baseline_rank": 1, "relative_volume": 4.0, "or_volume": 400000, "atr": 2.0, "catalyst_boost": 0},
        {"symbol": "NVDA", "baseline_rank": 2, "relative_volume": 2.0, "or_volume": 200000, "atr": 2.0, "catalyst_boost": 0},
        {"symbol": "TSLA", "baseline_rank": 3, "relative_volume": 1.5, "or_volume": 150000, "atr": 2.0, "catalyst_boost": 0},
    ]
    # Same math but NVDA gets CONFIRMED catalyst_boost
    candidates_with_catalyst = [
        {"symbol": "AAPL", "baseline_rank": 1, "relative_volume": 4.0, "or_volume": 400000, "atr": 2.0, "catalyst_boost": 0},
        {"symbol": "NVDA", "baseline_rank": 2, "relative_volume": 2.0, "or_volume": 200000, "atr": 2.0, "catalyst_boost": 0.15},  # CONFIRMED catalyst
        {"symbol": "TSLA", "baseline_rank": 3, "relative_volume": 1.5, "or_volume": 150000, "atr": 2.0, "catalyst_boost": 0},
    ]

    # Use high catalyst_boost weight to ensure it can overcome RVOL disadvantage
    weights = {"relative_volume": "1.0", "or_volume": "0.5", "atr_inverted": "0.1", "catalyst_boost": "1.5"}

    r_no_cat = await client.post("/v1/analytics/ranking", json={
        "candidates": candidates_no_catalyst,
        "weights": weights,
    })
    r_with_cat = await client.post("/v1/analytics/ranking", json={
        "candidates": candidates_with_catalyst,
        "weights": weights,
    })

    assert r_no_cat.status_code == 200
    assert r_with_cat.status_code == 200

    no_cat_rankings = {r["symbol"]: r["contextual_rank"] for r in r_no_cat.json()["rankings"]}
    with_cat_rankings = {r["symbol"]: r["contextual_rank"] for r in r_with_cat.json()["rankings"]}

    # Without catalyst: AAPL ranks #1 (highest RVOL)
    assert no_cat_rankings["AAPL"] == 1, f"Without catalyst, AAPL (highest RVOL) should rank #1: {no_cat_rankings}"

    # NVDA ranks below AAPL without catalyst (lower RVOL)
    assert no_cat_rankings["NVDA"] > no_cat_rankings["AAPL"], (
        f"Without catalyst, NVDA should rank below AAPL: {no_cat_rankings}"
    )

    # With CONFIRMED catalyst: NVDA's rank must improve relative to no-catalyst ranking
    assert with_cat_rankings["NVDA"] < no_cat_rankings["NVDA"], (
        f"NVDA's contextual rank must improve when CONFIRMED catalyst is added. "
        f"No catalyst: {no_cat_rankings}, With catalyst: {with_cat_rankings}. "
        f"Agent-derived contextual feature must change ranking even when math inputs are identical."
    )

    # With high catalyst weight, NVDA should surpass AAPL
    assert with_cat_rankings["NVDA"] == 1, (
        f"NVDA with high-weight CONFIRMED catalyst should rank #1, got {with_cat_rankings}. "
        f"This proves AI-derived contextual intelligence changes ranking outcomes."
    )


@pytest.mark.asyncio
async def test_snapshot_z_suffix_timestamp_accepted(client):
    """Z-suffix timestamps (2026-01-01T14:30:00Z) must be accepted as timezone-aware."""
    snap = {
        "snapshot_id": f"snap-z-{uuid.uuid4().hex[:8]}",
        "snapshot_type": "MARKET",
        "context": VALID_CONTEXT,
        "source_ref": "test",
        "content_digest": f"z-{uuid.uuid4().hex[:8]}",
        "observed_at": "2026-01-01T14:30:00Z",
        "available_at": "2026-01-01T14:31:00Z",
        "quality": "PARTIAL",
        "payload": {"source": "test"},
    }
    resp = await client.post("/v1/snapshots", json=snap)
    assert resp.status_code == 201, f"Z-suffix timestamp must be accepted: {resp.text}"


@pytest.mark.asyncio
async def test_intelligence_future_evidence_rejected(client):
    """Evidence with observed_at after as_of must be rejected."""
    snap_id = f"snap-futev-{uuid.uuid4().hex[:8]}"
    await client.post("/v1/snapshots", json={
        "snapshot_id": snap_id,
        "snapshot_type": "MARKET",
        "context": VALID_CONTEXT,
        "source_ref": "test",
        "content_digest": f"futev-{uuid.uuid4().hex[:8]}",
        "observed_at": _now(),
        "available_at": _now(),
        "quality": "PARTIAL",
        "payload": {},
    })
    as_of = _now()
    future_obs = _future(1)  # 1 hour after as_of
    resp = await client.post("/v1/intelligence", json={
        "intelligence_id": f"intel-futev-{uuid.uuid4().hex[:8]}",
        "producer_run_id": "run-futev",
        "skill_name": "market-regime",
        "skill_version": "1.0.0",
        "model_id": "deterministic",
        "context": VALID_CONTEXT,
        "input_snapshot_ids": [snap_id],
        "as_of": as_of,
        "valid_until": _future(4),
        "status": "INSUFFICIENT_DATA",
        "evidence": [{
            "evidence_id": "ev-future-001",
            "source": "test",
            "source_reference": snap_id,
            "observed_at": future_obs,  # after as_of — must be rejected
            "available_at": future_obs,
            "description": "future evidence",
        }],
        "findings": [],
        "metrics": {},
        "typed_output": None,
        "typed_output_type": "MarketRegimeAssessment",
        "summary": "test",
    })
    assert resp.status_code == 422, f"Future evidence must be rejected: {resp.text}"
    errors = resp.json().get("detail", {}).get("errors", [])
    assert any("future" in str(e).lower() or "after as_of" in str(e).lower() for e in errors), \
        f"Error must mention future evidence: {errors}"


@pytest.mark.asyncio
async def test_intelligence_insufficient_data_no_recommendations(client):
    """INSUFFICIENT_DATA records must not publish StrategyProfileRecommendation."""
    resp = await client.post("/v1/intelligence", json={
        "intelligence_id": f"intel-insuf-{uuid.uuid4().hex[:8]}",
        "producer_run_id": "run-insuf",
        "skill_name": "strategy-optimization",
        "skill_version": "1.0.0",
        "model_id": "deterministic",
        "context": VALID_CONTEXT,
        "input_snapshot_ids": [],
        "as_of": _now(),
        "valid_until": _future(4),
        "status": "INSUFFICIENT_DATA",
        "evidence": [],
        "findings": [],
        "metrics": {},
        "typed_output": None,
        "typed_output_type": "StrategyProfileRecommendation",
        "summary": "insufficient data",
    })
    assert resp.status_code == 422, f"INSUFFICIENT_DATA + StrategyProfileRecommendation must be rejected: {resp.text}"
    errors = resp.json().get("detail", {}).get("errors", [])
    assert any("INSUFFICIENT_DATA" in str(e) or "recommendation" in str(e).lower() for e in errors), \
        f"Error must mention INSUFFICIENT_DATA restriction: {errors}"


# ── Task 1 & 4: History and skill-coverage endpoint behavioral tests ───────────

@pytest.mark.asyncio
async def test_history_endpoint_returns_all_records(client):
    """GET /v1/intelligence/history returns records regardless of expiry or source_type."""
    # Publish a fixture-tagged record
    snap_id = f"hist-snap-{uuid.uuid4().hex[:8]}"
    await client.post("/v1/snapshots", json={
        "snapshot_id": snap_id,
        "snapshot_type": "MARKET",
        "context": VALID_CONTEXT,
        "source_ref": "test",
        "content_digest": f"hist-{uuid.uuid4().hex[:8]}",
        "observed_at": _now(),
        "available_at": _now(),
        "quality": "PARTIAL",
        "payload": {},
    })
    intel_id = f"intel-hist-{uuid.uuid4().hex[:8]}"
    await client.post("/v1/intelligence", json={
        "intelligence_id": intel_id,
        "producer_run_id": f"run-hist-{uuid.uuid4().hex[:6]}",
        "skill_name": "market-regime",
        "skill_version": "1.0.0",
        "model_id": "deterministic",
        "context": VALID_CONTEXT,
        "input_snapshot_ids": [snap_id],
        "as_of": _now(),
        "valid_until": _future(1),
        "status": "INSUFFICIENT_DATA",
        "evidence": [],
        "findings": [],
        "metrics": {},
        "typed_output": None,
        "typed_output_type": "MarketRegimeAssessment",
        "summary": "history test",
    })
    # history endpoint includes SYNTHETIC_FIXTURE records when the audit flag is set
    resp = await client.get("/v1/intelligence/history", params={
        "skill_name": "market-regime",
        "exclude_fixtures": "false",
        "limit": 50,
    })
    assert resp.status_code == 200
    items = resp.json()["items"]
    ids = [i["intelligence_id"] for i in items]
    assert intel_id in ids, f"History must include fixture-tagged records; got: {ids}"


@pytest.mark.asyncio
async def test_skill_coverage_endpoint(client):
    """GET /v1/intelligence/skill-coverage returns record counts per skill."""
    snap_id = f"cov-snap-{uuid.uuid4().hex[:8]}"
    await client.post("/v1/snapshots", json={
        "snapshot_id": snap_id,
        "snapshot_type": "MARKET",
        "context": VALID_CONTEXT,
        "source_ref": "test",
        "content_digest": f"cov-{uuid.uuid4().hex[:8]}",
        "observed_at": _now(),
        "available_at": _now(),
        "quality": "COMPLETE",
        "payload": {},
    })
    await client.post("/v1/intelligence", json={
        "intelligence_id": f"intel-cov-{uuid.uuid4().hex[:8]}",
        "producer_run_id": f"run-cov-{uuid.uuid4().hex[:6]}",
        "skill_name": "execution-analysis",
        "skill_version": "1.0.0",
        "model_id": "deterministic",
        "context": VALID_CONTEXT,
        "input_snapshot_ids": [snap_id],
        "as_of": _now(),
        "valid_until": _future(2),
        "status": "INSUFFICIENT_DATA",
        "evidence": [],
        "findings": [],
        "metrics": {},
        "typed_output": None,
        "typed_output_type": "MarketRegimeAssessment",
        "summary": "coverage test",
    })
    resp = await client.get("/v1/intelligence/skill-coverage", params={"strategy_id": "ALT-ORB-01"})
    assert resp.status_code == 200
    data = resp.json()
    assert "skills" in data
    skill_names = {s["skill_name"] for s in data["skills"]}
    assert "execution-analysis" in skill_names


@pytest.mark.asyncio
async def test_conflict_409_different_content(client):
    """Same intelligence_id with different content (different as_of) must return 409."""
    snap_id = f"conf-snap-{uuid.uuid4().hex[:8]}"
    await client.post("/v1/snapshots", json={
        "snapshot_id": snap_id,
        "snapshot_type": "MARKET",
        "context": VALID_CONTEXT,
        "source_ref": "test",
        "content_digest": f"conf-{uuid.uuid4().hex[:8]}",
        "observed_at": _now(),
        "available_at": _now(),
        "quality": "PARTIAL",
        "payload": {},
    })
    intel_id = f"intel-409-{uuid.uuid4().hex[:8]}"
    base = {
        "intelligence_id": intel_id,
        "producer_run_id": f"run-409-first",
        "skill_name": "market-regime",
        "skill_version": "1.0.0",
        "model_id": "deterministic",
        "context": VALID_CONTEXT,
        "input_snapshot_ids": [snap_id],
        "as_of": _past(),
        "valid_until": _future(2),
        "status": "INSUFFICIENT_DATA",
        "evidence": [],
        "findings": [],
        "metrics": {},
        "typed_output": None,
        "typed_output_type": "MarketRegimeAssessment",
        "summary": "first",
    }
    r1 = await client.post("/v1/intelligence", json=base)
    assert r1.status_code == 201

    # Same id, different producer_run_id AND different as_of → 409
    conflict = dict(base)
    conflict["producer_run_id"] = "run-409-second-different"
    conflict["as_of"] = _now()  # different as_of makes it a different record
    r2 = await client.post("/v1/intelligence", json=conflict)
    assert r2.status_code == 409, f"Conflicting content must return 409, got {r2.status_code}: {r2.text}"


@pytest.mark.asyncio
async def test_history_excludes_later_recorded_from_earlier_as_of(client):
    """Point-in-time: records recorded after a cutoff don't appear in earlier windows."""
    snap_id = f"pit-snap-{uuid.uuid4().hex[:8]}"
    cutoff_before = _past(2)  # 2 hours ago
    await client.post("/v1/snapshots", json={
        "snapshot_id": snap_id,
        "snapshot_type": "MARKET",
        "context": VALID_CONTEXT,
        "source_ref": "test",
        "content_digest": f"pit-{uuid.uuid4().hex[:8]}",
        "observed_at": _past(3),
        "available_at": _past(3),
        "quality": "PARTIAL",
        "payload": {},
    })
    await client.post("/v1/intelligence", json={
        "intelligence_id": f"intel-pit-{uuid.uuid4().hex[:8]}",
        "producer_run_id": f"run-pit-{uuid.uuid4().hex[:6]}",
        "skill_name": "market-regime",
        "skill_version": "1.0.0",
        "model_id": "deterministic",
        "context": VALID_CONTEXT,
        "input_snapshot_ids": [snap_id],
        "as_of": _past(3),
        "valid_until": _future(24),
        "status": "INSUFFICIENT_DATA",
        "evidence": [],
        "findings": [],
        "metrics": {},
        "typed_output": None,
        "typed_output_type": "MarketRegimeAssessment",
        "summary": "point in time test",
    })
    # history with recorded_before=2 hours ago should not include records just created
    resp = await client.get("/v1/intelligence/history", params={
        "recorded_before": cutoff_before,
        "limit": 50,
    })
    assert resp.status_code == 200
    items = resp.json()["items"]
    # Records just published now should NOT appear in a window from 2 hours ago
    # (recorded_at is server-assigned and will be NOW, not 2 hours ago)
    for item in items:
        recorded = item.get("recorded_at", "")
        if recorded and recorded > cutoff_before:
            assert False, f"Record {item['intelligence_id']} recorded at {recorded} appears in window before {cutoff_before}"
