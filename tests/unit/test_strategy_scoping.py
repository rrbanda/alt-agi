"""Pipeline id scoping: market-wide public records are strategy-neutral (__market__),
strategy-specific records (catalyst-research, opportunity-ranking) carry the strategy
in their intelligence_id so two strategies never collide on one id."""
from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import patch

from alt_agi.contracts.core import MARKET_WIDE_STRATEGY_ID, CandidateRanking
from alt_agi.pipeline import runner as runner_mod
from alt_agi.pipeline.deterministic import DeterministicSkillRunner, _strategy_tag
from tests.unit.test_decision_layer import _regime_get, _research_runner

_SESSION = "2026-12-16"


def _runner(strategy_id: str) -> DeterministicSkillRunner:
    return DeterministicSkillRunner(
        base_url="http://unused", token="t",
        strategy_context={"strategy_id": strategy_id, "environment": "paper",
                          "source_type": "PAPER_ACTUAL", "installation_id": "x",
                          "account_ref": "acct-1", "config_digest": "cfg-1",
                          "session_date": _SESSION},
        session_date=_SESSION, timeout=1.0,
    )


def test_strategy_tag_is_id_safe():
    assert _strategy_tag("ALT-ORB-01") == "alt-orb-01"
    assert _strategy_tag("My Strat/2") == "my-strat-2"
    assert _strategy_tag("") == "nostrategy"
    assert _strategy_tag(None) == "nostrategy"


def test_market_regime_is_strategy_neutral():
    """The regime idempotency read and the record are market-wide, whichever strategy's
    snapshot triggered the run — so a second strategy finds it instead of 409-ing."""
    for strat in ("ALT-ORB-01", "ALT-ORB-02"):
        r = _runner(strat)
        gets: list[dict] = []

        def fake_get(path, params=None, _inner=_regime_get([])):
            if path == "/v1/intelligence":
                gets.append(dict(params or {}))
            return _inner(path, params)

        pre = datetime(2026, 12, 16, 13, 30, tzinfo=timezone.utc)
        with patch.object(r, "_get", side_effect=fake_get), \
             patch.object(r, "_post", side_effect=lambda p, b: {} if p == "/v1/analytics/market" else b) as post, \
             patch("alt_agi.pipeline.deterministic._now_utc", return_value=pre):
            r.run_market_regime()
        rec = [c[0][1] for c in post.call_args_list if c[0][0] == "/v1/intelligence"][0]
        assert gets[0]["strategy_id"] == MARKET_WIDE_STRATEGY_ID
        assert rec["context"]["strategy_id"] == MARKET_WIDE_STRATEGY_ID
        assert rec["context"]["account_ref"] == "" and rec["context"]["config_digest"] == ""
        assert rec["context"]["source_type"] == "PUBLIC_OBSERVATION"
        assert rec["intelligence_id"] == "market-regime-2026-12-16"


def test_catalyst_research_id_is_strategy_scoped():
    ids = {}
    for strat in ("ALT-ORB-01", "ALT-ORB-02"):
        r, fake_get = _research_runner({"NVDA": []}, {})
        r._ctx = {**r._ctx, "strategy_id": strat}
        with patch.object(r, "_get", side_effect=fake_get), \
             patch.object(r, "_post", side_effect=lambda p, b: b) as post, \
             patch("alt_agi.adapters.marketaux.MarketauxAdapter.news_for_symbols_sync",
                   return_value={"available": False, "articles": []}):
            r.run_catalyst_research(["NVDA"])
        ids[strat] = post.call_args[0][1]["intelligence_id"]
    assert ids["ALT-ORB-01"].startswith("catalyst-research-2026-12-16-alt-orb-01-")
    assert ids["ALT-ORB-02"].startswith("catalyst-research-2026-12-16-alt-orb-02-")
    # Same symbol set → same digest suffix; only the strategy component differs.
    assert ids["ALT-ORB-01"].split("-")[-1] == ids["ALT-ORB-02"].split("-")[-1]


def _run_ranking(strategy_id: str) -> dict:
    r = _runner(strategy_id)
    snapshot = {
        "snapshot_id": "snap-c1", "content_digest": "abcdef0123456789ffff",
        "payload": {"candidates": [
            {"symbol": "NVDA", "baseline_rank": 1, "relative_volume": "3", "atr": "4",
             "or_open": "100", "or_low": "99", "static_eligible": True},
            {"symbol": "AMD", "baseline_rank": 2, "relative_volume": "2", "atr": "3",
             "or_open": "50", "or_low": "49", "static_eligible": True},
        ]},
    }

    def fake_post(path, body):
        if path == "/v1/analytics/ranking":
            return {"rankings": [
                {"symbol": "NVDA", "baseline_rank": 1, "contextual_rank": 1, "feature_contributions": {}},
                {"symbol": "AMD", "baseline_rank": 2, "contextual_rank": 2, "feature_contributions": {}},
            ]}
        return body

    with patch.object(r, "_get", side_effect=lambda p, params=None: {"items": []}), \
         patch.object(r, "_post", side_effect=fake_post) as post, \
         patch.object(r, "_stored", side_effect=lambda res, rec: rec):
        r.run_opportunity_ranking(snapshot, None, None)
    return [c[0][1] for c in post.call_args_list if c[0][0] == "/v1/intelligence"][0]


def test_opportunity_ranking_id_is_strategy_scoped_and_tier_is_declared():
    rec1, rec2 = _run_ranking("ALT-ORB-01"), _run_ranking("ALT-ORB-02")
    assert rec1["intelligence_id"] == "opportunity-ranking-2026-12-16-alt-orb-01-abcdef0123456789"
    assert rec2["intelligence_id"] == "opportunity-ranking-2026-12-16-alt-orb-02-abcdef0123456789"
    # The pipeline's tier field is part of the declared RankingEntry contract.
    parsed = CandidateRanking.model_validate(rec1["typed_output"])
    assert [(e.symbol, e.tier) for e in parsed.rankings] == [("NVDA", "approved"), ("AMD", "doubtful")]


def test_runner_public_contexts_are_market_wide():
    ctx = runner_mod._public_ctx(_SESSION)
    assert ctx["strategy_id"] == MARKET_WIDE_STRATEGY_ID
    assert ctx["source_type"] == "PUBLIC_OBSERVATION"
