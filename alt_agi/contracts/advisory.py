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


# TRADE_OUTCOME close_reason values (alt-backend orb_eod.classify_exit).
CloseReason = Literal["stopped", "eod", "emergency", "target_hit", "unknown"]
CLOSE_REASONS: tuple[str, ...] = ("stopped", "eod", "emergency", "target_hit", "unknown")
# Intelligence tiers the ORB worker applies to a candidate (opportunity-ranking / intel gate).
ExplanationTier = Literal["approved", "doubtful", "unranked"]


class TradeExplanation(BaseModel):
    """"Explain my day": one plain-English, evidence-grounded explanation of a trade the
    session took (``entered``) or a notable signal it did not take (``skipped``).

    SESSION_DEBRIEF only. Account data (paper/live) — never published as public data.
    Server-side (agent_tier/trade_explanations.py, agent writes): an entered trade must be
    in the session's TRADE_OUTCOME the item cites, ``exit_reason`` must equal its
    ``close_reason`` and ``pnl`` its ``gross_pnl`` (to the cent); the symbol, any ticker
    and every number in the text must appear in the cited evidence; a ``tier`` must be
    recorded for that symbol in the cited evidence. Unknown reasons are written as
    "reason not recorded", never guessed.
    """
    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str = Field(pattern=r"^[A-Z][A-Z0-9.]{0,9}$")
    action: Literal["entered", "skipped"]
    # entered: why the trade was entered (rule / signal), from the evidence.
    entry_reason: str = Field(default="", max_length=1000)
    # skipped: why the signal / candidate was not taken (recorded rejection reason).
    skip_reason: str = Field(default="", max_length=1000)
    # entered only: the TRADE_OUTCOME close_reason, verbatim.
    exit_reason: CloseReason | None = None
    # entered only: the TRADE_OUTCOME gross_pnl (USD).
    pnl: float | None = None
    tier: ExplanationTier | None = None   # None = not recorded
    # Plain-English account of the trade for a non-quant reader.
    explanation: str = Field(min_length=1, max_length=2000)
    grounded_in: list[str] = Field(default_factory=list, max_length=50)

    @model_validator(mode="after")
    def _action_shape(self):
        if self.action == "entered":
            if not self.entry_reason.strip():
                raise ValueError(f"{self.symbol}: an entered trade needs entry_reason "
                                 "(\"reason not recorded\" when the evidence has none)")
            if self.exit_reason is None or self.pnl is None:
                raise ValueError(f"{self.symbol}: an entered trade needs exit_reason and pnl "
                                 "(copied from TRADE_OUTCOME)")
            if self.skip_reason:
                raise ValueError(f"{self.symbol}: skip_reason is only for skipped signals")
        else:
            if not self.skip_reason.strip():
                raise ValueError(f"{self.symbol}: a skipped signal needs skip_reason "
                                 "(\"reason not recorded\" when the evidence has none)")
            if self.exit_reason is not None or self.pnl is not None:
                raise ValueError(f"{self.symbol}: a skipped signal has no exit_reason / pnl")
        return self


class ExplanationCoverage(BaseModel):
    """Server-computed (never agent-written) coverage of ``trade_explanations`` against the
    TRADE_OUTCOME the debrief cites: ``complete`` = every closed trade is explained,
    ``incomplete`` = some are not (``missing_symbols``), ``not_assessed`` = no
    TRADE_OUTCOME was cited (none published, or not read)."""
    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["complete", "incomplete", "not_assessed"]
    trade_outcome_snapshot_id: str | None = None
    trades: int = Field(default=0, ge=0)
    explained: int = Field(default=0, ge=0)
    missing_symbols: list[str] = Field(default_factory=list, max_length=200)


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
    # SESSION_DEBRIEF only: "explain my day" (per-trade explanations) and its
    # server-computed coverage against the cited TRADE_OUTCOME.
    trade_explanations: list[TradeExplanation] = Field(default_factory=list, max_length=60)
    explanation_coverage: ExplanationCoverage | None = None

    @model_validator(mode="after")
    def _explanations_shape(self):
        if self.analysis_kind != AdvisoryKind.SESSION_DEBRIEF and (
                self.trade_explanations or self.explanation_coverage is not None):
            raise ValueError("trade_explanations / explanation_coverage are only allowed on a "
                             "SESSION_DEBRIEF analysis")
        return self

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
