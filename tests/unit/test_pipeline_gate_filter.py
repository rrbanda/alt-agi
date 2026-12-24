"""Issue #167: the ranking chain ranks only the gate profile's (ALT-ORB-01) candidate snapshots."""

from __future__ import annotations

from alt_agi.contracts.profile import ORB_STRATEGY_ID
from alt_agi.pipeline import gate_filter, runner
from alt_agi.pipeline.gate_filter import gate_profile_candidates


def test_only_the_gate_profiles_candidates_are_ranked():
    snaps = [
        {"snapshot_id": "a", "context": {"strategy_id": ORB_STRATEGY_ID}},
        {"snapshot_id": "b", "context": {"strategy_id": "SOME-OTHER-STRATEGY"}},
        {"snapshot_id": "c", "strategy_id": ORB_STRATEGY_ID},
        {"snapshot_id": "d"},
    ]
    assert [s["snapshot_id"] for s in gate_profile_candidates(snaps)] == ["a", "c"]
    assert runner.gate_profile_candidates is gate_profile_candidates   # the chain uses it


def test_the_pipeline_constant_is_the_gate_profile():
    assert gate_filter.ORB_STRATEGY_ID == ORB_STRATEGY_ID
