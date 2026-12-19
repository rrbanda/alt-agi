"""Write tools — advisory only; scope and provenance are stamped from the active run.
Each tool collects its typed arguments into an agent_tier.publishing request object."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from mcp.server.fastmcp import Context
from mcp.server.fastmcp.exceptions import ToolError
from pydantic import Field

from alt_agi.agent_tier import publishing
from alt_agi.agent_tier.harness_runs import begin_harness_run, end_harness_run
from alt_agi.agent_tier.learning import propose_lesson as gate_lesson
from alt_agi.agent_tier.read_evidence import ReadEvidence
from alt_agi.agent_tier.refs import InputRef
from alt_agi.agent_tier.scope import writable_run
from alt_agi.contracts.advisory import AdvisoryKind, AuditCheck, Defect, Hypothesis, Observation, TradeExplanation
from alt_agi.mcp_server.core import (
    _principal_name,
    _call,
    _call_raw,
    _publish,
    _raise_for,
    _record,
    _refusals_as_tool_errors,
    _resolve,
    mcp,
)
from alt_agi.mcp_server.models import (
    _MAX_TEXT,
    DATE,
    EVIDENCE_IDS,
    REF_HELP,
    STRATEGY,
    AgentSkill,
    CopilotAnswerInput,
    ExperimentCreated,
    LessonAccepted,
    RunBegun,
    RunEnded,
    NoOpRecorded,
    PublishResult,
    ResultPublished,
    VariantInput,
)


@mcp.tool(
    description=(
        "Publish an ADVISORY analysis (typed_output_type=AdvisoryAnalysis). Never supersedes or replaces "
        "deterministic records; reviewed records are referenced by id only. skill_name, session_date, "
        "strategy_id and the data scope are set by alt-agi from the run (omit them; a different value is "
        "refused). analysis_kind defaults to this skill's kind. Every number in the summary and in each "
        "statement must appear in the evidence it cites (use calc for derived values). checks / defects are "
        "for PIPELINE_AUDIT only: each defect names severity (blocker|high|medium|low), the affected "
        "record_ids, the check, expected vs observed (grounded numbers) and a fix_area; their record ids are "
        "added to reviewed_record_ids. copilot_answer is for COPILOT_ANSWER only (skills strategy-copilot / "
        "operator-copilot; operator-copilot answers list no proposals): "
        "the answer to the user's request, listing exactly the experiments this run created (parameters = "
        "their overrides), what was not possible (verbatim request_fragment + reason_code) and grounded_in "
        "incl. the get_experiment_catalog read; request_id is stamped from the run."
    )
)
@_refusals_as_tool_errors
async def publish_advisory_analysis(
    ctx: Context,
    summary: str = Field(min_length=1, max_length=_MAX_TEXT),
    analysis_kind: AdvisoryKind | None = None,
    skill_name: AgentSkill | None = None,
    strategy_id: STRATEGY | None = None,
    session_date: DATE | None = None,
    reviewed_record_ids: list[str] = Field(default_factory=list, max_length=100),
    observations: list[Observation] = Field(default_factory=list, max_length=50),
    hypotheses: list[Hypothesis] = Field(default_factory=list, max_length=20),
    disagreements: list[Observation] = Field(default_factory=list, max_length=20),
    open_questions: list[str] = Field(default_factory=list, max_length=20),
    evidence_ids: EVIDENCE_IDS = Field(default_factory=list),
    limitations: list[str] = Field(default_factory=list, max_length=20),
    input_snapshot_ids: list[str] = Field(default_factory=list, max_length=20),
    valid_days: int = Field(default=30, ge=1, le=365),
    checks: list[AuditCheck] = Field(default_factory=list, max_length=60),
    defects: list[Defect] = Field(default_factory=list, max_length=30),
    trade_explanations: list[TradeExplanation] = Field(default_factory=list, max_length=60),
    copilot_answer: CopilotAnswerInput | None = None,
) -> PublishResult:
    req = publishing.AdvisoryRequest(
        summary=summary,
        analysis_kind=analysis_kind,
        skill_name=skill_name,
        strategy_id=strategy_id,
        session_date=session_date,
        reviewed_record_ids=reviewed_record_ids,
        observations=observations,
        hypotheses=hypotheses,
        disagreements=disagreements,
        open_questions=open_questions,
        evidence_ids=evidence_ids,
        limitations=limitations,
        input_snapshot_ids=input_snapshot_ids,
        valid_days=valid_days,
        checks=checks,
        defects=defects,
        trade_explanations=trade_explanations,
        copilot_answer=copilot_answer,
    )
    return await _publish(ctx, await publishing.advisory_draft(req))


@mcp.tool(
    description=(
        "Publish the post-session debrief (AdvisoryAnalysis, kind SESSION_DEBRIEF) for the run's trading "
        "day. session_date / strategy_id / environment come from the run. trade_explanations ('explain my "
        "day'): one item per closed trade of the session's TRADE_OUTCOME (action=entered: symbol, "
        "entry_reason, exit_reason = its close_reason verbatim, pnl = its gross_pnl, tier if recorded, a "
        "plain-English explanation, grounded_in incl. the TRADE_OUTCOME read) plus notable skipped signals "
        "(action=skipped, skip_reason). Unknown reasons: 'reason not recorded'. alt-agi rejects mismatched "
        "exit_reason / pnl, trades not in TRADE_OUTCOME, symbols or numbers not in the cited evidence, and "
        "returns explanation_coverage (complete | incomplete + missing_symbols)."
    )
)
@_refusals_as_tool_errors
async def publish_session_debrief(
    ctx: Context,
    summary: str = Field(min_length=1, max_length=_MAX_TEXT),
    session_date: DATE | None = None,
    strategy_id: STRATEGY | None = None,
    reviewed_record_ids: list[str] = Field(default_factory=list, max_length=100),
    observations: list[Observation] = Field(default_factory=list, max_length=50),
    hypotheses: list[Hypothesis] = Field(default_factory=list, max_length=20),
    disagreements: list[Observation] = Field(default_factory=list, max_length=20),
    open_questions: list[str] = Field(default_factory=list, max_length=20),
    evidence_ids: EVIDENCE_IDS = Field(default_factory=list),
    limitations: list[str] = Field(default_factory=list, max_length=20),
    input_snapshot_ids: list[str] = Field(default_factory=list, max_length=20),
    trade_explanations: list[TradeExplanation] = Field(default_factory=list, max_length=60),
) -> PublishResult:
    req = publishing.AdvisoryRequest(
        summary=summary,
        analysis_kind=AdvisoryKind.SESSION_DEBRIEF,
        skill_name="session-debrief",
        strategy_id=strategy_id,
        session_date=session_date,
        reviewed_record_ids=reviewed_record_ids,
        observations=observations,
        hypotheses=hypotheses,
        disagreements=disagreements,
        open_questions=open_questions,
        evidence_ids=evidence_ids,
        limitations=limitations,
        input_snapshot_ids=input_snapshot_ids,
        valid_days=90,
        trade_explanations=trade_explanations,
    )
    return await _publish(ctx, await publishing.advisory_draft(req))


@mcp.tool(
    description=(
        "Publish an execution-quality analysis (typed_output_type=ExecutionAnalysis). Pass the evidence_id "
        "of a get_execution_analytics result: alt-agi copies every number from that recorded output (you "
        "never type them). session_date / strategy_id / environment come from the run."
    )
)
@_refusals_as_tool_errors
async def publish_execution_analysis(
    ctx: Context,
    summary: str = Field(min_length=1, max_length=_MAX_TEXT),
    analytics_evidence_id: str = Field(max_length=80, description="evidence_id of a get_execution_analytics result"),
    session_date: DATE | None = None,
    strategy_id: STRATEGY | None = None,
    evidence_ids: EVIDENCE_IDS = Field(default_factory=list),
    limitations: list[str] = Field(default_factory=list, max_length=20),
    input_snapshot_ids: list[str] = Field(default_factory=list, max_length=20),
) -> PublishResult:
    req = publishing.ExecutionRequest(
        summary=summary,
        analytics_evidence_id=analytics_evidence_id,
        session_date=session_date,
        strategy_id=strategy_id,
        evidence_ids=evidence_ids,
        limitations=limitations,
        input_snapshot_ids=input_snapshot_ids,
    )
    return await _publish(ctx, await publishing.execution_draft(req))


@mcp.tool(
    description=(
        "End the run with a legitimate 'nothing to review' outcome instead of publishing. Only accepted "
        "when this run's ledger shows the skill's relevant list read(s) for the run's session date "
        "returned zero items (cite their evidence ids). Never use it for a data gap (provider error, "
        "missing import) — publish the analysis with that limitation instead."
    )
)
@_refusals_as_tool_errors
async def report_no_op(
    ctx: Context,
    reason: str = Field(min_length=1, max_length=1000),
    evidence_ids: EVIDENCE_IDS = Field(min_length=1),
) -> NoOpRecorded:
    from alt_agi.agent_tier.service import NoOpRefused, record_no_op  # noqa: PLC0415

    run = writable_run("report_no_op")
    try:
        await record_no_op(run.run_id, reason, list(evidence_ids))
    except NoOpRefused as exc:
        raise ToolError(f"no-op refused: {exc}") from None
    return NoOpRecorded(recorded=True, producer_run_id=run.run_id)


@mcp.tool(
    description=(
        "Propose an experiment for a hypothesis. With a `variant` (1–3 overrides of parameters from "
        "get_experiment_catalog) it is QUEUED for a deterministic backtest whose verdict alt-agi computes "
        "against pre-registered thresholds; without one (or if invalid) it is stored NOT_RUNNABLE with "
        "reasons. Creating one changes nothing in trading. An identical variant returns the existing "
        "experiment (duplicate=true); a full queue is refused — both return an evidence_id that "
        "report_no_op accepts. Requires the thesis "
        "challenge: devils_advocate (the strongest case AGAINST, from the same evidence: "
        "challenge_evidence must be a subset of supporting_evidence), pre_mortem (assume the change was "
        "deployed and lost money over 3 months — the most likely reason), prior_evidence (what consensus / "
        "published ORB evidence such as RVOL-led stock selection says versus this hypothesis) and "
        "invalidation_conditions (observable results that would refute it)."
    )
)
@_refusals_as_tool_errors
async def create_experiment(
    ctx: Context,
    hypothesis: str = Field(min_length=1, max_length=2000),
    observed_problem: str = Field(min_length=1, max_length=2000),
    proposed_change: str = Field(min_length=1, max_length=2000),
    expected_mechanism: str = Field(default="", max_length=2000),
    evaluation_metrics: list[str] = Field(min_length=1, max_length=20),
    acceptance_criteria: list[str] = Field(min_length=1, max_length=20),
    supporting_evidence: EVIDENCE_IDS = Field(
        min_length=1,
        max_length=50,
        description="Evidence ids (ev_...) from this run's read tools that motivated the hypothesis",
    ),
    required_datasets: list[str] = Field(default_factory=list, max_length=20),
    evaluation_periods: list[str] = Field(default_factory=list, max_length=20),
    out_of_sample_methodology: str = Field(default="walk-forward on sessions after the proposal date", max_length=1000),
    transaction_cost_assumptions: str = Field(default="as configured in replay", max_length=500),
    baseline_strategy_id: STRATEGY = "ALT-ORB-01",
    invalidation_conditions: list[Annotated[str, Field(min_length=1, max_length=500)]] = Field(
        default_factory=list,
        max_length=20,
        description="Observable outcomes that would refute the hypothesis (pre-registered)",
    ),
    devils_advocate: str = Field(
        default="", max_length=2000, description="Strongest case against the hypothesis from the same evidence"
    ),
    challenge_evidence: EVIDENCE_IDS = Field(
        default_factory=list, description="Evidence ids the counter-case uses (subset of supporting_evidence)"
    ),
    pre_mortem: str = Field(
        default="", max_length=2000, description="Deployed and lost money over 3 months — most likely why?"
    ),
    prior_evidence: str = Field(
        default="", max_length=2000, description="What consensus / published ORB evidence says versus this hypothesis"
    ),
    variant: VariantInput | None = Field(
        default=None, description="The backtestable change: 1–3 catalog parameter overrides"
    ),
) -> ExperimentCreated:
    proposal = publishing.ExperimentProposal(
        hypothesis=hypothesis,
        observed_problem=observed_problem,
        proposed_change=proposed_change,
        expected_mechanism=expected_mechanism,
        evaluation_metrics=evaluation_metrics,
        acceptance_criteria=acceptance_criteria,
        supporting_evidence=supporting_evidence,
        required_datasets=required_datasets,
        evaluation_periods=evaluation_periods,
        out_of_sample_methodology=out_of_sample_methodology,
        transaction_cost_assumptions=transaction_cost_assumptions,
        baseline_strategy_id=baseline_strategy_id,
        invalidation_conditions=invalidation_conditions,
        devils_advocate=devils_advocate,
        challenge_evidence=challenge_evidence,
        pre_mortem=pre_mortem,
        prior_evidence=prior_evidence,
        variant=variant,
    )
    return await _create_experiment(ctx, proposal)


async def _create_experiment(ctx: Context, proposal: publishing.ExperimentProposal) -> ExperimentCreated:
    run = writable_run("create_experiment")
    experiment_id, body = await publishing.experiment_body(run, proposal)
    status, res = await _call_raw(ctx, "POST", "/v1/experiments", body=body)
    queue_full = publishing.queue_full_detail(status, res)
    if queue_full is not None or publishing.is_duplicate(status, res):
        return await _guard_outcome(ctx, run.run_id, res, queue_full, proposal.variant)
    _raise_for("POST", "/v1/experiments", status, res)
    return ExperimentCreated(
        created=bool(res.get("created")),
        experiment_id=experiment_id,
        producer_run_id=run.run_id,
        status=res.get("status"),
        status_reasons=list(res.get("status_reasons") or []),
    )


async def _guard_outcome(
    ctx: Context, run_id: str, res: Any, queue_full: dict[str, Any] | None, variant: Any
) -> ExperimentCreated:
    """Record a server-side guard outcome (queue full / duplicate) in the run's ledger:
    its evidence id is what report_no_op accepts (the agent cannot fabricate it)."""
    outcome = publishing.guard_outcome(res, queue_full, variant)
    recorded = await _record(
        ctx,
        outcome,
        ReadEvidence(
            "create_experiment",
            {"outcome": outcome["outcome"]},
            source="alt-agi:experiments",
            source_reference=str(outcome.get("existing_experiment_id") or "experiment-queue"),
        ),
    )
    if queue_full is not None:
        raise ToolError(
            f"experiment queue full ({queue_full.get('active')}/{queue_full.get('max_queued')} "
            f"QUEUED/RUNNING) — nothing was created. Call report_no_op citing evidence_id "
            f"{recorded.get('evidence_id')}."
        )
    return ExperimentCreated(
        created=False,
        duplicate=True,
        experiment_id=str(res.get("experiment_id")),
        producer_run_id=run_id,
        status=res.get("status"),
        evidence_id=recorded.get("evidence_id"),
        detail=f"identical variant already exists (status {res.get('status')}, "
        f"verdict {res.get('verdict')}) — nothing was created. Propose a "
        "different variant or call report_no_op citing evidence_id.",
    )


@mcp.tool(
    description=(
        "Record the result of an experiment evaluation. Metrics must come from a replay/shadow/paper "
        "evaluation output you read via tools — never estimate them."
    )
)
@_refusals_as_tool_errors
async def publish_experiment_result(
    ctx: Context,
    experiment_id: str = Field(max_length=200),
    source_type: Literal["HISTORICAL_REPLAY", "SHADOW_SIMULATION", "PAPER_ACTUAL"] = "HISTORICAL_REPLAY",
    baseline_metrics: dict[str, InputRef] = Field(max_length=50, description="metric name -> " + REF_HELP),
    variant_metrics: dict[str, InputRef] = Field(max_length=50, description="metric name -> reference"),
    sample_size: int = Field(ge=0),
    acceptance_met: bool | None = None,
    is_bar_modeled: bool = True,
    out_of_sample: bool = True,
    additional_limitations: list[str] = Field(default_factory=list, max_length=20),
    evidence_ids: EVIDENCE_IDS = Field(
        min_length=1, max_length=50, description="Evidence ids of the evaluation output(s) the metrics were read from"
    ),
) -> ResultPublished:
    run = writable_run("publish_experiment_result")
    values, inputs, _derived = await _resolve(ctx, publishing.metric_refs(baseline_metrics, variant_metrics))
    metrics = publishing.single_metrics(values, baseline_metrics, variant_metrics)
    req = publishing.ResultRequest(
        experiment_id=experiment_id,
        source_type=source_type,
        sample_size=sample_size,
        acceptance_met=acceptance_met,
        is_bar_modeled=is_bar_modeled,
        out_of_sample=out_of_sample,
        additional_limitations=additional_limitations,
        evidence_ids=evidence_ids,
    )
    result_id, body = publishing.result_body(run, req, metrics, inputs)
    res = await _call(ctx, "POST", f"/v1/experiments/{experiment_id}/results", body=body)
    return ResultPublished(
        created=bool(res.get("created")),
        result_id=result_id,
        producer_run_id=run.run_id,
        comparison=res.get("comparison") or {},
    )


@mcp.tool(
    description=(
        "Propose ONE operational lesson after a tool call of this run failed and you found the cause. "
        "Call it only after the run's main output is published (or report_no_op recorded). Cite the "
        "failure_id(s) (tf_...) shown at the start of the failed call's error — all for the same tool and error. "
        "text: one generalizable rule plus a short why, about calling that tool correctly (e.g. which "
        "argument shape or limit to respect, or which read/check to do first) — no digits, tickers, ids, "
        "links or quotes from data, no override of the task, and no other write tool named. alt-agi checks "
        "it deterministically and, if accepted, shows it to later runs as a hint; it is retired "
        "automatically if the failure keeps recurring. Optional: skip when the failure was a one-off."
    )
)
@_refusals_as_tool_errors
async def propose_lesson(
    ctx: Context,
    text: str = Field(min_length=1, max_length=400, description="One rule + why, 24-280 characters, one line"),
    failure_ids: list[Annotated[str, Field(pattern=r"^tf_[A-Za-z0-9]+_[0-9]+$")]] = Field(
        min_length=1, max_length=5, description="Failure ids (tf_...) of this run, same tool and error"
    ),
) -> LessonAccepted:
    run = writable_run("propose_lesson")
    lesson = await gate_lesson(run, text=text, failure_ids=list(failure_ids))
    return LessonAccepted(
        accepted=True,
        lesson_id=lesson["lesson_id"],
        tool=lesson["tool"],
        error_class=lesson["error_class"],
        data_scope=lesson["data_scope"],
        producer_run_id=run.run_id,
    )


class HarnessPrincipalOnly(ToolError):
    def __init__(self, tool: str) -> None:
        super().__init__(f"{tool} is for the agent harness principal only")


def _agent_caller(ctx: Context, tool: str) -> str:
    from alt_agi.services.provenance import agent_principals  # noqa: PLC0415

    name = _principal_name(ctx)
    if name is None or name not in agent_principals():
        raise HarnessPrincipalOnly(tool)
    return name


@mcp.tool(
    description=(
        "FIRST call of a scheduled / event-triggered alt-agi job: register this run with alt-agi. "
        "skill = the alt-agi skill this job runs (e.g. pipeline-audit). session_date defaults to "
        "today's ET date (pass it when the trigger context names another). Returns run_id and the "
        "run's scope (session_date, strategy_id, environment, inputs). Refusals end the job: "
        "'not a trading day', 'busy' (another run is active), 'duplicate' (already verified today). "
        "Every read is recorded as evidence and every write is checked against this run."
    )
)
@_refusals_as_tool_errors
async def begin_run(
    ctx: Context,
    skill: str = Field(min_length=1, max_length=64),
    session_date: DATE | None = None,
    label: str | None = Field(default=None, max_length=200, description="The harness job name (for the run log)"),
    subject: str | None = Field(
        default=None, max_length=200, description="Event skills: what the event is about (the alert fingerprint)"
    ),
) -> RunBegun:
    principal = _agent_caller(ctx, "begin_run")
    out = await begin_harness_run(principal, skill, session_date, label, subject)
    return RunBegun.model_validate({k: out.get(k) for k in RunBegun.model_fields})


@mcp.tool(
    description=(
        "LAST call of a job started with begin_run, after the skill's output is published (or "
        "report_no_op recorded): alt-agi verifies the run (expected output or justified no-op, "
        "every record grounded) and closes it. Returns verified + any problems."
    )
)
@_refusals_as_tool_errors
async def end_run(
    ctx: Context,
    note: str | None = Field(default=None, max_length=500, description="Optional one-line wrap-up"),
) -> RunEnded:
    principal = _agent_caller(ctx, "end_run")
    out = await end_harness_run(principal, note)
    return RunEnded(**out)
