"""AdvisoryAnalysis — the typed output of agent-tier skills.

Agent output is advisory: a session debrief, a review of a deterministic record, or a
performance / execution / portfolio / research analysis. It is never consumed on the
order path and never supersedes a deterministic operational record; consumers that
want to act on it do so through an experiment (ExperimentSpecification →
ExperimentResult) that a human promotes.

Kept in its own module (not contracts/core.py) so the agent tier can evolve without
touching the operational contract models.
"""
from __future__ import annotations

from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class AdvisoryKind(str, Enum):
    SESSION_DEBRIEF = "SESSION_DEBRIEF"
    REGIME_REVIEW = "REGIME_REVIEW"
    CATALYST_REVIEW = "CATALYST_REVIEW"
    PERFORMANCE_ANALYSIS = "PERFORMANCE_ANALYSIS"
    EXECUTION_ANALYSIS = "EXECUTION_ANALYSIS"
    PORTFOLIO_ANALYSIS = "PORTFOLIO_ANALYSIS"
    RESEARCH = "RESEARCH"
    STRATEGY_PROPOSAL = "STRATEGY_PROPOSAL"


class Observation(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    statement: str = Field(min_length=1, max_length=2000)
    # Server-minted evidence ids (``ev_…``) from the producing run's evidence ledger.
    # Agent-principal writes with an empty list, or ids the ledger does not hold for
    # the run, are rejected (api/provenance.py rule 7).
    grounded_in: list[str] = Field(default_factory=list, max_length=50)
    # "observation" = directly visible in the data; "inference" = interpretation.
    kind: Literal["observation", "inference"] = "observation"


class Hypothesis(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    statement: str = Field(min_length=1, max_length=2000)
    # Evidence ids (``ev_…``) that motivated the hypothesis; required for agent writes.
    grounded_in: list[str] = Field(default_factory=list, max_length=50)
    # How the hypothesis would be tested (experiment design sketch).
    test_plan: str = Field(default="", max_length=2000)
    experiment_id: str | None = None  # set when an experiment was created for it


class AdvisoryAnalysis(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    advisory_only: Literal[True] = True
    analysis_kind: AdvisoryKind
    session_date: str | None = None
    # Deterministic records (intelligence_ids) this analysis reviews. Referencing a
    # record does not supersede it.
    reviewed_record_ids: list[str] = Field(default_factory=list, max_length=100)
    observations: list[Observation] = Field(default_factory=list, max_length=50)
    hypotheses: list[Hypothesis] = Field(default_factory=list, max_length=20)
    # Points where the agent disagrees with a deterministic output (for human review).
    disagreements: list[Observation] = Field(default_factory=list, max_length=20)
    open_questions: list[str] = Field(default_factory=list, max_length=20)
