"""Strategy Lab records (spec 0017): ideas, research reports, the knowledge catalog, trials.

An idea moves along fixed edges only (``ALLOWED``)::

    DRAFT → RESEARCHING ⇄ FEEDBACK → SPEC_READY → APPROVED → BUILDING → TESTING → PASSED | FAILED

``FEEDBACK → RESEARCHING`` is the owner refining and asking again; ``SPEC_READY → FEEDBACK`` is a spec
declined in the thread. Nothing here places, sizes or changes an order: a passing strategy ends as an
open alt-backend PR a person merges.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class IdeaState(StrEnum):
    DRAFT = "DRAFT"
    RESEARCHING = "RESEARCHING"
    FEEDBACK = "FEEDBACK"
    SPEC_READY = "SPEC_READY"
    APPROVED = "APPROVED"
    BUILDING = "BUILDING"
    TESTING = "TESTING"
    PASSED = "PASSED"
    FAILED = "FAILED"


S = IdeaState
ALLOWED: dict[IdeaState, frozenset[IdeaState]] = {
    S.DRAFT: frozenset({S.RESEARCHING}),
    S.RESEARCHING: frozenset({S.FEEDBACK}),
    S.FEEDBACK: frozenset({S.RESEARCHING, S.SPEC_READY}),
    S.SPEC_READY: frozenset({S.APPROVED, S.FEEDBACK}),
    S.APPROVED: frozenset({S.BUILDING}),
    S.BUILDING: frozenset({S.TESTING, S.FAILED}),
    S.TESTING: frozenset({S.PASSED, S.FAILED}),
    S.PASSED: frozenset(),
    S.FAILED: frozenset(),
}
TERMINAL = frozenset({S.PASSED, S.FAILED})


def can_move(old: IdeaState, new: IdeaState) -> bool:
    return new in ALLOWED[old]


class _Strict(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


_Text = Annotated[str, Field(min_length=1, max_length=1000)]


class LabIdea(_Strict):
    """What ``strategy-intake`` makes precise from the thread (the owner's words, never invented)."""

    title: str = Field(min_length=3, max_length=200)
    owner_words: str = Field(min_length=3, max_length=4000, description="The owner's idea, quoted")
    universe: _Text
    cadence: _Text
    entries: _Text
    exits: _Text
    risk: _Text
    goal: _Text
    open_questions: list[_Text] = Field(default_factory=list, max_length=10)
    thread_ref: str | None = Field(default=None, max_length=200, description="Mattermost root post id")


Verdict = Literal["promising", "doubtful", "already_failed", "infeasible"]


class FindingMatch(_Strict):
    finding_id: str = Field(pattern=r"^F-\d{4}$")
    why: _Text
    do_not_retry: list[str] = Field(default_factory=list, max_length=10)


class CostCheck(_Strict):
    """Turnover x the published cost model (``cost_model.charged_by_trials``) against the gross edge."""

    knowledge_version: str = Field(min_length=1, max_length=64)
    turnover_per_year: float = Field(ge=0, le=500)
    cost_bps_per_side: float = Field(ge=0, le=1000)
    annual_cost_pct: float = Field(ge=0, le=1000)
    expected_gross_edge_pct: float | None = Field(default=None, ge=-100, le=1000)
    note: _Text


class EvidenceSource(_Strict):
    title: str = Field(min_length=1, max_length=300)
    url: str | None = Field(default=None, max_length=500)
    shows: _Text


class LabResearchReport(_Strict):
    """``strategy-research`` (@analyst, public principal): five findings and a verdict, each cited."""

    idea_id: str = Field(pattern=r"^idea_[0-9a-f]{8,32}$")
    knowledge_version: str = Field(min_length=1, max_length=64)
    record_matches: list[FindingMatch] = Field(default_factory=list, max_length=20)
    cost: CostCheck
    data: _Text
    published_evidence: list[EvidenceSource] = Field(default_factory=list, max_length=10)
    verdict: Verdict
    reasons: list[_Text] = Field(min_length=1, max_length=10)


class StrategyReport(_Strict):
    """``strategy-report`` (@quant): what the owner is told about one idea's progress or verdict."""

    idea_id: str = Field(pattern=r"^idea_[0-9a-f]{8,32}$")
    state: IdeaState
    summary: str = Field(min_length=1, max_length=3000)


TrialStep = Literal["development", "holdout"]


class TrialResultIn(_Strict):
    """What the alt-backend lab runner posts. alt-agi derives pass/fail from ``result.pass``; a refused
    or invalid run is a failure of the strategy, not of the runner."""

    lease_id: str = Field(min_length=1, max_length=100)
    result: dict[str, Any]


class BuildIn(_Strict):
    commit: str = Field(pattern=r"^[0-9a-f]{40}$")
    pr_url: str = Field(pattern=r"^https://github\.com/[^/]+/[^/]+/pull/\d+$")

    def repo(self) -> str:
        """owner/name of the PR's repository."""
        return "/".join(self.pr_url.split("/")[3:5])


class IssueIn(_Strict):
    issue_url: str = Field(pattern=r"^https://github\.com/[^/]+/[^/]+/issues/\d+$")


KNOWLEDGE_KEYS = ("version", "findings", "datasets", "cost_model", "trial_rules", "global_trials", "sdk")


class LabKnowledge(BaseModel):
    """The knowledge catalog (alt-backend ``backtest/strategy_sim/lab_knowledge.py``). Shape-checked on
    its top-level keys; the content is records, not prompts."""

    model_config = ConfigDict(frozen=True, extra="allow")

    version: str = Field(min_length=8, max_length=64, pattern=r"^[0-9a-f]+$")
    schema_: str = Field(alias="schema", pattern=r"^lab-knowledge/\d+$")
    findings: list[dict[str, Any]]
    datasets: list[dict[str, Any]]
    cost_model: dict[str, Any]
    trial_rules: dict[str, Any]
    global_trials: dict[str, Any]
    sdk: dict[str, Any]
