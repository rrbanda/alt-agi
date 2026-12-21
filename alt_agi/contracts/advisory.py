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
    # Strategy / Operator Copilot: the answer to one on-demand natural-language request
    # (skills/strategy-copilot, skills/operator-copilot; carries ``copilot_answer``).
    COPILOT_ANSWER = "COPILOT_ANSWER"
    # Event-triggered investigation of one ops alert (skills/alert-investigation).
    INCIDENT_NOTE = "INCIDENT_NOTE"
    # Same-day check of the premarket records before the open (skills/premarket-check).
    PREMARKET_CHECK = "PREMARKET_CHECK"
    # Friday review of the strategy's week (skills/weekly-review).
    WEEKLY_REVIEW = "WEEKLY_REVIEW"
    # One human-approved note asked for in chat (skills/chat-action, Hermes' Mattermost platform).
    CHAT_NOTE = "CHAT_NOTE"
    # An advisory profile's review of its day (skills/profile-review): the deterministic
    # ProfileCheck explained, never an order.
    PROFILE_REVIEW = "PROFILE_REVIEW"
    # Profile copilot (skills/profile-copilot). Not COPILOT_ANSWER and not an experiment.
    PROFILE_ANSWER = "PROFILE_ANSWER"
    # Monthly targeted feedback on one pot from its own records (skills/profile-feedback).
    PROFILE_FEEDBACK = "PROFILE_FEEDBACK"
    # A product proposal from evidence (GET /v1/product/signals): carries ``product_proposal``,
    # a success measure tied to one signal; the owner decides it (services/proposals.py).
    PRODUCT_PROPOSAL = "PRODUCT_PROPOSAL"
    # @chief's office brief / wrap of one session from the office briefing (skills/chief-brief).
    OFFICE_BRIEF = "OFFICE_BRIEF"
    # @chief's monthly review of the office's roles from their scorecards (skills/staff-review).
    STAFF_REVIEW = "STAFF_REVIEW"


# Kinds that carry ``checks`` / ``defects`` (audits of deterministic records).
AUDIT_KINDS = frozenset({AdvisoryKind.PIPELINE_AUDIT, AdvisoryKind.PREMARKET_CHECK})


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
    """ "Explain my day": one plain-English, evidence-grounded explanation of a trade the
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
    tier: ExplanationTier | None = None  # None = not recorded
    # Plain-English account of the trade for a non-quant reader.
    explanation: str = Field(min_length=1, max_length=2000)
    grounded_in: list[str] = Field(default_factory=list, max_length=50)

    @model_validator(mode="after")
    def _action_shape(self):
        if self.action == "entered":
            if not self.entry_reason.strip():
                raise ValueError(
                    f"{self.symbol}: an entered trade needs entry_reason "
                    '("reason not recorded" when the evidence has none)'
                )
            if self.exit_reason is None or self.pnl is None:
                raise ValueError(
                    f"{self.symbol}: an entered trade needs exit_reason and pnl (copied from TRADE_OUTCOME)"
                )
            if self.skip_reason:
                raise ValueError(f"{self.symbol}: skip_reason is only for skipped signals")
        else:
            if not self.skip_reason.strip():
                raise ValueError(
                    f"{self.symbol}: a skipped signal needs skip_reason "
                    '("reason not recorded" when the evidence has none)'
                )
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


# ── Strategy Copilot ─────────────────────────────────────────────────────────

# Why part of a copilot request could not become an experiment (fixed enum).
# NO_DATA (operator-copilot): the data that would answer this part is not recorded / readable.
CopilotReasonCode = Literal[
    "NOT_IN_CATALOG",
    "OUT_OF_BOUNDS",
    "NOT_BACKTESTABLE",
    "FIDELITY_BLOCKED",
    "DUPLICATE",
    "AMBIGUOUS",
    "NO_DATA",
    "OTHER",
]
COPILOT_REASON_CODES: tuple[str, ...] = (
    "NOT_IN_CATALOG",
    "OUT_OF_BOUNDS",
    "NOT_BACKTESTABLE",
    "FIDELITY_BLOCKED",
    "DUPLICATE",
    "AMBIGUOUS",
    "NO_DATA",
    "OTHER",
)
COPILOT_MAX_PROPOSALS = 3
COPILOT_REQUEST_ID_PATTERN = r"^cop_[0-9a-f]{32}$"
CopilotParamValue = bool | int | float | str | list[str] | None


class CopilotProposal(BaseModel):
    """One experiment the copilot run created for the request. Server-side (agent writes):
    the experiment must exist, have been created by THIS run (producer_run_id) through an
    agent principal, be runnable at creation (a validated catalog variant) and in the run's
    strategy; ``parameters`` must equal the experiment's stored variant overrides."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    experiment_id: str = Field(min_length=1, max_length=200)
    parameters: dict[str, CopilotParamValue] = Field(min_length=1, max_length=3)
    rationale: str = Field(min_length=1, max_length=2000)


class CopilotNotPossible(BaseModel):
    """A part of the request that did not become an experiment, and why.
    ``request_fragment`` quotes the user's request (server-checked: a verbatim substring,
    case and whitespace aside)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    request_fragment: str = Field(min_length=1, max_length=500)
    reason_code: CopilotReasonCode
    reason: str = Field(min_length=1, max_length=1000)


class CopilotAnswer(BaseModel):
    """The Strategy Copilot's plain-language answer to one request (``POST /v1/copilot/requests``).

    Published as AdvisoryAnalysis ``analysis_kind=COPILOT_ANSWER`` (``copilot_answer``) by the
    ``strategy-copilot`` skill. Checked server-side on write and again at run verification
    (agent_tier/copilot.py): ``request_id`` is the run's; every proposal is an experiment this
    run created, runnable and in scope, with matching parameters, and every runnable
    experiment the run created is listed; at most one answer per run; ``grounded_in`` cites
    this run's ledger including a ``get_experiment_catalog`` read; numbers in ``answer_text``,
    ``rationale`` and ``reason`` are grounded (cited evidence, proposal parameters, or numbers
    quoted in a ``request_fragment``). Verdicts are never the copilot's: they come from the
    deterministic experiment loop (proof card)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    request_id: str = Field(pattern=COPILOT_REQUEST_ID_PATTERN)
    answer_text: str = Field(min_length=1, max_length=4000)
    proposals: list[CopilotProposal] = Field(default_factory=list, max_length=COPILOT_MAX_PROPOSALS)
    not_possible: list[CopilotNotPossible] = Field(default_factory=list, max_length=10)
    grounded_in: list[str] = Field(min_length=1, max_length=50)

    @model_validator(mode="after")
    def _unique_experiments(self):
        ids = [p.experiment_id for p in self.proposals]
        if len(ids) != len(set(ids)):
            raise ValueError("proposals list an experiment_id more than once")
        return self


class ProfileAnswer(BaseModel):
    """The profile copilot's answer. It carries no experiment proposals."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    answer_text: str = Field(min_length=1, max_length=4000)
    grounded_in: list[str] = Field(min_length=1, max_length=50)


# ── Product proposals (discovery signals) ────────────────────────────────────

# The signal groups of GET /v1/product/signals a success measure can count (``not_measured`` is a
# static list with no occurrences, so it cannot be a measure).
ProductSignal = Literal[
    "capability_gaps",
    "tool_failures",
    "refusals",
    "unverified_runs",
    "approval_health",
    "data_gaps",
    "findings",
]
PRODUCT_SIGNALS: tuple[str, ...] = (
    "capability_gaps",
    "tool_failures",
    "refusals",
    "unverified_runs",
    "approval_health",
    "data_gaps",
    "findings",
)


# A released proposal's outcome: PENDING until the window after the release closes; then IMPROVED
# (the measure's count fell) or NO_EFFECT; INCONCLUSIVE when the after-window was read so late that
# retention may already have purged some of its rows (never a silent undercount). The outcome is
# server-computed ledger state (GET /v1/product/proposals), never client input.
PROPOSAL_VERDICTS: tuple[str, ...] = ("PENDING", "IMPROVED", "NO_EFFECT", "INCONCLUSIVE")
# Longest measure window: before + after must stay well inside the ~90-day retention of the purged
# signal sources (tool failures, finished runs, non-actual intelligence).
MAX_MEASURE_WINDOW_DAYS = 45


class SuccessMeasure(BaseModel):
    """What a shipped proposal must move: the count of one signal (optionally one group ``key`` of
    it, as listed by GET /v1/product/signals), in the proposal's environment, lower is better. The
    count of the ``window_days`` before the release is frozen at release (PENDING); once the same
    span after it has closed the server counts it: IMPROVED when the count fell, else NO_EFFECT;
    INCONCLUSIVE when read later than the signal's purge retention after the release (rows of the
    after window may be gone)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    signal: ProductSignal
    key: str | None = Field(default=None, min_length=1, max_length=300)
    window_days: int = Field(default=14, ge=7, le=MAX_MEASURE_WINDOW_DAYS)


class ProductProposal(BaseModel):
    """One product proposal (AdvisoryAnalysis ``analysis_kind=PRODUCT_PROPOSAL``). A record and a
    card, never a change: it cites the signal records it comes from (``signal_record_ids``: gap,
    tool-failure, run, finding or intelligence ids the server resolves) and names its success
    measure. Agent writes cite their own run's evidence in ``grounded_in`` like every claim."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    title: str = Field(min_length=1, max_length=200)
    problem: str = Field(min_length=1, max_length=2000)
    proposed_change: str = Field(min_length=1, max_length=2000)
    success_measure: SuccessMeasure
    signal_record_ids: list[str] = Field(min_length=1, max_length=50)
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
    # SESSION_DEBRIEF only: "explain my day" (per-trade explanations) and its
    # server-computed coverage against the cited TRADE_OUTCOME.
    trade_explanations: list[TradeExplanation] = Field(default_factory=list, max_length=60)
    explanation_coverage: ExplanationCoverage | None = None
    # COPILOT_ANSWER only (required there): the Strategy Copilot's answer.
    copilot_answer: CopilotAnswer | None = None
    # PROFILE_ANSWER only (required there): the profile copilot's answer.
    profile_answer: ProfileAnswer | None = None
    # PRODUCT_PROPOSAL only (required there): the proposal and its success measure.
    product_proposal: ProductProposal | None = None

    @model_validator(mode="after")
    def _proposal_shape(self):
        is_proposal = self.analysis_kind == AdvisoryKind.PRODUCT_PROPOSAL
        if is_proposal and self.product_proposal is None:
            msg = "a PRODUCT_PROPOSAL analysis needs product_proposal"
            raise ValueError(msg)
        if not is_proposal and self.product_proposal is not None:
            msg = "product_proposal is only allowed on a PRODUCT_PROPOSAL analysis"
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _copilot_shape(self):
        if self.analysis_kind == AdvisoryKind.COPILOT_ANSWER:
            if self.copilot_answer is None:
                raise ValueError("a COPILOT_ANSWER analysis needs copilot_answer")
            if self.observations or self.hypotheses or self.disagreements or self.open_questions:
                # nothing a copilot answer says becomes an agent finding / escalated issue
                raise ValueError(
                    "a COPILOT_ANSWER carries only copilot_answer (no observations, "
                    "hypotheses, disagreements or open_questions)"
                )
        elif self.copilot_answer is not None:
            raise ValueError("copilot_answer is only allowed on a COPILOT_ANSWER analysis")
        self._profile_answer_shape()
        return self

    def _profile_answer_shape(self) -> None:
        if self.analysis_kind == AdvisoryKind.PROFILE_ANSWER:
            if self.profile_answer is None:
                msg = "a PROFILE_ANSWER analysis needs profile_answer"
                raise ValueError(msg)
            if self.observations or self.hypotheses or self.disagreements or self.open_questions:
                msg = "a PROFILE_ANSWER carries only profile_answer"
                raise ValueError(msg)
            if self.copilot_answer is not None:
                msg = "a PROFILE_ANSWER does not carry copilot_answer"
                raise ValueError(msg)
        elif self.profile_answer is not None:
            msg = "profile_answer is only allowed on a PROFILE_ANSWER analysis"
            raise ValueError(msg)

    @model_validator(mode="after")
    def _explanations_shape(self):
        if self.analysis_kind != AdvisoryKind.SESSION_DEBRIEF and (
            self.trade_explanations or self.explanation_coverage is not None
        ):
            raise ValueError("trade_explanations / explanation_coverage are only allowed on a SESSION_DEBRIEF analysis")
        return self

    @model_validator(mode="after")
    def _audit_shape(self):
        if self.analysis_kind not in AUDIT_KINDS:
            if self.checks or self.defects:
                raise ValueError(
                    "checks / defects are only allowed on an audit analysis (PIPELINE_AUDIT, PREMARKET_CHECK)"
                )
            return self
        # An audit — even one with zero defects — must show that it actually checked something.
        if not any(c.outcome != "not_checked" for c in self.checks):
            raise ValueError("an audit must list at least one performed check (outcome pass|defect)")
        reviewed = set(self.reviewed_record_ids)
        missing = sorted({r for item in [*self.checks, *self.defects] for r in item.record_ids} - reviewed)
        if missing:
            raise ValueError(f"record_ids {missing} of checks/defects must be listed in reviewed_record_ids")
        if self.defects and not any(c.outcome == "defect" for c in self.checks):
            raise ValueError("defects need at least one check with outcome 'defect'")
        return self
