"""Generate and export JSON Schemas from Pydantic v2 models to contracts/v1/.

Run: python -m alt_agi.contracts.export_schemas
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from pydantic import BaseModel

from alt_agi.contracts.core import (
    SourceSnapshot,
    IntelligenceRecord,
    MarketRegimeAssessment,
    CatalystAssessment,
    CandidateRanking,
    PortfolioContext,
    StrategyProfileRecommendation,
    ExecutionProfileRecommendation,
    ExperimentSpecification,
    ExperimentResult,
    IntelligenceConsumptionEvent,
    TradeOutcomeFeedback,
    PremktScanResult,
    PerformanceEvaluation,
    TradeSignal,
    PositionSizeRecommendation,
    ExecutionAnalysis,
    EventCalendar,
    EligibilityAssessment,
)
from alt_agi.contracts.advisory import AdvisoryAnalysis, CopilotAnswer
from alt_agi.contracts.experiments import ExperimentCatalog, RunnerResult
from alt_agi.contracts.proof_card import ExperimentProofCard
from alt_agi.contracts.intel_gate import IntelligenceGateValue

CONTRACTS_DIR = Path(__file__).parent.parent.parent / "contracts" / "v1"

_MODELS: dict[str, type[BaseModel]] = {
    "source_snapshot": SourceSnapshot,
    "intelligence_record": IntelligenceRecord,
    "market_regime_assessment": MarketRegimeAssessment,
    "catalyst_assessment": CatalystAssessment,
    "candidate_ranking": CandidateRanking,
    "portfolio_context": PortfolioContext,
    "strategy_profile_recommendation": StrategyProfileRecommendation,
    "execution_profile_recommendation": ExecutionProfileRecommendation,
    "experiment_specification": ExperimentSpecification,
    "experiment_result": ExperimentResult,
    "intelligence_consumption_event": IntelligenceConsumptionEvent,
    "trade_outcome_feedback": TradeOutcomeFeedback,
    "premkt_scan_result": PremktScanResult,
    "performance_evaluation": PerformanceEvaluation,
    "trade_signal": TradeSignal,
    "position_size_recommendation": PositionSizeRecommendation,
    "execution_analysis": ExecutionAnalysis,
    "event_calendar": EventCalendar,
    "eligibility_assessment": EligibilityAssessment,
    "advisory_analysis": AdvisoryAnalysis,
    "copilot_answer": CopilotAnswer,
    "experiment_catalog": ExperimentCatalog,
    "experiment_runner_result": RunnerResult,
    "experiment_proof_card": ExperimentProofCard,
    "intelligence_gate_value": IntelligenceGateValue,
}


def export_schemas() -> dict[str, str]:
    """Export all schemas and return name → content_hash mapping."""
    CONTRACTS_DIR.mkdir(parents=True, exist_ok=True)
    hashes: dict[str, str] = {}
    for name, model in _MODELS.items():
        schema = model.model_json_schema()
        schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
        schema["title"] = model.__name__
        schema["x_schema_version"] = "v1"
        content = json.dumps(schema, indent=2, sort_keys=True)
        path = CONTRACTS_DIR / f"{name}.json"
        path.write_text(content)
        hashes[name] = hashlib.sha256(content.encode()).hexdigest()[:16]
        print(f"  Exported {name}.json  hash={hashes[name]}")
    index = {"schema_version": "v1", "schemas": hashes}
    (CONTRACTS_DIR / "index.json").write_text(json.dumps(index, indent=2, sort_keys=True))
    print("  Exported index.json")
    return hashes


def verify_drift() -> bool:
    """Return True if exported schemas match current models (no drift)."""
    index_path = CONTRACTS_DIR / "index.json"
    if not index_path.exists():
        return False
    stored = json.loads(index_path.read_text())["schemas"]
    for name, model in _MODELS.items():
        schema = model.model_json_schema()
        schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
        schema["title"] = model.__name__
        schema["x_schema_version"] = "v1"
        content = json.dumps(schema, indent=2, sort_keys=True)
        current_hash = hashlib.sha256(content.encode()).hexdigest()[:16]
        if stored.get(name) != current_hash:
            print(f"DRIFT DETECTED: {name} stored={stored.get(name)} current={current_hash}")
            return False
    return True


if __name__ == "__main__":
    print("Exporting JSON Schemas to contracts/v1/...")
    export_schemas()
    print("Done.")
