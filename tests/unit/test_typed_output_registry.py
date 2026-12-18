"""The typed-output registry reproduces the four lists it replaced, exactly."""

from __future__ import annotations

from pydantic import BaseModel

from alt_agi.api import intelligence, provenance
from alt_agi.contracts import core
from alt_agi.contracts.advisory import AdvisoryAnalysis
from alt_agi.contracts.registry import (
    TYPED_OUTPUT_SPECS,
    TypedOutputCategory,
    TypedOutputWriters,
    typed_output_model,
)

# The literal sets as they stood before the registry (Phase 1 step 8).
OLD_VALID = {
    "MarketRegimeAssessment", "CatalystAssessment", "CandidateRanking", "PortfolioContext",
    "StrategyProfileRecommendation", "ExecutionProfileRecommendation", "ExperimentSpecification",
    "ExperimentResult", "PerformanceEvaluation", "PremktScanResult", "TradeSignal",
    "PositionSizeRecommendation", "ExecutionAnalysis", "EventCalendar", "EligibilityAssessment",
    "AdvisoryAnalysis", "",
}  # fmt: skip
OLD_ADVISORY = {
    "AdvisoryAnalysis", "ExecutionAnalysis", "PerformanceEvaluation", "ExperimentSpecification", "ExperimentResult",
}  # fmt: skip
OLD_OPERATIONAL = {
    "MarketRegimeAssessment", "CatalystAssessment", "CandidateRanking", "PremktScanResult", "EventCalendar",
    "EligibilityAssessment", "TradeSignal", "PositionSizeRecommendation",
}  # fmt: skip
OLD_MARKET_WIDE = {"MarketRegimeAssessment", "PremktScanResult", "EventCalendar", "EligibilityAssessment"}


def test_aliases_equal_the_old_literal_sets():
    assert intelligence._VALID_TYPED_OUTPUT_TYPES == OLD_VALID
    assert provenance.ADVISORY_TYPED_OUTPUTS == OLD_ADVISORY
    assert provenance.OPERATIONAL_TYPED_OUTPUTS == OLD_OPERATIONAL
    assert core.MARKET_WIDE_TYPED_OUTPUT_TYPES == OLD_MARKET_WIDE
    assert isinstance(provenance.ADVISORY_TYPED_OUTPUTS, frozenset)
    assert isinstance(core.MARKET_WIDE_TYPED_OUTPUT_TYPES, frozenset)


def test_every_type_resolves_to_the_same_model_as_before():
    for name, spec in TYPED_OUTPUT_SPECS.items():
        model = typed_output_model(name)
        assert model is spec.model
        assert issubclass(model, BaseModel)
        assert model.__name__ == name
        expected = AdvisoryAnalysis if name == "AdvisoryAnalysis" else getattr(core, name)
        assert model is expected
    assert typed_output_model("") is None
    assert typed_output_model("Nope") is None


def test_writers_follow_category():
    for spec in TYPED_OUTPUT_SPECS.values():
        assert spec.writers is {
            TypedOutputCategory.OPERATIONAL: TypedOutputWriters.DETERMINISTIC,
            TypedOutputCategory.ADVISORY: TypedOutputWriters.ANY,
            TypedOutputCategory.GENERAL: TypedOutputWriters.NON_AGENT,
        }[spec.category]
        # market-wide records are operational (deterministic pipeline only)
        if spec.market_wide:
            assert spec.category is TypedOutputCategory.OPERATIONAL
