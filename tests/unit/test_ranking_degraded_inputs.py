"""Opportunity ranking must not read as catalyst/regime-aware when those upstream skills
failed: the inputs are recorded as limitations + metrics.degraded_inputs, and the
pipeline run entry is marked degraded (review finding 1c)."""
from __future__ import annotations

from unittest.mock import patch

import pytest

import alt_agi.pipeline.runner as runner_mod
from alt_agi.config import settings
from alt_agi.pipeline.deterministic import DeterministicSkillRunner
from tests.unit.test_strategy_scoping import _runner

_SNAP = {
    "snapshot_id": "snap-c1", "content_digest": "abcdef0123456789ffff",
    "context": {"strategy_id": "ALT-ORB-01", "environment": "paper", "source_type": "PAPER_ACTUAL"},
    "payload": {"candidates": [
        {"symbol": "NVDA", "baseline_rank": 1, "relative_volume": "3", "atr": "4",
         "or_open": "100", "or_low": "99", "static_eligible": True},
    ]},
}
_REGIME = {"intelligence_id": "r", "status": "COMPLETE",
           "typed_output": {"direction": "BULLISH", "structure": "TRENDING", "volatility": "NORMAL"}}
_CATALYST = {"intelligence_id": "c", "status": "COMPLETE",
             "typed_output": {"catalysts": [{"symbol": "NVDA", "status": "CONFIRMED",
                                             "catalyst_type": "EARNINGS_SURPRISE"}]}}


def _rank(regime, catalyst, upstream_errors=None) -> dict:
    r = _runner("ALT-ORB-01")

    def fake_post(path, body):
        if path == "/v1/analytics/ranking":
            return {"rankings": [{"symbol": "NVDA", "baseline_rank": 1, "contextual_rank": 1,
                                  "feature_contributions": {}}]}
        return body

    with patch.object(r, "_get", side_effect=lambda p, params=None: {"items": []}), \
         patch.object(r, "_post", side_effect=fake_post) as post, \
         patch("alt_agi.adapters.yahoo_finance._fetch_spy_premarket_gap_sync",
               return_value={"available": False, "direction": "flat", "gap_pct": 0}), \
         patch("alt_agi.adapters.yahoo_finance.fetch_ah_data_batch_sync", return_value={}):
        r.run_opportunity_ranking(_SNAP, regime, catalyst, upstream_errors=upstream_errors)
    return [c[0][1] for c in post.call_args_list if c[0][0] == "/v1/intelligence"][0]


def test_ranking_with_all_inputs_is_not_degraded():
    rec = _rank(_REGIME, _CATALYST)
    assert rec["metrics"]["degraded_inputs"] == []
    assert not any(lim.startswith(("CATALYST_UNAVAILABLE", "REGIME_UNAVAILABLE")) for lim in rec["limitations"])


def test_ranking_records_failed_catalyst_research():
    rec = _rank(_REGIME, None, {"catalyst_research": "HTTP 422 supersedes_id owned by legacy"})
    assert rec["metrics"]["degraded_inputs"] == ["CATALYST_UNAVAILABLE"]
    lim = rec["limitations"][0]
    assert lim.startswith("CATALYST_UNAVAILABLE: catalyst-research failed (HTTP 422")
    assert "NOT catalyst-aware" in lim
    assert "DEGRADED inputs: CATALYST_UNAVAILABLE" in rec["summary"]


def test_ranking_records_failed_regime_and_missing_catalysts():
    rec = _rank(None, None, {"market_regime": "boom"})
    assert rec["metrics"]["degraded_inputs"] == ["REGIME_UNAVAILABLE", "CATALYST_UNAVAILABLE"]
    assert "produced no record" in rec["limitations"][1]


@pytest.mark.asyncio
async def test_run_entry_reflects_upstream_failure(monkeypatch):
    monkeypatch.setattr(settings, "AGENT_URL", "")
    monkeypatch.setattr(settings, "PIPELINE_NEMOTRON_URL", "")
    runner_mod.shutdown_executor()
    seen: dict = {}

    def regime(self):
        return {"created": True, **_REGIME}

    def catalyst(self, symbols):
        raise RuntimeError("POST /v1/intelligence 422")

    def ranking(self, snap, regime_record, catalyst_record, upstream_errors=None):
        seen.update(regime=regime_record, catalyst=catalyst_record, errors=upstream_errors)
        return {"created": True, "typed_output": {"completeness": "COMPLETE"},
                "degraded_inputs": ["CATALYST_UNAVAILABLE"]}

    with patch.object(DeterministicSkillRunner, "run_market_regime", regime), \
         patch.object(DeterministicSkillRunner, "run_catalyst_research", catalyst), \
         patch.object(DeterministicSkillRunner, "run_opportunity_ranking", ranking):
        await runner_mod._run_pipeline_for_snapshot(_SNAP, "http://unused", "t", "2026-12-16")
    runner_mod.shutdown_executor()
    assert seen["catalyst"] is None
    assert seen["errors"] == {"catalyst_research": "POST /v1/intelligence 422"}
    entry = runner_mod.state().run_log[-1]
    assert entry["status"] == "degraded"
    assert entry["steps"]["catalyst_research"]["status"] == "error"
    assert entry["steps"]["opportunity_ranking"]["status"] == "degraded"
    assert entry["steps"]["opportunity_ranking"]["degraded_inputs"] == ["CATALYST_UNAVAILABLE"]
