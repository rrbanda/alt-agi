"""Typed inputs / outputs and argument types of the alt-agi MCP tools.

The JSON schemas the MCP SDK (MCPServer) derives from these (names, docstrings, field constraints) are
the tool catalogue mirrored by the Hermes profile and the alt-backend configmap — they
are frozen by tests/golden (mcp_tools.json).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import BaseModel, Field

from alt_agi.contracts.advisory import CopilotNotPossible, CopilotProposal, SuccessMeasure
from alt_agi.contracts.core import SnapshotType

DATE = Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$", description="Session date YYYY-MM-DD (US/Eastern)")]
STRATEGY = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._:-]+$")]
Scope = Literal["paper", "live", "public"]
# The agent office's roles a briefing can be asked for (api.briefing.BriefingRole; sre = HolmesGPT).
OfficeRoleName = Literal["chief", "pm", "analyst", "coach", "product", "sre"]
# Derived from the contract enum so new snapshot types (e.g. UNIVERSE) are never missing.
if TYPE_CHECKING:  # a Literal built at runtime from the enum is opaque to mypy
    SnapshotTypeName = str
else:
    SnapshotTypeName = Literal[tuple(t.value for t in SnapshotType)]
_MAX_TEXT = 4000


REF_HELP = (
    '{"ref": "ev_...", "path": "payload.returns[-20:]"} resolved server-side from this run\'s '
    'evidence ledger; {"given": [...]} is accepted but recorded from=given and flagged as NOT derived'
)


class PublishResult(BaseModel):
    created: bool
    id: str
    producer_run_id: str
    typed_output_type: str | None = None
    # Stamped by alt-agi from the active run (never chosen by the agent).
    skill_name: str | None = None
    session_date: str | None = None
    strategy_id: str | None = None
    environment: str | None = None
    # SESSION_DEBRIEF with trade_explanations: server-computed coverage against the cited
    # TRADE_OUTCOME (complete | incomplete + missing_symbols | not_assessed).
    explanation_coverage: dict[str, Any] | None = None


EVIDENCE_IDS = Annotated[
    list[Annotated[str, Field(max_length=80)]],
    Field(max_length=50, description="Evidence ids (ev_...) returned by read tools in this run"),
]


ExperimentStatusName = Literal[
    "QUEUED",
    "NOT_RUNNABLE",
    "RUNNING",
    "EVALUATED",
    "PROMOTABLE",
    "NOT_REPLICATED",
    "FAILED",
    "PR_OPENED",
    "PROMOTED",
    "REJECTED",
    "MONITORING",
    "FORWARD_CONFIRMED",
    "REVERSAL_PROPOSED",
    "REVERSAL_PR_OPENED",
    "REVERTED",
]


AgentSkill = Literal[
    "session-debrief",
    "performance-evaluation",
    "execution-analysis",
    "portfolio-analysis",
    "quantitative-research",
    "strategy-optimization",
    "regime-review",
    "catalyst-review",
    "pipeline-audit",
    "strategy-copilot",
    "operator-copilot",
]


class ProfileAnswerInput(BaseModel):
    """PROFILE_ANSWER payload (skill profile-copilot). No experiment proposals."""

    model_config = {"extra": "forbid"}

    answer_text: str = Field(min_length=1, max_length=4000, description="Plain-English answer for this profile")
    grounded_in: EVIDENCE_IDS = Field(min_length=1, description="Evidence ids of this run's reads of this profile")


class ProductProposalInput(BaseModel):
    """PRODUCT_PROPOSAL payload (skill product-discovery). Its signal_record_ids and success measure come
    from a get_product_signals read of this run cited in grounded_in; at most 3 proposals per run."""

    model_config = {"extra": "forbid"}

    title: str = Field(min_length=1, max_length=200)
    problem: str = Field(min_length=1, max_length=2000, description="What the office could not do, per the evidence")
    proposed_change: str = Field(min_length=1, max_length=2000, description="The capability proposed (no code)")
    success_measure: SuccessMeasure = Field(
        description="One signal of the cited get_product_signals read and optionally one of its group keys"
    )
    signal_record_ids: list[Annotated[str, Field(max_length=200)]] = Field(
        min_length=1, max_length=50, description="Record ids copied from the cited get_product_signals read"
    )
    grounded_in: EVIDENCE_IDS = Field(
        min_length=1, description="Evidence ids of this run, incl. the get_product_signals read"
    )


class CopilotAnswerInput(BaseModel):
    """COPILOT_ANSWER payload (skill strategy-copilot). request_id is stamped from the run."""

    model_config = {"extra": "forbid"}

    answer_text: str = Field(min_length=1, max_length=4000, description="Plain-English answer for a non-quant reader")
    proposals: list[CopilotProposal] = Field(
        default_factory=list,
        max_length=3,
        description="Experiments THIS run created with create_experiment: experiment_id, parameters = "
        "exactly its variant overrides, rationale",
    )
    not_possible: list[CopilotNotPossible] = Field(
        default_factory=list,
        max_length=10,
        description="Parts of the request that did not become an experiment: request_fragment (verbatim "
        "quote of the request), reason_code (NOT_IN_CATALOG|OUT_OF_BOUNDS|NOT_BACKTESTABLE|"
        "FIDELITY_BLOCKED|DUPLICATE|AMBIGUOUS|NO_DATA|OTHER), reason",
    )
    grounded_in: EVIDENCE_IDS = Field(
        min_length=1,
        description="Evidence ids of this run: strategy-copilot must include the "
        "get_experiment_catalog read; operator-copilot cites the reads that answer",
    )
    request_id: str | None = Field(
        default=None, max_length=64, description="omit (stamped from the run) or the run's request_id"
    )


class NoOpRecorded(BaseModel):
    recorded: bool
    producer_run_id: str
    outcome: str = "no_op"


class RunBegun(BaseModel):
    run_id: str
    skill: str
    session_date: str
    strategy_id: str
    environment: str
    skill_sha256: str
    inputs: dict[str, Any] | None = None


class RunEnded(BaseModel):
    run_id: str
    verified: bool
    outcome: str | None = None
    problems: str | None = None


class ExperimentCreated(BaseModel):
    created: bool
    experiment_id: str
    producer_run_id: str
    status: str | None = None
    status_reasons: list[str] = Field(default_factory=list)
    duplicate: bool = False
    evidence_id: str | None = None
    detail: str | None = None


OverrideValue = bool | int | float | str | list[str] | None


class PlaybookInput(BaseModel):
    """A regime playbook: catalog ``playbook.params`` values used only on sessions where the
    catalog ``playbook.conditions`` entry ``when`` holds."""

    model_config = {"extra": "forbid"}

    when: str = Field(min_length=1, max_length=64, description="a catalog playbook condition name")
    set: dict[Annotated[str, Field(min_length=1, max_length=64)], OverrideValue] = Field(
        min_length=1, max_length=3, description="playbook parameter -> value on regime sessions"
    )


class VariantInput(BaseModel):
    """1–3 overrides of catalog parameters (get_experiment_catalog), OR a regime playbook
    (overrides empty)."""

    model_config = {"extra": "forbid"}

    overrides: dict[Annotated[str, Field(min_length=1, max_length=64)], OverrideValue] = Field(
        default_factory=dict,
        max_length=3,
        description="parameter name -> new value (float/int number, bool, enum choice, "
        '["HH:MM","HH:MM"] or null for time_range|null); empty for a playbook',
    )
    playbook: PlaybookInput | None = Field(
        default=None,
        description="regime playbook {when, set}: only when the catalog has a playbook block; "
        "overrides must then be empty",
    )
    base_preset: str = Field(default="production", min_length=1, max_length=64)
    catalog_version: str | None = Field(
        default=None, max_length=128, description="omit (stamped) or the current catalog_version"
    )


class ResultPublished(BaseModel):
    created: bool
    result_id: str
    producer_run_id: str
    comparison: dict[str, Any] = Field(default_factory=dict)
