"""Integration tests — full API lifecycle using real in-memory DuckDB."""
from __future__ import annotations

import os
import pytest
import pytest_asyncio
from datetime import datetime, timezone, timedelta
from httpx import AsyncClient, ASGITransport

# Configure test environment before importing settings-dependent modules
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


def _future(hours: int = 24) -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()


FIXTURE_CONTEXT = {
    "installation_id": "test-install",
    "environment": "test",
    "account_ref": "test-account",
    "strategy_id": "ALT-ORB-01",
    "strategy_version": "1.0.0",
    "config_digest": "test-digest",
    "session_id": "test-session-20260101",
    "session_date": "2026-01-01",
    "data_feed": "iex",
    "source_type": "SYNTHETIC_FIXTURE",
}


@pytest_asyncio.fixture
async def api_client():
    """API client with fresh in-memory DuckDB per test."""
    db = DuckDatabase(":memory:")
    loop = asyncio.get_event_loop()
    await loop.run_in_executor(None, db.connect)
    set_duck(db)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client
    db.close()


@pytest.mark.asyncio
async def test_health(api_client):
    resp = await api_client.get("/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert data["database"] == "ready"


@pytest.mark.asyncio
async def test_skills_list(api_client):
    resp = await api_client.get("/v1/skills")
    assert resp.status_code == 200
    data = resp.json()
    assert data["count"] == 9
    names = {s["name"] for s in data["skills"]}
    expected = {
        "session-debrief", "regime-review", "catalyst-review",
        "portfolio-analysis", "execution-analysis", "performance-evaluation",
        "strategy-optimization", "quantitative-research", "pipeline-audit",
    }
    assert names == expected


@pytest.mark.asyncio
async def test_create_and_retrieve_snapshot(api_client):
    snap = {
        "snapshot_id": "test-snap-001",
        "snapshot_type": "SESSION",
        "context": FIXTURE_CONTEXT,
        "source_ref": "test",
        "content_digest": "abc123",
        "observed_at": _now(),
        "available_at": _now(),
        "quality": "COMPLETE",
        "payload": {"session_date": "2026-01-01"},
        "limitations": ["SYNTHETIC_FIXTURE"],
    }
    resp = await api_client.post("/v1/snapshots", json=snap)
    assert resp.status_code == 201
    assert resp.json()["created"] is True

    resp2 = await api_client.get("/v1/snapshots/test-snap-001")
    assert resp2.status_code == 200
    assert resp2.json()["snapshot_id"] == "test-snap-001"


@pytest.mark.asyncio
async def test_idempotent_snapshot(api_client):
    snap = {
        "snapshot_id": "test-idem-001",
        "snapshot_type": "MARKET",
        "context": FIXTURE_CONTEXT,
        "source_ref": "test",
        "content_digest": "xyz789",
        "observed_at": _now(),
        "available_at": _now(),
        "quality": "PARTIAL",
        "payload": {},
    }
    r1 = await api_client.post("/v1/snapshots", json=snap)
    assert r1.status_code == 201
    r2 = await api_client.post("/v1/snapshots", json=snap)
    assert r2.status_code == 201
    assert r2.json()["created"] is False


@pytest.mark.asyncio
async def test_snapshot_404(api_client):
    resp = await api_client.get("/v1/snapshots/nonexistent")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_create_intelligence_requires_snapshot(api_client):
    record = {
        "intelligence_id": "intel-no-snap-001",
        "producer_run_id": "run-001",
        "skill_name": "market-regime",
        "skill_version": "1.0.0",
        "model_id": "deterministic",
        "context": FIXTURE_CONTEXT,
        "input_snapshot_ids": ["nonexistent-snap"],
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
    resp = await api_client.post("/v1/intelligence", json=record)
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_full_intelligence_lifecycle(api_client):
    # 1. Create snapshot
    snap = {
        "snapshot_id": "intel-snap-001",
        "snapshot_type": "MARKET",
        "context": FIXTURE_CONTEXT,
        "source_ref": "fixture",
        "content_digest": "mkt001",
        "observed_at": _now(),
        "available_at": _now(),
        "quality": "PARTIAL",
        "payload": {"spy_gap": "0.002"},
    }
    r = await api_client.post("/v1/snapshots", json=snap)
    assert r.status_code == 201

    # 2. Create intelligence record
    record = {
        "intelligence_id": "intel-regime-001",
        "producer_run_id": "run-001",
        "skill_name": "market-regime",
        "skill_version": "1.0.0",
        "model_id": "deterministic",
        "context": FIXTURE_CONTEXT,
        "input_snapshot_ids": ["intel-snap-001"],
        "as_of": _now(),
        "valid_until": _future(),
        "status": "COMPLETE",
        "evidence": [
            {
                "evidence_id": "ev-001",
                "source": "SYNTHETIC_FIXTURE",
                "source_reference": "intel-snap-001",
                "observed_at": _past(),
                "available_at": _past(),
                "description": "Market snapshot",
            }
        ],
        "findings": [],
        "metrics": {"spy_gap_pct": 0.002},
        "typed_output": {
            "direction": "BULLISH",
            "structure": "TRENDING",
            "volatility": "NORMAL",
            "methodology_id": "market-regime-v1",
            "methodology_version": "1.0.0",
            "observation_window_days": 14,
            "quantitative_features": {},
            "evidence_ids": ["ev-001"],
        },
        "typed_output_type": "MarketRegimeAssessment",
        "summary": "Bullish trending market with normal volatility.",
        "limitations": ["SYNTHETIC_FIXTURE"],
    }
    r2 = await api_client.post("/v1/intelligence", json=record)
    assert r2.status_code == 201

    # 3. Retrieve
    r3 = await api_client.get("/v1/intelligence/intel-regime-001")
    assert r3.status_code == 200

    # 4. Idempotent retry
    r4 = await api_client.post("/v1/intelligence", json=record)
    assert r4.status_code == 201
    assert r4.json()["created"] is False


@pytest.mark.asyncio
async def test_intelligence_invalid_status(api_client):
    record = {
        "intelligence_id": "intel-bad-status",
        "skill_name": "market-regime",
        "as_of": _now(),
        "valid_until": _future(),
        "status": "INVALID_STATUS",
        "context": FIXTURE_CONTEXT,
    }
    resp = await api_client.post("/v1/intelligence", json=record)
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_market_analytics_endpoint(api_client):
    payload = {
        "spy_returns": [0.01, -0.005, 0.02, 0.015, -0.01],
        "advance": 1800,
        "decline": 900,
        "or_open": 522.0,
        "prev_close": 520.0,
    }
    resp = await api_client.post("/v1/analytics/market", json=payload)
    assert resp.status_code == 200
    data = resp.json()
    assert "spy_realized_vol_annualized" in data
    assert "opening_gap" in data
    assert "breadth" in data


@pytest.mark.asyncio
async def test_ranking_endpoint(api_client):
    payload = {
        "candidates": [
            {"symbol": "AAPL", "baseline_rank": 1, "relative_volume": 3.2, "or_volume": 450000, "atr": 2.1},
            {"symbol": "NVDA", "baseline_rank": 2, "relative_volume": 2.8, "or_volume": 320000, "atr": 15.4},
        ],
        "weights": {"relative_volume": "1.0", "or_volume": "0.5"},
    }
    resp = await api_client.post("/v1/analytics/ranking", json=payload)
    assert resp.status_code == 200
    data = resp.json()
    assert len(data["rankings"]) == 2
    # Both symbols present
    symbols = {r["symbol"] for r in data["rankings"]}
    assert symbols == {"AAPL", "NVDA"}


@pytest.mark.asyncio
async def test_performance_analytics_endpoint(api_client):
    payload = {
        "trades": [
            {"gross_pnl": "100", "costs_known": False},
            {"gross_pnl": "-50", "costs_known": False},
            {"gross_pnl": "75", "costs_known": False},
            {"gross_pnl": "-25", "costs_known": False},
        ]
    }
    resp = await api_client.post("/v1/analytics/performance", json=payload)
    assert resp.status_code == 200
    data = resp.json()
    assert data["closed_trade_count"] == 4
    assert data["win_count"] == 2
    assert data["gross_realized_pnl"] == "100"
    assert data["net_realized_pnl"] is None  # costs unknown


@pytest.mark.asyncio
async def test_experiment_lifecycle(api_client):
    spec = {
        "experiment_id": "exp-test-001",
        "hypothesis": "Contextual ranking improves win rate.",
        "baseline_strategy_id": "ALT-ORB-01",
        "baseline_strategy_version": "1.0.0",
        "baseline_config_digest": "test-digest",
        "observed_problem": "Win rate 42% over 25 sessions.",
        "supporting_evidence": ["ev-perf-001"],
        "proposed_change": "Apply contextual ranking.",
        "expected_mechanism": "Higher RVOL candidates have stronger breakout velocity.",
        "required_datasets": ["CANDIDATES", "PERFORMANCE"],
        "evaluation_metrics": ["win_rate", "expectancy_gross"],
        "evaluation_periods": ["2026-01-01/2026-03-31"],
        "transaction_cost_assumptions": "COST_RESERVE_PER_SHARE",
        "acceptance_criteria": ["variant win_rate > baseline + 5pp"],
        "out_of_sample_methodology": "Walk-forward 60/20",
        "created_at": _now(),
    }
    r1 = await api_client.post("/v1/experiments", json=spec)
    assert r1.status_code == 201

    result = {
        "result_id": "res-test-001",
        "source_type": "HISTORICAL_REPLAY",
        "baseline_metrics": {"win_rate": 0.42, "expectancy_gross": 18.5},
        "variant_metrics": {"win_rate": 0.47, "expectancy_gross": 23.1},
        "metrics_to_compare": ["win_rate", "expectancy_gross"],
        "is_bar_modeled": True,
        "volume_approximated": True,
        "no_intraday_capital_reuse": True,
        "sample_size": 25,
        "out_of_sample": False,
    }
    r2 = await api_client.post("/v1/experiments/exp-test-001/results", json=result)
    assert r2.status_code == 201
    comp = r2.json()["comparison"]
    assert comp["win_rate"]["direction"] == "IMPROVED"

    r3 = await api_client.get("/v1/experiments/exp-test-001")
    assert r3.status_code == 200
    assert len(r3.json()["results"]) == 1


@pytest.mark.asyncio
async def test_fixture_isolation(api_client):
    """Synthetic fixture records must not appear in operational intelligence retrieval."""
    # Create a fixture-tagged intelligence record
    snap = {
        "snapshot_id": "fixture-snap-isolation",
        "snapshot_type": "MARKET",
        "context": FIXTURE_CONTEXT,
        "source_ref": "fixture",
        "content_digest": "iso001",
        "observed_at": _now(),
        "available_at": _now(),
        "quality": "COMPLETE",
        "payload": {},
    }
    await api_client.post("/v1/snapshots", json=snap)

    record = {
        "intelligence_id": "intel-fixture-iso-001",
        "producer_run_id": "run-iso",
        "skill_name": "market-regime",
        "skill_version": "1.0.0",
        "model_id": "deterministic",
        "context": FIXTURE_CONTEXT,
        "input_snapshot_ids": ["fixture-snap-isolation"],
        "as_of": _now(),
        "valid_until": _future(),
        "status": "INSUFFICIENT_DATA",
        "evidence": [],
        "findings": [],
        "metrics": {},
        "typed_output": None,
        "typed_output_type": "MarketRegimeAssessment",
        "summary": "fixture",
    }
    await api_client.post("/v1/intelligence", json=record)

    # Operational retrieval should exclude fixtures
    resp = await api_client.get(
        "/v1/intelligence",
        params={"exclude_fixtures": True},
    )
    assert resp.status_code == 200
    items = resp.json()["items"]
    for item in items:
        assert item["source_type"] != "SYNTHETIC_FIXTURE"


@pytest.mark.asyncio
async def test_import_backend_requires_config(api_client):
    """Backend import returns 503 when BACKEND_BASE_URL not configured."""
    resp = await api_client.post("/v1/import/backend", json={})
    assert resp.status_code == 503


@pytest.mark.asyncio
async def test_execution_analytics_endpoint(api_client):
    payload = {
        "orders": [
            {
                "order_id": "ord-001",
                "side": "buy",
                "status": "filled",
                "requested_qty": "100",
                "filled_qty": "100",
                "reference_price": "175.00",
                "fill_price": "175.10",
            }
        ]
    }
    resp = await api_client.post("/v1/analytics/execution", json=payload)
    assert resp.status_code == 200
    data = resp.json()
    assert data["total_orders"] == 1
    assert data["filled"] == 1


@pytest.mark.asyncio
async def test_execution_analytics_market_impact(api_client):
    """Market impact estimate is computed when participation_rate and daily_volatility_pct provided."""
    payload = {
        "orders": [],
        "participation_rate": 0.005,       # 0.5% of ADV
        "daily_volatility_pct": 0.02,      # 2% daily vol
    }
    resp = await api_client.post("/v1/analytics/execution", json=payload)
    assert resp.status_code == 200
    data = resp.json()
    assert "market_impact_estimate_bps" in data
    impact = float(data["market_impact_estimate_bps"])
    # Expected: 0.5 * 0.02 * sqrt(0.005) * 10000 ≈ 7.07 bps
    assert 5.0 < impact < 12.0


@pytest.mark.asyncio
async def test_execution_analytics_market_impact_zero_participation(api_client):
    """Zero participation_rate returns zero impact."""
    payload = {
        "orders": [],
        "participation_rate": 0.0,
        "daily_volatility_pct": 0.02,
    }
    resp = await api_client.post("/v1/analytics/execution", json=payload)
    assert resp.status_code == 200
    data = resp.json()
    assert data.get("market_impact_estimate_bps") == "0"


@pytest.mark.asyncio
async def test_execution_analytics_market_impact_invalid_vol(api_client):
    """Zero daily_volatility_pct returns error field, not 500."""
    payload = {
        "orders": [],
        "participation_rate": 0.005,
        "daily_volatility_pct": 0.0,
    }
    resp = await api_client.post("/v1/analytics/execution", json=payload)
    assert resp.status_code == 200
    data = resp.json()
    assert data.get("market_impact_estimate_bps") is None
    assert "market_impact_error" in data


@pytest.mark.asyncio
async def test_performance_analytics_extended_metrics(api_client):
    """Extended risk metrics (Sortino, Calmar, VaR, IR) are computed when returns provided."""
    payload = {
        "trades": [
            {"gross_pnl": "100", "costs_known": False},
            {"gross_pnl": "-50", "costs_known": False},
            {"gross_pnl": "75", "costs_known": False},
            {"gross_pnl": "-25", "costs_known": False},
        ],
        "equity_curve": [100000, 100100, 100050, 100125, 100100],
        # 25 returns for VaR (needs ≥20)
        "returns": [
            "0.010", "-0.005", "0.008", "-0.003", "0.012",
            "0.007", "-0.008", "0.015", "-0.002", "0.009",
            "0.011", "-0.006", "0.004", "-0.009", "0.013",
            "0.006", "-0.007", "0.010", "-0.004", "0.014",
            "0.008", "-0.003", "0.009", "-0.001", "0.011",
        ],
        "benchmark_returns": [
            "0.005", "0.005", "0.005", "0.005", "0.005",
            "0.005", "0.005", "0.005", "0.005", "0.005",
            "0.005", "0.005", "0.005", "0.005", "0.005",
            "0.005", "0.005", "0.005", "0.005", "0.005",
            "0.005", "0.005", "0.005", "0.005", "0.005",
        ],
        "risk_free_rate": "0",
        "periods_per_year": 252,
    }
    resp = await api_client.post("/v1/analytics/performance", json=payload)
    assert resp.status_code == 200
    data = resp.json()
    # Base metrics still present
    assert data["closed_trade_count"] == 4
    assert data["win_rate"] == "0.5"
    # Extended metrics present
    assert "sortino_ratio" in data
    assert "historical_var_95" in data
    assert "calmar_ratio" in data
    assert "information_ratio" in data
    # Sortino should be positive (mean > rfr, downside exists)
    assert data["sortino_ratio"] is not None
    assert float(data["sortino_ratio"]) > 0
    # VaR present (25 returns >= 20 minimum)
    assert data["historical_var_95"] is not None
    # IR present (benchmark provided, same length)
    assert data["information_ratio"] is not None


@pytest.mark.asyncio
async def test_market_data_daily_endpoint_shape(api_client):
    """market-data/daily returns expected structure — available=False gracefully if yfinance absent."""
    resp = await api_client.get(
        "/v1/market-data/daily",
        params={"symbols": "SPY", "days": "5"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert "symbols" in body
    assert "source_type" in body
    assert body["source_type"] == "PUBLIC_OBSERVATION"
    assert "retrieved_at" in body
    assert "limitations" in body
    assert "SPY" in body["symbols"]
    spy = body["symbols"]["SPY"]
    # Must have available flag regardless of whether yfinance succeeded
    assert "available" in spy


@pytest.mark.asyncio
async def test_market_data_regime_inputs_shape(api_client):
    """regime-inputs returns expected keys and source_type regardless of yfinance availability."""
    resp = await api_client.get("/v1/market-data/regime-inputs")
    assert resp.status_code == 200
    body = resp.json()
    assert "source_type" in body
    assert body["source_type"] == "PUBLIC_OBSERVATION"
    assert "retrieved_at" in body
    assert "limitations" in body
    assert "spy_available" in body
    assert "qqq_available" in body
    assert "vix_available" in body


@pytest.mark.asyncio
async def test_market_data_sec_filings_nonsense_symbol(api_client):
    """SEC filings for a nonsense symbol returns available=False gracefully."""
    resp = await api_client.get(
        "/v1/market-data/sec-filings",
        params={"symbol": "ZZZZ999XYZ", "forms": "8-K"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert "source_type" in body
    assert body["source_type"] == "PUBLIC_OBSERVATION"
    assert "available" in body
    assert "filings" in body
    assert "limitations" in body
    # CIK lookup will fail for a nonsense symbol
    if not body["available"]:
        assert len(body["limitations"]) > 0


@pytest.mark.asyncio
async def test_market_data_news_no_token(api_client):
    """News endpoint returns available=False gracefully when MARKETAUX_API_TOKEN absent."""
    resp = await api_client.get(
        "/v1/market-data/news",
        params={"symbols": "NVDA", "max_articles": "5"},
    )
    assert resp.status_code == 200
    body = resp.json()
    # In test env, MARKETAUX_API_TOKEN is empty → available=False
    assert "articles" in body
    assert isinstance(body["articles"], list)
    assert "limitations" in body
    # If not available, limitations must explain why
    if not body.get("available"):
        assert len(body["limitations"]) > 0


@pytest.mark.asyncio
async def test_db_stats_shape(api_client):
    """DB stats endpoint returns expected structure with all tables."""
    resp = await api_client.get("/v1/db/stats")
    assert resp.status_code == 200
    body = resp.json()
    assert "tables" in body
    assert "intelligence" in body["tables"]
    assert "snapshots" in body["tables"]
    assert "quarantine_log" in body["tables"]
    assert "experiments" in body["tables"]
    assert "experiment_results" in body["tables"]
    assert "total_rows" in body
    assert "file_size_bytes" in body  # None for :memory:, int for file
    assert "retention_config" in body
    assert body["retention_config"]["intel_retention_days"] > 0
    assert body["retention_config"]["snapshot_retention_days"] > 0
    assert body["retention_config"]["fixture_retention_days"] > 0
    assert "has_alerts" in body


@pytest.mark.asyncio
async def test_db_purge_dry_run(api_client):
    """Purge dry_run=true returns eligible counts without deleting anything."""
    resp = await api_client.post("/v1/db/purge?dry_run=true")
    assert resp.status_code == 200
    body = resp.json()
    assert body["dry_run"] is True
    assert "intelligence" in body
    assert "snapshots" in body
    assert "total_eligible" in body
    assert body["intelligence"]["dry_run"] is True
    assert body["snapshots"]["dry_run"] is True
    assert isinstance(body["total_eligible"], int)


def _purge_snap(snap_id: str, source_type: str = "SYNTHETIC_FIXTURE", environment: str = "test") -> dict:
    return {
        "snapshot_id": snap_id,
        "snapshot_type": "MARKET",
        "context": {
            "installation_id": "purge-test",
            "environment": environment,
            "account_ref": "purge-acct",
            "strategy_id": "PURGE-TEST",
            "strategy_version": "1.0.0",
            "config_digest": "purge-digest",
            "data_feed": "iex",
            "source_type": source_type,
        },
        "source_ref": "purge-test",
        "observed_at": "2026-01-01T10:00:00+00:00",
        "available_at": "2026-01-01T10:00:00+00:00",
        "quality": "COMPLETE",
        "payload": {"test": True},
    }


async def _backdate_snapshot(snap_id: str, days: int) -> None:
    from alt_agi.storage.duckdb_database import get_duck
    db = get_duck()
    await db.run_async(lambda: db._db.execute(
        "UPDATE snapshots SET recorded_at = recorded_at - to_days(CAST(? AS INTEGER)) WHERE snapshot_id=?",
        [days, snap_id],
    ))


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["0", "-1", "-36500"])
async def test_db_purge_rejects_non_positive_retention_override(api_client, bad):
    """Retention overrides < 1 would make every row eligible; they must be rejected."""
    for param in ("fixture_retention_days", "intel_retention_days", "snapshot_retention_days"):
        resp = await api_client.post(f"/v1/db/purge?dry_run=false&{param}={bad}")
        assert resp.status_code == 422, (param, bad, resp.text)


@pytest.mark.asyncio
async def test_db_purge_fixture_window_deletes_only_old_synthetic(api_client):
    """Old SYNTHETIC_FIXTURE snapshots are purged; fresh ones and quarantined ones survive."""
    for sid in ("purge-old-fixture", "purge-new-fixture"):
        r = await api_client.post("/v1/snapshots", json=_purge_snap(sid))
        assert r.status_code == 201
    r = await api_client.post("/v1/snapshots", json=_purge_snap("purge-old-quarantined", "PAPER_ACTUAL", "paper"))
    assert r.status_code == 201, r.text
    r = await api_client.post("/v1/quarantine/snapshots/purge-old-quarantined", json={"reason": "mislabeled"})
    assert r.status_code == 200
    await _backdate_snapshot("purge-old-fixture", 30)
    await _backdate_snapshot("purge-old-quarantined", 30)

    resp = await api_client.post("/v1/db/purge?dry_run=true&fixture_retention_days=7")
    assert resp.status_code == 200
    assert resp.json()["snapshots"]["fixture_snapshots_eligible"] == 1

    resp2 = await api_client.post("/v1/db/purge?dry_run=false&fixture_retention_days=7")
    assert resp2.status_code == 200
    assert resp2.json()["snapshots"]["fixture_snapshots_deleted"] == 1

    r = await api_client.get("/v1/snapshots?limit=100&exclude_fixtures=false")
    remaining = {s["snapshot_id"] for s in r.json()["items"]}
    assert "purge-old-fixture" not in remaining
    assert "purge-new-fixture" in remaining
    assert "purge-old-quarantined" in remaining  # audit record, never purged


@pytest.mark.asyncio
async def test_db_purge_config_zero_disables_category(api_client, monkeypatch):
    """ALT_AGI_FIXTURE_RETENTION_DAYS=0 means 'disabled', not 'delete everything'."""
    from alt_agi.config import settings as _settings
    monkeypatch.setattr(_settings, "FIXTURE_RETENTION_DAYS", 0)
    r = await api_client.post("/v1/snapshots", json=_purge_snap("purge-disabled-fixture"))
    assert r.status_code == 201
    await _backdate_snapshot("purge-disabled-fixture", 3650)

    resp = await api_client.post("/v1/db/purge?dry_run=false")
    assert resp.status_code == 200
    body = resp.json()
    assert body["retention_used"]["fixture_retention_days"] is None
    assert body["snapshots"]["fixture_snapshots_deleted"] == 0
    assert "fixture" in body["snapshots"]["disabled_categories"]
    r = await api_client.get("/v1/snapshots?limit=100&exclude_fixtures=false")
    assert "purge-disabled-fixture" in {s["snapshot_id"] for s in r.json()["items"]}


@pytest.mark.asyncio
async def test_db_checkpoint(api_client):
    """Checkpoint endpoint completes without error."""
    resp = await api_client.post("/v1/db/checkpoint")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert "Checkpoint" in body["message"]


@pytest.mark.asyncio
async def test_pipeline_status_shape(api_client):
    """Pipeline status endpoint returns expected structure."""
    r = await api_client.get("/v1/pipeline/status")
    assert r.status_code == 200
    body = r.json()
    assert "enabled" in body
    assert "running" in body
    assert "total_runs" in body
    assert "total_errors" in body
    assert "config" in body
    cfg = body["config"]
    assert "poll_interval_seconds" in cfg
    assert "max_runtime_seconds" in cfg
    assert "agent_tier_enabled" in cfg
    assert isinstance(cfg["pipeline_enabled"], bool)  # shape check only — value depends on .env


@pytest.mark.asyncio
async def test_pipeline_trigger_no_snapshots(api_client):
    """Pipeline trigger returns triggered=False when no CANDIDATES snapshots exist."""
    r = await api_client.post("/v1/pipeline/trigger?session_date=2000-01-01")
    assert r.status_code == 200
    body = r.json()
    assert "triggered" in body
    # 2000-01-01 has no snapshots in the test DB
    assert body["triggered"] is False
    assert "reason" in body


@pytest.mark.asyncio
async def test_pipeline_runs_shape(api_client):
    """Pipeline runs endpoint returns expected list structure."""
    r = await api_client.get("/v1/pipeline/runs")
    assert r.status_code == 200
    body = r.json()
    assert "runs" in body
    assert "total_recorded" in body
    assert "showing" in body
    assert isinstance(body["runs"], list)


@pytest.mark.asyncio
async def test_typed_output_validated_against_schema(api_client):
    """MarketRegimeAssessment typed_output is Pydantic-validated on write."""
    snap = {
        "snapshot_id": "typed-output-validation-snap-001",
        "snapshot_type": "MARKET",
        "context": {
            "installation_id": "test-install",
            "environment": "test",
            "account_ref": "test-acct",
            "strategy_id": "TYPED-OUTPUT-TEST",
            "strategy_version": "1.0.0",
            "config_digest": "test-digest",
            "data_feed": "iex",
            "source_type": "SYNTHETIC_FIXTURE",
        },
        "source_ref": "test",
        "content_digest": "typed-output-snap-digest",
        "observed_at": "2026-01-01T10:00:00+00:00",
        "available_at": "2026-01-01T10:00:00+00:00",
        "quality": "COMPLETE",
        "payload": {},
    }
    r = await api_client.post("/v1/snapshots", json=snap,
                              headers={"Content-Type": "application/json"})
    assert r.status_code == 201

    bad_intel = {
        "intelligence_id": "typed-output-bad-regime-001",
        "producer_run_id": "test-runner",
        "skill_name": "market-regime",
        "skill_version": "1.0.0",
        "model_id": "deterministic",
        "context": snap["context"],
        "input_snapshot_ids": [],
        "as_of": "2026-01-01T10:00:00+00:00",
        "valid_until": "2026-01-01T14:00:00+00:00",
        "status": "COMPLETE",
        "evidence": [],
        "findings": [],
        "metrics": {},
        "typed_output": {
            "direction": "NOT_A_VALID_DIRECTION",  # invalid enum value
            "structure": "TRENDING",
            "volatility": "NORMAL",
            "methodology_id": "test",
            "methodology_version": "1.0.0",
            "observation_window_days": 5,
            "quantitative_features": {},
            "evidence_ids": [],
        },
        "typed_output_type": "MarketRegimeAssessment",
        "summary": "test",
    }
    r = await api_client.post("/v1/intelligence", json=bad_intel,
                              headers={"Content-Type": "application/json"})
    assert r.status_code == 422
    body = r.json()
    assert "errors" in body["detail"]
    assert any("MarketRegimeAssessment" in e for e in body["detail"]["errors"])


@pytest.mark.asyncio
async def test_typed_output_valid_market_regime_accepted(api_client):
    """Valid MarketRegimeAssessment typed_output is accepted without error."""
    intel = {
        "intelligence_id": "typed-output-valid-regime-001",
        "producer_run_id": "test-runner",
        "skill_name": "market-regime",
        "skill_version": "1.0.0",
        "model_id": "deterministic",
        "context": {
            "installation_id": "test-install",
            "environment": "test",
            "account_ref": "test-acct",
            "strategy_id": "TYPED-OUTPUT-TEST",
            "strategy_version": "1.0.0",
            "config_digest": "test-digest",
            "data_feed": "iex",
            "source_type": "SYNTHETIC_FIXTURE",
        },
        "input_snapshot_ids": [],
        "as_of": "2026-01-01T10:00:00+00:00",
        "valid_until": "2026-01-01T14:00:00+00:00",
        "status": "COMPLETE",
        "evidence": [],
        "findings": [],
        "metrics": {},
        "typed_output": {
            "direction": "BULLISH",
            "structure": "TRENDING",
            "volatility": "NORMAL",
            "methodology_id": "market-regime-deterministic-v1",
            "methodology_version": "1.0.0",
            "observation_window_days": 10,
            "quantitative_features": {},
            "evidence_ids": [],
        },
        "typed_output_type": "MarketRegimeAssessment",
        "summary": "BULLISH TRENDING NORMAL — deterministic",
    }
    r = await api_client.post("/v1/intelligence", json=intel,
                              headers={"Content-Type": "application/json"})
    assert r.status_code == 201


@pytest.mark.asyncio
async def test_generating_endpoint_shape(api_client):
    """Generating endpoint returns expected structure with no active entries."""
    r = await api_client.get("/v1/intelligence/generating")
    assert r.status_code == 200
    body = r.json()
    assert "generating" in body
    assert "count" in body
    assert isinstance(body["generating"], list)
    assert body["count"] == 0  # nothing generating in test environment


@pytest.mark.asyncio
async def test_gap_scanner_shape(api_client):
    """Gap scanner returns expected structure even when TV screener unavailable."""
    r = await api_client.get(
        "/v1/market-data/gap-scanner?min_gap_pct=2&min_rvol=1.5&limit=10",
    )
    assert r.status_code == 200
    body = r.json()
    assert "results" in body
    assert "source_type" in body
    assert body["source_type"] == "PUBLIC_OBSERVATION"
    assert "filters" in body
    assert isinstance(body["results"], list)


@pytest.mark.asyncio
async def test_etf_flow_shape(api_client):
    """ETF flow endpoint returns expected structure (TickerTrace may be unreachable in test)."""
    r = await api_client.get("/v1/market-data/etf-flow?period=daily&limit=5")
    assert r.status_code == 200
    body = r.json()
    # Either available=True with data, or available=False with limitations — both valid
    assert "available" in body or "data" in body or "limitations" in body


@pytest.mark.asyncio
async def test_sector_uptrend_shape(api_client):
    """Sector uptrend endpoint returns expected structure."""
    r = await api_client.get("/v1/market-data/sector-uptrend")
    assert r.status_code == 200
    body = r.json()
    assert "source_type" in body
    assert body["source_type"] == "PUBLIC_OBSERVATION"
    assert "verdict" in body
    assert "sectors" in body


@pytest.mark.asyncio
async def test_market_analytics_ftd_distribution(api_client):
    """Market analytics computes FTD and distribution day when OHLCV bars provided."""
    import random
    random.seed(42)
    bars = 30
    closes = [100.0 + i * 0.5 + random.uniform(-1, 1) for i in range(bars)]
    highs = [c + random.uniform(0, 2) for c in closes]
    lows = [c - random.uniform(0, 2) for c in closes]
    volumes = [1_000_000 + random.randint(-100_000, 200_000) for _ in range(bars)]

    r = await api_client.post(
        "/v1/analytics/market",
        json={
            "spy_returns": [0.01, -0.005, 0.015],
            "bar_closes": closes,
            "bar_opens": closes,
            "bar_highs": highs,
            "bar_lows": lows,
            "bar_volumes": volumes,
        },
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 200
    body = r.json()
    assert "follow_through_day" in body
    assert "distribution_day_count" in body
    assert body["follow_through_day"]["status"] in (
        "FTD_CONFIRMED", "RALLY_ATTEMPT", "UNDER_CORRECTION", "NO_CORRECTION", "INSUFFICIENT_DATA"
    )
    assert body["distribution_day_count"]["verdict"] in (
        "HEALTHY", "CAUTION", "DISTRIBUTION", "DANGER", "INSUFFICIENT_DATA"
    )


@pytest.mark.asyncio
async def test_performance_garch(api_client):
    """Performance analytics computes GARCH forecast when returns[] has >=60 entries."""
    import random
    random.seed(99)
    returns = [round(random.gauss(0.001, 0.015), 6) for _ in range(70)]
    r = await api_client.post(
        "/v1/analytics/performance",
        json={
            "trades": [],
            "returns": returns,
            "periods_per_year": 252,
            "forecast_horizon": 5,
        },
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 200
    body = r.json()
    assert "garch_forecast" in body
    gf = body["garch_forecast"]
    assert "available" in gf
    assert "garch_vol_ann" in gf
    assert "limitations" in gf


@pytest.mark.asyncio
async def test_session_today_shape(api_client):
    """Session today returns expected composite structure."""
    r = await api_client.get(
        "/v1/session/today?strategy_id=ALT-ORB-01&environment=paper",
    )
    assert r.status_code == 200
    body = r.json()
    assert "session_date" in body
    assert "readiness" in body
    assert "skills" in body
    assert "pipeline" in body
    assert "generating" in body
    assert "db" in body
    assert "ranking_ready" in body["readiness"]
    assert "skills_complete" in body["readiness"]
    for skill in ["market-regime", "opportunity-ranking", "performance-evaluation"]:
        assert skill in body["skills"]


@pytest.mark.asyncio
async def test_intelligence_list_has_more(api_client):
    """Intelligence list includes has_more field."""
    r = await api_client.get("/v1/intelligence?limit=50")
    assert r.status_code == 200
    body = r.json()
    assert "has_more" in body
    assert isinstance(body["has_more"], bool)


@pytest.mark.asyncio
async def test_snapshots_list_has_more(api_client):
    """Snapshots list includes has_more field."""
    r = await api_client.get("/v1/snapshots?limit=50")
    assert r.status_code == 200
    body = r.json()
    assert "has_more" in body
    assert isinstance(body["has_more"], bool)


@pytest.mark.asyncio
async def test_x_request_id_header(api_client):
    """Every response includes X-Request-ID header."""
    r = await api_client.get("/health")
    assert r.status_code == 200
    assert "x-request-id" in {k.lower() for k in r.headers.keys()}


@pytest.mark.asyncio
async def test_x_request_id_passthrough(api_client):
    """X-Request-ID from request is echoed back in response."""
    custom_id = "test-correlation-abc123"
    r = await api_client.get("/health", headers={"X-Request-ID": custom_id})
    assert r.status_code == 200
    assert r.headers.get("x-request-id") == custom_id


@pytest.mark.asyncio
async def test_events_stats(api_client):
    """Events stats endpoint returns expected structure."""
    r = await api_client.get("/v1/session/events/stats")
    assert r.status_code == 200
    body = r.json()
    assert "active_subscribers" in body
    assert "max_subscribers" in body
    assert body["max_subscribers"] == 100
    assert "history_size" in body


async def test_session_today_with_real_record(api_client):
    """session_today correctly reflects a published intelligence record."""
    from datetime import datetime, timezone, timedelta

    from alt_agi.market_calendar import session_date_et
    today = session_date_et()  # ET trading date, as /v1/session/today uses
    now = datetime.now(timezone.utc).isoformat()
    future = (datetime.now(timezone.utc) + timedelta(hours=4)).isoformat()

    intel = {
        "intelligence_id": f"session-today-test-{today}-unique",
        "producer_run_id": "test-session-today",
        "skill_name": "market-regime",
        "skill_version": "1.0.0",
        "model_id": "deterministic",
        "context": {
            "installation_id": "test-install",
            "environment": "paper",
            "account_ref": "test-acct-st",
            "strategy_id": "SESSION-TODAY-UNIT-TEST",
            "strategy_version": "1.0.0",
            "config_digest": "test-digest-st",
            "data_feed": "iex",
            "source_type": "PAPER_ACTUAL",
            "session_date": today,
        },
        "input_snapshot_ids": [],
        "as_of": now,
        "valid_until": future,
        "status": "COMPLETE",
        "evidence": [],
        "findings": [],
        "metrics": {"spy_vol": "0.18"},
        "typed_output": {
            "direction": "BULLISH",
            "structure": "TRENDING",
            "volatility": "NORMAL",
            "methodology_id": "test",
            "methodology_version": "1.0.0",
            "observation_window_days": 10,
            "quantitative_features": {},
            "evidence_ids": [],
        },
        "typed_output_type": "MarketRegimeAssessment",
        "summary": "BULLISH TRENDING NORMAL — test",
    }
    r = await api_client.post(
        "/v1/intelligence",
        json=intel,
        headers={"Authorization": "Bearer test-token", "Content-Type": "application/json"},
    )
    assert r.status_code == 201

    r = await api_client.get(
        "/v1/session/today?strategy_id=SESSION-TODAY-UNIT-TEST&environment=paper",
        headers={"Authorization": "Bearer test-token"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["readiness"]["skills_complete"] >= 1
    assert "market-regime" in body["readiness"]["complete_skills"]
    mr = body["skills"]["market-regime"]
    assert mr["has_record"] is True
    assert mr["status"] == "COMPLETE"
    assert mr["typed_output"]["direction"] == "BULLISH"


async def test_purge_actually_deletes(api_client):
    """Purge dry_run=false actually deletes fixture records older than the window."""
    r = await api_client.post("/v1/snapshots", json=_purge_snap("purge-deletion-test-snap-002"))
    assert r.status_code == 201
    await _backdate_snapshot("purge-deletion-test-snap-002", 2)

    r = await api_client.get("/v1/snapshots?limit=100&exclude_fixtures=false")
    assert "purge-deletion-test-snap-002" in [s["snapshot_id"] for s in r.json()["items"]]

    r = await api_client.post("/v1/db/purge?dry_run=false&fixture_retention_days=1")
    assert r.status_code == 200
    assert r.json()["dry_run"] is False

    r = await api_client.get("/v1/snapshots?limit=100&exclude_fixtures=false")
    assert "purge-deletion-test-snap-002" not in [s["snapshot_id"] for s in r.json()["items"]]


async def test_exclude_superseded_filters_list(api_client):
    """exclude_superseded=true (default) hides superseded records; =false shows them."""
    from datetime import datetime, timezone, timedelta

    now = datetime.now(timezone.utc).isoformat()
    future = (datetime.now(timezone.utc) + timedelta(hours=4)).isoformat()

    base_ctx = {
        "installation_id": "test",
        "environment": "test",
        "account_ref": "test",
        "strategy_id": "SUPERSEDE-TEST",
        "strategy_version": "1.0.0",
        "config_digest": "test",
        "data_feed": "iex",
        "source_type": "SYNTHETIC_FIXTURE",
    }
    typed_out = {
        "direction": "BULLISH", "structure": "TRENDING", "volatility": "NORMAL",
        "methodology_id": "test", "methodology_version": "1.0.0",
        "observation_window_days": 5, "quantitative_features": {}, "evidence_ids": [],
    }

    # Publish original record
    r = await api_client.post("/v1/intelligence", headers={"Authorization": "Bearer test-token", "Content-Type": "application/json"}, json={
        "intelligence_id": "supersede-orig-001", "producer_run_id": "test",
        "skill_name": "market-regime", "skill_version": "1.0.0", "model_id": "deterministic",
        "context": base_ctx, "input_snapshot_ids": [], "as_of": now, "valid_until": future,
        "status": "COMPLETE", "evidence": [], "findings": [], "metrics": {},
        "typed_output": typed_out, "typed_output_type": "MarketRegimeAssessment", "summary": "orig",
    })
    assert r.status_code == 201

    # Publish superseding record
    r = await api_client.post("/v1/intelligence", headers={"Authorization": "Bearer test-token", "Content-Type": "application/json"}, json={
        "intelligence_id": "supersede-new-001", "producer_run_id": "test",
        "skill_name": "market-regime", "skill_version": "1.0.0", "model_id": "hermes",
        "context": base_ctx, "input_snapshot_ids": [], "as_of": now, "valid_until": future,
        "status": "COMPLETE", "evidence": [], "findings": [], "metrics": {},
        "typed_output": typed_out, "typed_output_type": "MarketRegimeAssessment", "summary": "upgraded",
        "supersedes_id": "supersede-orig-001",
    })
    assert r.status_code == 201

    # With exclude_superseded=true (default), only new record visible
    r = await api_client.get(
        "/v1/intelligence?strategy_id=SUPERSEDE-TEST&exclude_expired=false&exclude_fixtures=false&exclude_superseded=true",
        headers={"Authorization": "Bearer test-token"},
    )
    ids = [i["intelligence_id"] for i in r.json()["items"]]
    assert "supersede-new-001" in ids
    assert "supersede-orig-001" not in ids  # hidden — it was superseded

    # With exclude_superseded=false, both records visible
    r = await api_client.get(
        "/v1/intelligence?strategy_id=SUPERSEDE-TEST&exclude_expired=false&exclude_fixtures=false&exclude_superseded=false",
        headers={"Authorization": "Bearer test-token"},
    )
    ids_all = [i["intelligence_id"] for i in r.json()["items"]]
    assert "supersede-new-001" in ids_all
    assert "supersede-orig-001" in ids_all
