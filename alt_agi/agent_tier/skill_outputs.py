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
  ``no_activity`` (agent_tier/clean_no_op.py) — the run's get_habits read shows no fills and no trips.
  ``nothing_to_report`` (agent_tier/clean_no_op.py, office skills, spec 0009) — the run's own
  whole-office get_briefing read for its session is quiet: no decision, every deliverable on time /
  late / pending (never not_visible), no firing alert, the kill switch allowing trading (a ``[SILENT]`` reply).
  ``no_new_signals`` (agent_tier/clean_no_op.py, product-discovery, spec 0007) — the run's full
  get_product_signals read (window ≥ 30 days) holds no signal record id absent from every proposal of
  its list_product_proposals read.
  ``clean_pre_open`` (agent_tier/clean_no_op.py, pot-preopen, spec 0007) — the run's get_profile read
  shows the session's deterministic pre-open (or event) ProfileCheck clean (never the post-close one).
* ``no_op_reads`` — the zero-row reads that justify a legitimate "nothing to review"
  outcome (``report_no_op``): each is (tool, required args). All must be present in the
  run's ledger with zero items for the run's session date. Empty → no-op not allowed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


NOTHING_TO_REPORT = "nothing_to_report"
NO_NEW_SIGNALS = "no_new_signals"
CLEAN_PRE_OPEN = "clean_pre_open"
# What each named no-op rule requires (``SkillSpec.describe_no_op``, shown to the agent on a refusal).
NO_OP_RULE_DESCRIPTIONS: dict[str, str] = {
    "clean_record": "cite this run's get_profile read showing the day's ProfileCheck clean",
    NOTHING_TO_REPORT: (
        "cite this run's get_briefing read (role omitted or chief, the run's session) "
        "showing no decision, every deliverable on time, late or pending, info.sre.alerts_firing 0 "
        "and the kill switch allowing trading"
    ),
    NO_NEW_SIGNALS: (
        "cite this run's get_product_signals read (include_full=true, window_days >= 30) and its "
        "list_product_proposals read showing every signal record id already cited by a proposal"
    ),
    CLEAN_PRE_OPEN: (
        "cite this run's get_profile read for the run's session whose check is the deterministic "
        "pre-open (or event re-check) ProfileCheck of that session, clean"
    ),
    "no_lab_research_waiting": "cite this run's list_lab_ideas(state=RESEARCHING) read returning no idea",
    "no_lab_reports_due": "cite this run's list_lab_pending_reports read returning no idea",
    "no_activity": "cite this run's get_habits read for the run's pot showing no fills and no closed trips",
    "experiment_queue": (
        "cite the evidence_id of a create_experiment refusal (queue full / duplicate variant) "
        "or of a get_experiment_catalog / list_experiments read showing queue.full=true or "
        "catalog=null"
    ),
}


@dataclass(frozen=True)
class SkillSpec:
    kinds: tuple[str, ...]
    scope: str = "account"  # account | public
    typed: tuple[str, ...] = ()
    no_op_reads: tuple[tuple[str, dict[str, Any]], ...] = field(default_factory=tuple)
    experiments: bool = False
    no_op_rule: str | None = None

    @property
    def default_kind(self) -> str | None:
        """None for a skill that publishes no advisory analysis (the Strategy Lab skills write lab records)."""
        return self.kinds[0] if self.kinds else None

    def describe_no_op(self) -> str:
        if self.no_op_rule in NO_OP_RULE_DESCRIPTIONS:
            return NO_OP_RULE_DESCRIPTIONS[self.no_op_rule]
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
    # slot): an advisory CHAT_NOTE, a runnable experiment, or a change to the person's own pot
    # (verification counts its person_changes rows, services/pot_changes.py). No no-op — an action the human
    # declined in the chat leaves the run unverified, which is what happened.
    "chat-action": SkillSpec(kinds=("CHAT_NOTE",), experiments=True),
    # An advisory profile's review of its day: explains the deterministic ProfileCheck. A clean
    # check (cited get_profile read) is a justified no-op.
    "profile-review": SkillSpec(kinds=("PROFILE_REVIEW",), no_op_rule="clean_record"),
    # Monthly targeted feedback on one pot (get_habits). A month with no fills and no closed trips
    # (cited get_habits read) is a justified no-op.
    "profile-feedback": SkillSpec(kinds=("PROFILE_FEEDBACK",), no_op_rule="no_activity"),
    # Profile copilot. PROFILE_ANSWER, never COPILOT_ANSWER, and no experiment proposals.
    "profile-copilot": SkillSpec(kinds=("PROFILE_ANSWER",)),
    # Spec 0007 — @chief's office brief / wrap (office slot): an OFFICE_BRIEF citing only this run's
    # get_briefing read, or a quiet whole office (``[SILENT]``).
    "chief-brief": SkillSpec(kinds=("OFFICE_BRIEF",), no_op_rule=NOTHING_TO_REPORT),
    # @chief's monthly staff review (office slot, the month's first session only): always publishes.
    "staff-review": SkillSpec(kinds=("STAFF_REVIEW",)),
    # @product's weekly discovery (main slot): at most 3 proposals, or no signal record left uncited.
    "product-discovery": SkillSpec(kinds=("PRODUCT_PROPOSAL",), no_op_rule=NO_NEW_SIGNALS),
    # @coach's pre-open voice of one pot: speaks only when the session's pre-open check is not clean.
    "pot-preopen": SkillSpec(kinds=("PROFILE_REVIEW",), no_op_rule=CLEAN_PRE_OPEN),
    # Strategy Lab (spec 0017). The expected output is the lab record the run wrote (agent_tier/lab_runs.py):
    # @quant's chat runs (intake: a LabIdea; spec: an owner-approved StrategySpec), @analyst's research on the
    # public principal (a LabResearchReport, or no idea waiting) and @quant's report (an idea's new state
    # posted in #lab, or none due).
    "strategy-intake": SkillSpec(kinds=(), typed=("LabIdea",)),
    "strategy-spec": SkillSpec(kinds=(), typed=("StrategySpec",)),
    "strategy-research": SkillSpec(kinds=(), typed=("LabResearchReport",), scope="public",
                                   no_op_rule="no_lab_research_waiting"),
    "strategy-report": SkillSpec(kinds=(), typed=("StrategyReport",), no_op_rule="no_lab_reports_due"),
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
