"""Re-running market-regime / catalyst-research after their fixed-id record expired must
not 409 (finding 5): the pipeline re-publishes under <id>-r<ts>, superseding the expired
record, instead of failing and leaving the ranking on a NEUTRAL regime / no catalysts."""
from __future__ import annotations

import os
from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

os.environ.setdefault("ALT_AGI_ENVIRONMENT", "test")
os.environ.setdefault("ALT_AGI_DB_PATH", ":memory:")

from alt_agi.main import app  # noqa: E402
from alt_agi.pipeline.deterministic import DeterministicSkillRunner  # noqa: E402
from alt_agi.storage.duckdb_database import DuckDatabase, set_duck  # noqa: E402
from tests.unit.test_decision_layer import _regime_get  # noqa: E402

SESSION = "2026-12-15"   # a past session: every record written here is already expired


async def _noop_monitor(*a, **k):
    return None


@pytest.fixture
def client():
    db = DuckDatabase(":memory:")
    db.connect()
    set_duck(db)
    with patch("alt_agi.main.freshness_mod.run_monitor", new=_noop_monitor):
        yield TestClient(app)
    db.close()


def _ctx(**over):
    ctx = {"installation_id": "pipeline-runner-01", "environment": "paper", "account_ref": "acct",
           "strategy_id": "ALT-ORB-01", "strategy_version": "1.1.0", "config_digest": "cfg",
           "session_date": SESSION, "data_feed": "iex", "source_type": "PUBLIC_OBSERVATION"}
    ctx.update(over)
    return ctx


def _wire(runner: DeterministicSkillRunner, client: TestClient, other_get) -> None:
    """Route /v1/intelligence* to the real app (real 409 semantics), the rest to fakes."""
    def _get(path, params=None):
        if path.startswith("/v1/intelligence"):
            resp = client.get(path, params=dict(params or {}))
            resp.raise_for_status()
            return resp.json()
        return other_get(path, params)

    def _post(path, body):
        if path == "/v1/analytics/market":
            return {}
        resp = client.post(path, json=body)
        resp.raise_for_status()
        return resp.json()

    runner._get = _get
    runner._post = _post


def test_market_regime_rerun_after_expiry_supersedes_instead_of_409(client):
    t1 = datetime(2026, 12, 15, 14, 36, tzinfo=timezone.utc)   # 09:36 ET — open refresh
    t2 = datetime(2026, 12, 15, 19, 0, tzinfo=timezone.utc)    # 14:00 ET — after the 4h expiry
    for t in (t1, t2):
        r = DeterministicSkillRunner(base_url="http://test", token="t", strategy_context=_ctx(),
                                     session_date=SESSION)
        _wire(r, client, _regime_get([]))
        with patch("alt_agi.pipeline.deterministic._now_utc", return_value=t):
            out = r.run_market_regime()
    assert out["intelligence_id"] == f"market-regime-{SESSION}-open-r{int(t2.timestamp())}"
    assert out["supersedes_id"] == f"market-regime-{SESSION}-open"
    stored = client.get(f"/v1/intelligence/market-regime-{SESSION}-open-r{int(t2.timestamp())}").json()
    assert datetime.fromisoformat(stored["as_of"]) == t2
    assert stored["supersedes_id"] == f"market-regime-{SESSION}-open"


def test_catalyst_research_rerun_after_expiry_supersedes_instead_of_409(client):
    def other_get(path, params=None):
        if path == "/v1/market-data/sec-filings":
            return {"available": True, "filings": []}
        raise AssertionError(path)

    t1 = datetime(2026, 12, 15, 14, 36, tzinfo=timezone.utc)
    t2 = datetime(2026, 12, 15, 19, 0, tzinfo=timezone.utc)
    ids = []
    for t in (t1, t2):
        r = DeterministicSkillRunner(base_url="http://test", token="t", strategy_context=_ctx(),
                                     session_date=SESSION, extractor=None)
        _wire(r, client, other_get)
        with patch("alt_agi.pipeline.deterministic._now_utc", return_value=t), \
             patch("alt_agi.adapters.marketaux.MarketauxAdapter.news_for_symbols_sync",
                   return_value={"available": False, "articles": []}):
            out = r.run_catalyst_research(["NVDA"])
        ids.append(out["intelligence_id"])
    assert ids[1] == f"{ids[0]}-r{int(t2.timestamp())}"
    assert out["supersedes_id"] == ids[0]
