"""Experiment proof card — schema v1 (``GET /v1/experiments/{id}/proof``).

A read-only, deterministic evidence card for one experiment, assembled only from stored
server-side fields (lifecycle row, evaluation plan, runner results, catalog by version,
agent run row). No LLM is involved. Every section is honest about what it does NOT
prove: provisional reasons, fidelity gaps, disagreeing corners and missing phases are
shown, and ``readiness`` lists every blocker (``alt_agi.analytics.proof_card``).

``provenance.content_digest`` = sha256 of the canonical JSON of the card (sorted keys,
compact separators, UTF-8) with ``provenance.generated_at`` and
``provenance.content_digest`` removed — the same stored data always gives the same digest,
so a card can be pinned (e.g. in a PR body) and re-verified later.
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from alt_agi.contracts.experiments import EvaluationThresholds, EvaluationWindow, ExperimentStatus

PROOF_CARD_VERSION = 1
HYPOTHESIS_NOTE = ("free text written by the proposer; the server did not verify it — only the "
                   "verdicts, metrics and pins below are server-computed")


class _Strict(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ProofProposer(_Strict):
    created_by: str | None = None                # authenticated principal that created the experiment
    producer_run_id: str | None = None
    agent_produced: bool                         # producer_run_id is an alt-agi agent run (agr_…)
    skill: str | None = None                     # the agent run's skill (from the run ledger)
    run_found: bool                              # the run id exists in the agent run ledger


class ProofIdentity(_Strict):
    experiment_id: str
    status: ExperimentStatus
    phase: str | None = None
    status_reasons: list[str] = Field(default_factory=list)
    attempts: int = 0
    proposer: ProofProposer
    created_at: str | None = None
    recorded_at: str | None = None
    decided_at: str | None = None
    promoted_at: str | None = None
    forward_confirmed_at: str | None = None
    reverted_at: str | None = None


class ProofHypothesis(_Strict):
    text: str
    label: Literal["UNVERIFIED_AGENT_TEXT", "UNVERIFIED_PROPOSER_TEXT"]
    verified: Literal[False] = False
    note: str = HYPOTHESIS_NOTE


class ProofGap(_Strict):
    id: str
    description: str
    affects: list[str] | Literal["all"]


class ProofParameterChange(_Strict):
    name: str
    old_value: Any = None                        # the catalog ``current`` at catalog_version
    proposed_value: Any = None
    old_value_known: bool                        # the parameter is in that catalog version
    description: str | None = None
    fidelity_ok: bool | None = None              # None: unknown (no catalog / not stamped)
    blocking_gaps: list[ProofGap] = Field(default_factory=list)


class ProofChange(_Strict):
    runnable: bool                               # a catalog-validated variant (variant_digest set)
    base_preset: str | None = None
    catalog_version: str | None = None
    catalog_found: bool
    variant_digest: str | None = None
    parameters: list[ProofParameterChange] = Field(default_factory=list)
    # regime playbook: the parameters change only on sessions where this condition holds
    # (and the evidence covers those sessions only); None for a plain variant
    regime_condition: str | None = None


class ProofFidelity(_Strict):
    status: Literal["matched", "partial"]
    gaps: list[ProofGap] = Field(default_factory=list)


class ProofEvidenceQuality(_Strict):
    provisional: bool | None = None              # lifecycle flag (None: no verdict yet)
    provisional_reasons: list[str] = Field(default_factory=list)
    # "plan": stamped into the plan at the latest claim (authoritative); "catalog": derived
    # from the experiment's catalog version (not claimed yet); "none": unknown.
    fidelity_source: Literal["plan", "catalog", "none"]
    fidelity: ProofFidelity | None = None
    param_fidelity: dict[str, bool] = Field(default_factory=dict)
    fidelity_blocking: list[str] = Field(default_factory=list)   # v1.6 rule applied to the overrides
    primary_engine_ref: str | None = None
    primary_engine_ref_clean: bool | None = None
    primary_engine_digest: str | None = None
    baseline_digest: str | None = None
    required_corners: list[str] | None = None


class ProofPlan(_Strict):
    plan_version: int | None = None
    primary_metric: str | None = None
    test: str | None = None
    calendar: str | None = None
    thresholds: EvaluationThresholds | None = None
    primary_window: EvaluationWindow | None = None
    replication_window: EvaluationWindow | None = None
    replication_note: str | None = None


class ProofCornerMetrics(_Strict):
    delta_expectancy_r_full: float | None = None
    delta_expectancy_r_in_sample: float | None = None
    delta_expectancy_r_out_of_sample: float | None = None
    mean_daily_diff_full: float | None = None
    paired_t: float | None = None
    paired_p_value: float | None = None
    paired_days: int | None = None
    baseline_trades: int | None = None
    variant_trades: int | None = None
    baseline_oos_trades: int | None = None
    variant_oos_trades: int | None = None
    baseline_expectancy_r: float | None = None
    variant_expectancy_r: float | None = None
    baseline_max_drawdown: float | None = None
    variant_max_drawdown: float | None = None
    drawdown_worsening: float | None = None
    baseline_sharpe: float | None = None
    variant_sharpe: float | None = None
    sharpe_delta: float | None = None


class ProofCorner(_Strict):
    name: str                                    # "single" when the runner posted no corners
    verdict: str | None = None
    metrics: ProofCornerMetrics
    checks: dict[str, bool] = Field(default_factory=dict)
    reasons: list[str] = Field(default_factory=list)


class ProofPhaseResult(_Strict):
    phase: str
    result_id: str
    recorded_at: str | None = None
    window: dict[str, Any] | None = None
    catalog_version: str | None = None
    verdict: str | None = None                   # combined verdict (all corners must agree)
    corners_agree: bool | None = None            # None: no corners posted
    corner_sensitivity: str | None = None
    provisional: bool | None = None
    provisional_reasons: list[str] = Field(default_factory=list)
    acceptance_met: bool | None = None
    label: str | None = None
    engine_ref: str | None = None
    engine_ref_clean: bool | None = None
    engine_digest: str | None = None
    baseline_digest: str | None = None
    thresholds: dict[str, Any] | None = None
    corners: list[ProofCorner] = Field(default_factory=list)
    forward: dict[str, Any] | None = None        # v1.7: days, min_days, actionable, transition, reason
    live_trades: dict[str, Any] | None = None


class ProofForward(_Strict):
    old_values: dict[str, Any] | None = None
    new_values: dict[str, Any] | None = None
    verdict: str | None = None
    mode_verdicts: dict[str, str] | None = None
    days: int | None = None
    checked_through: str | None = None
    baseline_unknown: str | None = None
    history: list[dict[str, Any]] = Field(default_factory=list)
    results_total: int = 0
    results_shown: int = 0


class ProofReversalPR(_Strict):
    pr_url: str
    state: str | None = None
    synced_at: str | None = None


class ProofPromotion(_Strict):
    pr_url: str | None = None
    pr_state: Literal["none", "open", "merged", "closed", "unknown"]
    reversal_proposed: bool
    reversal_pr_url: str | None = None
    reversal_pr_state: Literal["none", "open", "merged"]
    reversal_prs: list[ProofReversalPR] = Field(default_factory=list)
    revert_marker: str


class ProofBlocker(_Strict):
    code: str
    detail: str
    phase: str | None = None


class ProofReadiness(_Strict):
    promotable: bool
    state: str
    blockers: list[ProofBlocker] = Field(default_factory=list)
    warnings: list[ProofBlocker] = Field(default_factory=list)


class ProofProvenance(_Strict):
    generated_at: str
    content_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    digest_algorithm: str
    sources: list[str]
    llm_involved: Literal[False] = False


class ExperimentProofCard(_Strict):
    """GET /v1/experiments/{id}/proof — see module docstring."""
    schema_version: Literal["v1"] = "v1"
    card_version: Literal[1] = PROOF_CARD_VERSION
    kind: Literal["ExperimentProofCard"] = "ExperimentProofCard"
    identity: ProofIdentity
    hypothesis: ProofHypothesis
    change: ProofChange
    evidence_quality: ProofEvidenceQuality
    plan: ProofPlan
    phases: list[ProofPhaseResult] = Field(default_factory=list)
    forward: ProofForward | None = None
    promotion: ProofPromotion
    readiness: ProofReadiness
    caveats: list[str] = Field(default_factory=list)
    provenance: ProofProvenance
