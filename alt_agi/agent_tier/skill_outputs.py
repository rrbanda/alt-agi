"""What each agent skill is expected to produce, and the scope it runs in.

Used by the MCP publish tools (server-side stamping), the REST grounding check
(api/provenance.py rule 7 → agent_tier/evidence/) and run verification
(agent_tier/service.py):

* ``kinds`` — the AdvisoryAnalysis ``analysis_kind`` values the skill may publish;
  a run that publishes none of its expected outputs is not verified.
* ``typed`` — other typed outputs that count as the skill's expected output
  (execution-analysis → ExecutionAnalysis).
* ``scope`` — ``account``: the record is about the run's account environment
  (``paper``/``live`` from the run args); ``public``: a review of public data, labelled
  ``public`` (PUBLIC_OBSERVATION) only when every cited evidence entry is public —
  otherwise it falls back to the run's account environment. The agent never chooses.
* ``experiments`` — a runnable experiment created by the run (QUEUED variant; not a
  duplicate, not NOT_RUNNABLE) counts as the skill's expected output.
* ``no_op_rule`` — a named alternative no-op justification instead of ``no_op_reads``:
  ``experiment_queue`` (agent_tier/experiment_no_op.py) — the run's ledger shows the
  experiment queue full, no catalog published, or a deduplicated (identical) proposal.
* ``no_op_reads`` — the zero-row reads that justify a legitimate "nothing to review"
  outcome (``report_no_op``): each is (tool, required args). All must be present in the
  run's ledger with zero items for the run's session date. Empty → no-op not allowed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class SkillSpec:
    kinds: tuple[str, ...]
    scope: str = "account"  # account | public
    typed: tuple[str, ...] = ()
    no_op_reads: tuple[tuple[str, dict[str, Any]], ...] = field(default_factory=tuple)
    experiments: bool = False
    no_op_rule: str | None = None

    @property
    def default_kind(self) -> str:
        return self.kinds[0]

    def describe_no_op(self) -> str:
        if self.no_op_rule == "clean_record":
            return "cite a get_snapshot or get_intelligence read whose payload is clean for this profile"
        if self.no_op_rule == "experiment_queue":
            return (
                "cite the evidence_id of a create_experiment refusal (queue full / duplicate variant) "
                "or of a get_experiment_catalog / list_experiments read showing queue.full=true or "
                "catalog=null"
            )
        if not self.no_op_reads:
            return "this skill has no no-op outcome — publish its analysis"
        parts = []
        for tool, args in self.no_op_reads:
            arg_text = ", ".join(f"{k}={v!r}" for k, v in args.items())
            parts.append(f"{tool}(session_date=<run date>{', ' + arg_text if arg_text else ''}) returning 0 items")
        return "; ".join(parts)


SKILL_SPECS: dict[str, SkillSpec] = {
    "session-debrief": SkillSpec(
        kinds=("SESSION_DEBRIEF",),
        # Nothing happened at all: no records and no executions for the date. "No
        # trades" with records present is a debrief observation, not a no-op.
        no_op_reads=(("list_intelligence", {}), ("list_snapshots", {"snapshot_type": "EXECUTIONS"})),
    ),
    # Same-day premarket check (Hermes cron ~08:50 ET): always publishes (missing records
    # are not_checked with their freshness status), never a no-op.
    "premarket-check": SkillSpec(kinds=("PREMARKET_CHECK",), scope="public"),
    # Friday review of the week (Hermes cron): always publishes, never a no-op.
    "weekly-review": SkillSpec(kinds=("WEEKLY_REVIEW",)),
    # Event-triggered (Hermes webhook → cron job): one note per alert, never a no-op.
    "alert-investigation": SkillSpec(kinds=("INCIDENT_NOTE",)),
    "regime-review": SkillSpec(
        kinds=("REGIME_REVIEW",), scope="public", no_op_reads=(("list_intelligence", {"skill_name": "market-regime"}),)
    ),
    "catalyst-review": SkillSpec(
        kinds=("CATALYST_REVIEW",),
        scope="public",
        no_op_reads=(("list_intelligence", {"skill_name": "catalyst-research"}),),
    ),
    "performance-evaluation": SkillSpec(
        kinds=("PERFORMANCE_ANALYSIS",), no_op_reads=(("list_snapshots", {"snapshot_type": "PERFORMANCE"}),)
    ),
    "execution-analysis": SkillSpec(
        kinds=("EXECUTION_ANALYSIS",),
        typed=("ExecutionAnalysis",),
        no_op_reads=(("list_snapshots", {"snapshot_type": "EXECUTIONS"}),),
    ),
    "portfolio-analysis": SkillSpec(
        kinds=("PORTFOLIO_ANALYSIS",), no_op_reads=(("list_snapshots", {"snapshot_type": "PORTFOLIO"}),)
    ),
    # Nightly audit of the day's deterministic records. No-op only when NONE of the
    # deterministic skills produced a record for the date (each list read returned 0).
    "pipeline-audit": SkillSpec(
        kinds=("PIPELINE_AUDIT",),
        scope="public",
        no_op_reads=tuple(
            ("list_intelligence", {"skill_name": s})
            for s in (
                "market-regime",
                "premarket-scan",
                "catalyst-research",
                "opportunity-ranking",
                "event-calendar",
                "eligibility",
            )
        ),
    ),
    "quantitative-research": SkillSpec(kinds=("RESEARCH",)),
    # Scheduled research slot: one runnable experiment variant, or a justified no-op.
    "strategy-optimization": SkillSpec(kinds=("STRATEGY_PROPOSAL",), experiments=True, no_op_rule="experiment_queue"),
    # On-demand Strategy Copilot (POST /v1/copilot/requests only): 0–3 catalog experiments
    # and exactly one COPILOT_ANSWER. Experiments alone do not verify the run — the user
    # needs the answer; no no-op (an answer that proposes nothing is still an answer).
    "strategy-copilot": SkillSpec(kinds=("COPILOT_ANSWER",)),
    # On-demand Operator Copilot (mode "ask"): exactly one COPILOT_ANSWER, read-only — the run
    # may not create experiments (per-run cap 0) and its answer may not list proposals.
    "operator-copilot": SkillSpec(kinds=("COPILOT_ANSWER",)),
    # One human-approved action asked for in chat (Hermes' Mattermost platform, the chat run
    # slot): an advisory CHAT_NOTE, or a runnable experiment. No no-op — an action the human
    # declined in the chat leaves the run unverified, which is what happened.
    "chat-action": SkillSpec(kinds=("CHAT_NOTE",), experiments=True),
    # Host fixture. A stored profile lists it; ALT-ORB-01 does not. A clean cited record
    # is a justified no-op. Persona skills replace this ending with their own rule.
    "profile-note": SkillSpec(kinds=("PROFILE_NOTE",), no_op_rule="clean_record"),
    # Profile copilot. PROFILE_ANSWER, never COPILOT_ANSWER, and no experiment proposals.
    "profile-copilot": SkillSpec(kinds=("PROFILE_ANSWER",)),
    # Discretionary day trader. The hazard record is the fact; these notes do not rank or order.
    "session-plan": SkillSpec(kinds=("SESSION_PLAN",)),
    "session-review": SkillSpec(kinds=("SESSION_REVIEW",), no_op_rule="clean_record"),
    "idea-review": SkillSpec(kinds=("IDEA_REVIEW",)),
    "book-review": SkillSpec(kinds=("BOOK_REVIEW",), no_op_rule="clean_record"),
    "exit-review": SkillSpec(kinds=("EXIT_REVIEW",)),
    "event-brief": SkillSpec(kinds=("EVENT_BRIEF",), no_op_rule="clean_record"),
    "short-thesis": SkillSpec(kinds=("SHORT_THESIS",)),
    "cover-review": SkillSpec(kinds=("COVER_REVIEW",), no_op_rule="clean_record"),
    "futures-session-brief": SkillSpec(kinds=("FUTURES_SESSION_BRIEF",)),
    "futures-session-review": SkillSpec(kinds=("FUTURES_SESSION_REVIEW",), no_op_rule="clean_record"),
    "structure-review": SkillSpec(kinds=("STRUCTURE_REVIEW",), no_op_rule="clean_record"),
    "cycle-review": SkillSpec(kinds=("CYCLE_REVIEW",), no_op_rule="clean_record"),
    "thesis-review": SkillSpec(kinds=("THESIS_REVIEW",)),
    "holdings-review": SkillSpec(kinds=("HOLDINGS_REVIEW",), no_op_rule="clean_record"),
    "income-review": SkillSpec(kinds=("INCOME_REVIEW",), no_op_rule="clean_record"),
    "rebalance-note": SkillSpec(kinds=("REBALANCE_NOTE",), no_op_rule="clean_record"),
    "allocation-review": SkillSpec(kinds=("ALLOCATION_REVIEW",), no_op_rule="clean_record"),
    "plan-check": SkillSpec(kinds=("PLAN_CHECK",), no_op_rule="clean_record"),
    "household-review": SkillSpec(kinds=("HOUSEHOLD_REVIEW",), no_op_rule="clean_record"),
}


def spec_for(skill: str | None) -> SkillSpec | None:
    return SKILL_SPECS.get(skill or "")


def is_expected_output(skill: str | None, typed_output_type: str | None, typed_output: Any) -> bool:
    spec = spec_for(skill)
    if spec is None:
        return False
    if typed_output_type in spec.typed:
        return True
    if typed_output_type == "AdvisoryAnalysis" and isinstance(typed_output, dict):
        return typed_output.get("analysis_kind") in spec.kinds
    return False
