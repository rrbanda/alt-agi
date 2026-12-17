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

from pydantic import BaseModel, ConfigDict, Field, model_validator


class AdvisoryKind(str, Enum):
    SESSION_DEBRIEF = "SESSION_DEBRIEF"
    REGIME_REVIEW = "REGIME_REVIEW"
    CATALYST_REVIEW = "CATALYST_REVIEW"
    PERFORMANCE_ANALYSIS = "PERFORMANCE_ANALYSIS"
    EXECUTION_ANALYSIS = "EXECUTION_ANALYSIS"
    PORTFOLIO_ANALYSIS = "PORTFOLIO_ANALYSIS"
    RESEARCH = "RESEARCH"
    STRATEGY_PROPOSAL = "STRATEGY_PROPOSAL"
    # Nightly audit of the day's deterministic records (skills/pipeline-audit).
    PIPELINE_AUDIT = "PIPELINE_AUDIT"


DefectSeverity = Literal["blocker", "high", "medium", "low"]
DEFECT_SEVERITIES: tuple[str, ...] = ("blocker", "high", "medium", "low")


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


class AuditCheck(BaseModel):
    """One check a PIPELINE_AUDIT performed on deterministic record(s).

    ``pass`` / ``defect`` checks must cite the evidence they were decided on (for agent
    writes: including this run's read of every listed record). ``not_checked`` records
    a check that could not be performed (data gap) and says why in ``note``.
    """
    model_config = ConfigDict(frozen=True, extra="forbid")

    check: str = Field(min_length=1, max_length=300, description="What was checked (e.g. opening-gap sign)")
    record_ids: list[str] = Field(min_length=1, max_length=20)
    outcome: Literal["pass", "defect", "not_checked"]
    grounded_in: list[str] = Field(default_factory=list, max_length=50)
    note: str = Field(default="", max_length=1000)


class Defect(BaseModel):
    """A concrete defect in a deterministic record found by a PIPELINE_AUDIT.

    ``expected`` vs ``observed`` carry the grounded numbers (agent writes: every number
    in ``statement`` / ``expected`` / ``observed`` must appear in the cited evidence).
    Extracted into agent_findings as kind ``defect`` with the severity and record ids.
    """
    model_config = ConfigDict(frozen=True, extra="forbid")

    statement: str = Field(min_length=1, max_length=2000)
    severity: DefectSeverity
    record_ids: list[str] = Field(min_length=1, max_length=20)
    check: str = Field(min_length=1, max_length=300)
    expected: str = Field(min_length=1, max_length=1000)
    observed: str = Field(min_length=1, max_length=1000)
    fix_area: str = Field(default="", max_length=300, description="Suggested code / data area to fix")
    grounded_in: list[str] = Field(default_factory=list, max_length=50)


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
    # PIPELINE_AUDIT only: the checks performed and the defects found.
    checks: list[AuditCheck] = Field(default_factory=list, max_length=60)
    defects: list[Defect] = Field(default_factory=list, max_length=30)

    @model_validator(mode="after")
    def _audit_shape(self):
        if self.analysis_kind != AdvisoryKind.PIPELINE_AUDIT:
            if self.checks or self.defects:
                raise ValueError("checks / defects are only allowed on a PIPELINE_AUDIT analysis")
            return self
        # An audit — even one with zero defects — must show that it actually checked something.
        if not any(c.outcome != "not_checked" for c in self.checks):
            raise ValueError("a PIPELINE_AUDIT must list at least one performed check (outcome pass|defect)")
        reviewed = set(self.reviewed_record_ids)
        missing = sorted({r for item in [*self.checks, *self.defects] for r in item.record_ids} - reviewed)
        if missing:
            raise ValueError(f"record_ids {missing} of checks/defects must be listed in reviewed_record_ids")
        if self.defects and not any(c.outcome == "defect" for c in self.checks):
            raise ValueError("defects need at least one check with outcome 'defect'")
        return self
