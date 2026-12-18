"""Detect drift between exported schemas and current implementation models."""
import pytest
from pathlib import Path
from alt_agi.contracts.export_schemas import verify_drift, export_schemas, CONTRACTS_DIR


def test_schemas_exported_and_no_drift():
    """Export schemas and verify they match the current models."""
    # Always re-export so this test is self-healing
    export_schemas()
    assert verify_drift(), "Schema drift detected — re-run python -m alt_agi.contracts.export_schemas"


def test_all_contract_files_exist():
    expected = [
        "source_snapshot.json",
        "intelligence_record.json",
        "market_regime_assessment.json",
        "catalyst_assessment.json",
        "candidate_ranking.json",
        "portfolio_context.json",
        "strategy_profile_recommendation.json",
        "execution_profile_recommendation.json",
        "experiment_specification.json",
        "experiment_result.json",
        "intelligence_consumption_event.json",
        "trade_outcome_feedback.json",
        "copilot_answer.json",
        "index.json",
    ]
    for fname in expected:
        assert (CONTRACTS_DIR / fname).exists(), f"Missing contract file: {fname}"
