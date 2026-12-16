"""Contract model validation tests."""
from __future__ import annotations

import pytest
from datetime import datetime, timezone, timedelta
from decimal import Decimal
import pydantic

from alt_agi.contracts.core import (
    StrategyContext, SourceType, SourceSnapshot, SnapshotType, DataQuality,
    IntelligenceRecord, IntelligenceStatus, EvidenceEntry,
    MarketRegimeAssessment, MarketDirection, MarketStructure, VolatilityLevel,
    TailScenario, CandidateRanking, RankingEntry, RankingCompleteness,
    content_digest,
)

UTC = timezone.utc
_now = lambda: datetime.now(UTC)
_future = lambda h=24: datetime.now(UTC) + timedelta(hours=h)


CONTEXT = StrategyContext(
    installation_id="test-install",
    environment="test",
    account_ref="test-acct",
    strategy_id="ALT-ORB-01",
    strategy_version="1.0.0",
    config_digest="digest-01",
    data_feed="iex",
    source_type=SourceType.SYNTHETIC_FIXTURE,
)


def test_naive_timestamp_rejected():
    with pytest.raises(pydantic.ValidationError):
        EvidenceEntry(
            evidence_id="ev-001",
            source="test",
            source_reference="ref-001",
            observed_at=datetime(2026, 1, 1, 9, 30),  # naive
            available_at=datetime(2026, 1, 1, 9, 31),
            description="test",
        )


def test_valid_evidence_entry():
    ev = EvidenceEntry(
        evidence_id="ev-001",
        source="MARKET",
        source_reference="snap-001",
        observed_at=_now(),
        available_at=_now(),
        description="Market snapshot evidence",
    )
    assert ev.evidence_id == "ev-001"


def test_intelligence_record_valid_until_before_as_of_rejected():
    with pytest.raises(pydantic.ValidationError):
        IntelligenceRecord(
            intelligence_id="intel-001",
            producer_run_id="run-001",
            skill_name="market-regime",
            skill_version="1.0.0",
            model_id="deterministic",
            context=CONTEXT,
            input_snapshot_ids=[],
            as_of=_future(2),
            valid_until=_now(),  # before as_of
            status=IntelligenceStatus.COMPLETE,
            evidence=[],
            findings=[],
            metrics={},
            typed_output=None,
            summary="test",
        )


def test_intelligence_record_nonfinite_metric_rejected():
    with pytest.raises(pydantic.ValidationError):
        IntelligenceRecord(
            intelligence_id="intel-002",
            producer_run_id="run-002",
            skill_name="market-regime",
            skill_version="1.0.0",
            model_id="deterministic",
            context=CONTEXT,
            input_snapshot_ids=[],
            as_of=_now(),
            valid_until=_future(),
            status=IntelligenceStatus.COMPLETE,
            evidence=[],
            findings=[],
            metrics={"bad_metric": float("inf")},
            typed_output=None,
            summary="test",
        )


def test_market_regime_assessment_valid():
    regime = MarketRegimeAssessment(
        direction=MarketDirection.BULLISH,
        structure=MarketStructure.TRENDING,
        volatility=VolatilityLevel.NORMAL,
        methodology_id="market-regime-v1",
        methodology_version="1.0.0",
        observation_window_days=14,
        quantitative_features={"spy_gap": "0.002"},
        evidence_ids=["ev-001"],
    )
    assert regime.direction == MarketDirection.BULLISH


def test_candidate_ranking_complete():
    ranking = CandidateRanking(
        candidate_snapshot_id="snap-cand-001",
        candidate_content_digest="abc123",
        ranking_method_id="contextual-rvol-v1",
        ranking_method_version="1.0.0",
        feature_definition_version="1.0.0",
        completeness=RankingCompleteness.COMPLETE,
        rankings=[
            RankingEntry(
                symbol="AAPL",
                baseline_rank=1,
                contextual_rank=1,
                feature_contributions={"relative_volume": 0.42},
                evidence_ids=["ev-cand-001"],
            )
        ],
    )
    assert len(ranking.rankings) == 1


def test_ranking_entry_accepts_new_projection_fields():
    """RankingEntry accepts predicted_return_pct and risk_estimate_pct (optional)."""
    entry = RankingEntry(
        symbol="NVDA",
        baseline_rank=1,
        contextual_rank=1,
        feature_contributions={"relative_volume": 0.8},
        evidence_ids=[],
        predicted_return_pct=1.85,
        risk_estimate_pct=0.72,
    )
    assert entry.predicted_return_pct == 1.85
    assert entry.risk_estimate_pct == 0.72


def test_ranking_entry_projection_fields_default_none():
    """RankingEntry projection fields are optional — existing code paths unchanged."""
    entry = RankingEntry(
        symbol="AAPL",
        baseline_rank=2,
        contextual_rank=2,
        feature_contributions={},
        evidence_ids=[],
    )
    assert entry.predicted_return_pct is None
    assert entry.risk_estimate_pct is None


def test_market_regime_assessment_accepts_tail_scenarios():
    """MarketRegimeAssessment accepts tail_scenarios list (optional)."""
    regime = MarketRegimeAssessment(
        direction=MarketDirection.BEARISH,
        structure=MarketStructure.RANGING,
        volatility=VolatilityLevel.HIGH,
        methodology_id="market-regime-v1",
        methodology_version="1.0.0",
        observation_window_days=10,
        quantitative_features={},
        evidence_ids=["ev-001"],
        tail_scenarios=[
            TailScenario(
                scenario="elevated_tail_risk",
                trigger="VIX=32.5 > 30",
                prob_estimate=0.08,
                description="Elevated VIX — ORB gaps more likely to reverse.",
            )
        ],
    )
    assert len(regime.tail_scenarios) == 1
    assert regime.tail_scenarios[0].scenario == "elevated_tail_risk"
    assert regime.orb_implications == ""  # empty string from deterministic tier


def test_market_regime_assessment_tail_scenarios_default_empty():
    """tail_scenarios defaults to empty list — backward compatible."""
    regime = MarketRegimeAssessment(
        direction=MarketDirection.BULLISH,
        structure=MarketStructure.TRENDING,
        volatility=VolatilityLevel.NORMAL,
        methodology_id="market-regime-v1",
        methodology_version="1.0.0",
        observation_window_days=10,
        quantitative_features={},
        evidence_ids=[],
    )
    assert regime.tail_scenarios == []
    assert regime.orb_implications == ""


def test_market_regime_assessment_orb_implications_agent_set():
    """orb_implications can be set by agent tier — non-empty string accepted."""
    regime = MarketRegimeAssessment(
        direction=MarketDirection.BULLISH,
        structure=MarketStructure.TRENDING,
        volatility=VolatilityLevel.NORMAL,
        methodology_id="market-regime-v1",
        methodology_version="1.0.0",
        observation_window_days=10,
        quantitative_features={},
        evidence_ids=[],
        orb_implications="Optimal ORB environment. Full position sizing recommended for approved candidates.",
    )
    assert "Optimal" in regime.orb_implications


def test_content_digest_deterministic():
    obj = {"a": 1, "b": "hello"}
    d1 = content_digest(obj)
    d2 = content_digest(obj)
    assert d1 == d2
    assert len(d1) == 64  # SHA-256 hex


def test_source_snapshot_available_before_observed_rejected():
    with pytest.raises(pydantic.ValidationError):
        SourceSnapshot(
            snapshot_id="snap-001",
            snapshot_type=SnapshotType.MARKET,
            context=CONTEXT,
            source_ref="test",
            content_digest="abc",
            observed_at=_future(1),
            available_at=_now(),  # before observed_at
            quality=DataQuality.COMPLETE,
            payload={},
        )
