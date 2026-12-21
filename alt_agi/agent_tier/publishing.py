"""Agent publishing: what an advisory write becomes before it reaches the REST validators.

The MCP write tools are thin: they collect the agent's typed arguments into a request
object and call this module, which

* stamps the record's scope from the ACTIVE RUN (agent_tier/scope.py);
* renders ``evidence[]`` from the run's ledger for every cited id — never from agent
  text (ids the ledger does not hold get an empty placeholder that the REST grounding
  check rejects with a 422 naming the id);
* computes SESSION_DEBRIEF ``explanation_coverage`` from the cited TRADE_OUTCOME read;
* copies ExecutionAnalysis numbers from a recorded ``get_execution_analytics`` result;
* builds experiment / experiment-result bodies (provenance stamped from the run) and
  the ledger record of a server-side guard outcome (duplicate / queue full).

The REST layer re-checks everything (services/provenance.py, agent_tier/evidence/).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, UTC
from typing import Any, cast

from alt_agi.agent_tier.evidence import ledger, render_evidence
from alt_agi.agent_tier.refs import RefError, as_numbers, given_flags
from alt_agi.agent_tier.scope import (
    AgentToolRefused,
    RequestedScope,
    active_run,
    data_scope,
    mismatch,
    own_closure,
    run_scope,
    stamp_scope,
    writable_run,
)
from alt_agi.agent_tier.state import ActiveRun
from alt_agi.contracts.advisory import AUDIT_KINDS, AdvisoryKind, AuditCheck, Defect
from alt_agi.contracts.core import SourceType

_SOURCE_TYPE = {
    "paper": SourceType.PAPER_ACTUAL.value,
    "live": SourceType.LIVE_ACTUAL.value,
    "public": SourceType.PUBLIC_OBSERVATION.value,
}


def now() -> datetime:
    return datetime.now(UTC)


def iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


# ── evidence rendering ───────────────────────────────────────────────────────


def _placeholder(evidence_id: str, as_of: datetime) -> dict[str, Any]:
    return {
        "evidence_id": evidence_id,
        "source": "unverified",
        "source_reference": "",
        "observed_at": iso(as_of),
        "available_at": iso(as_of),
        "description": "not in this run's evidence ledger",
    }


async def rendered_evidence(run_id: str, cited: list[str], as_of: datetime) -> list[dict]:
    """Server-rendered evidence[] for every cited id the run's ledger holds (in cite order).

    Ids the ledger does not hold for this run get an empty placeholder (no agent text),
    which the REST grounding check (api/provenance.py rule 7) rejects with a 422 naming
    the id — so the agent learns which citation was wrong.
    """
    ordered = list(dict.fromkeys(i for i in cited if isinstance(i, str)))
    entries = await ledger().get_many(ordered)
    out = []
    for i in ordered:
        entry = entries.get(i)
        if entry is not None and entry["run_id"] == run_id:
            out.append(render_evidence(entry, as_of))
        else:
            out.append(_placeholder(i, as_of))
    return out


def claim_ids(*groups: list) -> list[str]:
    out: list[str] = []
    for group in groups:
        for item in group or []:
            out += list(getattr(item, "grounded_in", None) or [])
    return out


# ── intelligence records ─────────────────────────────────────────────────────


@dataclass(frozen=True)
class RecordDraft:
    """One advisory record a publish tool asks for (scope comes from the run)."""

    typed_output_type: str
    typed_output: dict[str, Any]
    summary: str
    cited_evidence: list[str]
    limitations: list[str]
    input_snapshot_ids: list[str]
    valid_days: int
    requested: RequestedScope = field(default_factory=RequestedScope)


@dataclass(frozen=True)
class PreparedRecord:
    """The POST /v1/intelligence body plus the scope alt-agi stamped on it."""

    body: dict[str, Any]
    intelligence_id: str
    producer_run_id: str
    typed_output_type: str
    skill_name: str
    session_date: str | None
    strategy_id: str
    environment: str
    explanation_coverage: dict[str, Any] | None = None

    def result_fields(self) -> dict[str, Any]:
        return {
            "id": self.intelligence_id,
            "producer_run_id": self.producer_run_id,
            "typed_output_type": self.typed_output_type,
            "skill_name": self.skill_name,
            "session_date": self.session_date,
            "strategy_id": self.strategy_id,
            "environment": self.environment,
            "explanation_coverage": self.explanation_coverage,
        }


def _context(scope: Any, environment: str, session_date: str | None) -> dict[str, Any]:
    return {
        "installation_id": "agent-tier",
        "environment": environment,
        "account_ref": "",
        "strategy_id": scope.strategy_id,
        "strategy_version": "",
        "config_digest": "",
        "session_date": session_date,
        "data_feed": "agent",
        # An evaluation replay (run args.eval) publishes non-operational records only.
        "source_type": SourceType.SHADOW_SIMULATION.value
        if (getattr(scope, "args", None) or {}).get("eval")
        else _SOURCE_TYPE.get(environment, SourceType.PAPER_ACTUAL.value),
    }


async def _explanation_coverage(
    run_id: str, scope: Any, draft: RecordDraft, typed: dict[str, Any], session_date: str | None
) -> dict[str, Any]:
    """ "Explain my day": coverage is computed by alt-agi from the cited TRADE_OUTCOME read
    (never by the agent) and re-checked on write (agent_tier/trade_explanations.py)."""
    from alt_agi.agent_tier.trade_explanations import compute_coverage  # noqa: PLC0415

    own = await own_closure(run_id, draft.cited_evidence)
    return compute_coverage(
        typed,
        list(dict.fromkeys(draft.cited_evidence)),
        own,
        session_date=session_date,
        environment=scope.environment,
        strategy_id=scope.strategy_id,
    )


async def prepare_record(draft: RecordDraft) -> PreparedRecord:
    """Publish one advisory record. skill_name, session_date, strategy_id and the
    environment / source type are stamped from the ACTIVE RUN (H2/M3): agent-supplied
    values that differ are refused with an explanation; data scope is never the agent's
    choice — public only for public-review skills whose cited evidence is all public."""
    run = active_run()
    scope = await run_scope(run)
    session_date = stamp_scope(scope, draft.requested)
    environment = await data_scope(run.run_id, scope, draft.cited_evidence)
    typed = {**draft.typed_output, "session_date": session_date}
    as_of = now()
    evidence = await rendered_evidence(run.run_id, draft.cited_evidence, as_of)
    from alt_agi.services.profiles import get_profile  # noqa: PLC0415

    profile = await get_profile(scope.strategy_id)
    metrics: dict[str, Any] = {}
    if profile is not None and profile.decision_right == "advise":
        metrics["profile_horizon"] = profile.horizon
    intelligence_id = f"{run.run_id}-{draft.typed_output_type.lower()}-{uuid.uuid4().hex[:8]}"
    if draft.typed_output_type == "AdvisoryAnalysis" and typed.get("trade_explanations"):
        typed["explanation_coverage"] = await _explanation_coverage(run.run_id, scope, draft, typed, session_date)
    body = {
        "intelligence_id": intelligence_id,
        "producer_run_id": run.run_id,
        "skill_name": scope.skill,
        "skill_version": "",
        "model_id": run.model_id,
        "context": _context(scope, environment, session_date),
        "input_snapshot_ids": draft.input_snapshot_ids,
        "as_of": iso(as_of),
        "valid_until": iso(as_of + timedelta(days=draft.valid_days)),
        "status": "COMPLETE",
        "evidence": evidence,
        "findings": [],
        "metrics": metrics,
        "typed_output_type": draft.typed_output_type,
        "typed_output": typed,
        "summary": draft.summary,
        "limitations": draft.limitations,
    }
    return PreparedRecord(
        body=body,
        intelligence_id=intelligence_id,
        producer_run_id=run.run_id,
        typed_output_type=draft.typed_output_type,
        skill_name=scope.skill,
        session_date=session_date,
        strategy_id=scope.strategy_id,
        environment=environment,
        explanation_coverage=typed.get("explanation_coverage"),
    )


# ── AdvisoryAnalysis ─────────────────────────────────────────────────────────


@dataclass(frozen=True)
class AdvisoryRequest:
    """The arguments of publish_advisory_analysis / publish_session_debrief."""

    summary: str
    analysis_kind: AdvisoryKind | None = None
    skill_name: str | None = None
    strategy_id: str | None = None
    session_date: str | None = None
    reviewed_record_ids: list[str] = field(default_factory=list)
    observations: list[Any] = field(default_factory=list)
    hypotheses: list[Any] = field(default_factory=list)
    disagreements: list[Any] = field(default_factory=list)
    open_questions: list[str] = field(default_factory=list)
    evidence_ids: list[str] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)
    input_snapshot_ids: list[str] = field(default_factory=list)
    valid_days: int = 30
    checks: list[Any] = field(default_factory=list)
    defects: list[Any] = field(default_factory=list)
    trade_explanations: list[Any] = field(default_factory=list)
    copilot_answer: Any = None  # mcp_server.server.CopilotAnswerInput
    profile_answer: Any = None
    product_proposal: Any = None  # mcp_server.models.ProductProposalInput


def _resolve_kind(run: ActiveRun, requested: AdvisoryKind | None) -> str | None:
    from alt_agi.agent_tier.skill_outputs import spec_for  # noqa: PLC0415

    spec = spec_for(run.skill)
    kind = requested.value if requested is not None else (spec.default_kind if spec else None)
    if spec is not None and kind not in spec.kinds:
        raise AgentToolRefused(
            f"analysis_kind {kind!r} is not an output of skill {run.skill!r}; allowed: {list(spec.kinds)}"
        )
    return kind


def _check_kind_fields(kind: str | None, req: AdvisoryRequest) -> None:
    if (req.checks or req.defects) and kind not in {k.value for k in AUDIT_KINDS}:
        raise AgentToolRefused(
            "checks / defects are only accepted for the audit kinds PIPELINE_AUDIT / PREMARKET_CHECK "
            "(skills pipeline-audit, premarket-check); put other disagreements in `disagreements`"
        )
    if req.trade_explanations and kind != AdvisoryKind.SESSION_DEBRIEF.value:
        raise AgentToolRefused(
            "trade_explanations are only accepted for analysis_kind SESSION_DEBRIEF "
            "(skill session-debrief, publish_session_debrief)"
        )


def _profile_payload(kind: str | None, answer: Any) -> dict[str, Any] | None:
    """PROFILE_ANSWER carries the answer text and its citations. It proposes no experiment."""
    if kind != AdvisoryKind.PROFILE_ANSWER.value:
        if answer is not None:
            msg = "profile_answer is only accepted for analysis_kind PROFILE_ANSWER (skill profile-copilot)"
            raise AgentToolRefused(msg)
        return None
    if answer is None:
        msg = "analysis_kind PROFILE_ANSWER needs profile_answer"
        raise AgentToolRefused(msg)
    return answer.model_dump()


def _proposal_payload(kind: str | None, proposal: Any) -> dict[str, Any] | None:
    """PRODUCT_PROPOSAL carries the proposal; its citations are checked on write (agent_tier/evidence)."""
    if kind != AdvisoryKind.PRODUCT_PROPOSAL.value:
        if proposal is not None:
            msg = "product_proposal is only accepted for analysis_kind PRODUCT_PROPOSAL (skill product-discovery)"
            raise AgentToolRefused(msg)
        return None
    if proposal is None:
        msg = "analysis_kind PRODUCT_PROPOSAL needs product_proposal"
        raise AgentToolRefused(msg)
    return proposal.model_dump(exclude_none=True)


async def _copilot_payload(run: ActiveRun, kind: str | None, answer: Any) -> dict[str, Any] | None:
    """The COPILOT_ANSWER payload with request_id stamped from the run."""
    if kind != AdvisoryKind.COPILOT_ANSWER.value:
        if answer is not None:
            raise AgentToolRefused(
                "copilot_answer is only accepted for analysis_kind COPILOT_ANSWER "
                "(skills strategy-copilot / operator-copilot)"
            )
        return None
    if answer is None:
        raise AgentToolRefused("analysis_kind COPILOT_ANSWER needs copilot_answer")
    scope = await run_scope(run)
    request_id = (scope.args or {}).get("request_id")
    if answer.request_id and answer.request_id != request_id:
        raise mismatch("request_id", answer.request_id, request_id)
    return {**answer.model_dump(exclude={"request_id"}), "request_id": request_id}


def _reviewed_ids(req: AdvisoryRequest) -> list[str]:
    items = cast("list[AuditCheck | Defect]", [*req.checks, *req.defects])
    return list(dict.fromkeys([*req.reviewed_record_ids, *(r for item in items for r in item.record_ids)]))


def _advisory_typed(
    kind: str | None, req: AdvisoryRequest, payloads: dict[str, dict[str, Any] | None]
) -> dict[str, Any]:
    """``payloads``: the kind-specific blocks (copilot_answer, profile_answer, product_proposal) or None."""
    typed: dict[str, Any] = {
        "advisory_only": True,
        "analysis_kind": kind,
        "reviewed_record_ids": _reviewed_ids(req),
        "observations": [o.model_dump() for o in req.observations],
        "hypotheses": [h.model_dump() for h in req.hypotheses],
        "disagreements": [d.model_dump() for d in req.disagreements],
        "open_questions": req.open_questions,
    }
    if kind in {k.value for k in AUDIT_KINDS}:
        typed["checks"] = [c.model_dump() for c in req.checks]
        typed["defects"] = [d.model_dump() for d in req.defects]
    if req.trade_explanations:
        typed["trade_explanations"] = [t.model_dump() for t in req.trade_explanations]
    typed |= {key: block for key, block in payloads.items() if block is not None}
    return typed


async def advisory_draft(req: AdvisoryRequest) -> RecordDraft:
    """Validate an advisory request against the run's skill and build its record draft."""
    run = active_run()
    kind = _resolve_kind(run, req.analysis_kind)
    _check_kind_fields(kind, req)
    payloads = {
        "copilot_answer": await _copilot_payload(run, kind, req.copilot_answer),
        "profile_answer": _profile_payload(kind, req.profile_answer),
        "product_proposal": _proposal_payload(kind, req.product_proposal),
    }
    cited = claim_ids(
        req.observations, req.hypotheses, req.disagreements, req.checks, req.defects, req.trade_explanations
    )
    for block in payloads.values():
        cited += list((block or {}).get("grounded_in") or [])
    cited += list(req.evidence_ids)
    return RecordDraft(
        typed_output_type="AdvisoryAnalysis",
        typed_output=_advisory_typed(kind, req, payloads),
        summary=req.summary,
        cited_evidence=cited,
        limitations=req.limitations,
        input_snapshot_ids=req.input_snapshot_ids,
        valid_days=req.valid_days,
        requested=RequestedScope(req.skill_name, req.strategy_id, req.session_date),
    )


# ── ExecutionAnalysis ────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ExecutionRequest:
    """The arguments of publish_execution_analysis."""

    summary: str
    analytics_evidence_id: str
    session_date: str | None = None
    strategy_id: str | None = None
    evidence_ids: list[str] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)
    input_snapshot_ids: list[str] = field(default_factory=list)


def _is_execution_read(entry: dict[str, Any] | None, run_id: str) -> bool:
    return not (
        entry is None
        or entry["run_id"] != run_id
        or entry.get("tool") != "get_execution_analytics"
        or not entry.get("payload_kept")
        or not isinstance((entry.get("payload") or {}).get("analytics"), dict)
    )


async def execution_draft(req: ExecutionRequest) -> RecordDraft:
    """ExecutionAnalysis whose every number is copied from the cited recorded analytics."""
    from alt_agi.contracts.core import ExecutionAnalysis  # noqa: PLC0415

    run = writable_run("publish_execution_analysis")
    entry = (await ledger().get_many([req.analytics_evidence_id])).get(req.analytics_evidence_id)
    if entry is None or not _is_execution_read(entry, run.run_id):
        raise AgentToolRefused(
            f"analytics_evidence_id {req.analytics_evidence_id!r} is not a get_execution_analytics "
            "result recorded in this run"
        )
    analytics = entry["payload"]["analytics"]
    fields = set(ExecutionAnalysis.model_fields) - {"evidence_ids", "session_date"}
    typed = {k: v for k, v in analytics.items() if k in fields}
    cited = list(dict.fromkeys([req.analytics_evidence_id, *req.evidence_ids]))
    typed["evidence_ids"] = cited
    snap = (entry.get("payload") or {}).get("snapshot_id")
    snaps = list(dict.fromkeys([*req.input_snapshot_ids, *([snap] if snap else [])]))
    return RecordDraft(
        typed_output_type="ExecutionAnalysis",
        typed_output=typed,
        summary=req.summary,
        cited_evidence=cited,
        limitations=req.limitations,
        input_snapshot_ids=snaps,
        valid_days=90,
        requested=RequestedScope(None, req.strategy_id, req.session_date),
    )


# ── experiments ──────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ExperimentProposal:
    """The arguments of create_experiment."""

    hypothesis: str
    observed_problem: str
    proposed_change: str
    expected_mechanism: str
    evaluation_metrics: list[str]
    acceptance_criteria: list[str]
    supporting_evidence: list[str]
    required_datasets: list[str]
    evaluation_periods: list[str]
    out_of_sample_methodology: str
    transaction_cost_assumptions: str
    baseline_strategy_id: str
    invalidation_conditions: list[str]
    devils_advocate: str
    challenge_evidence: list[str]
    pre_mortem: str
    prior_evidence: str
    variant: Any = None  # mcp_server.server.VariantInput


async def experiment_body(run: ActiveRun, p: ExperimentProposal) -> tuple[str, dict[str, Any]]:
    """(experiment id, POST /v1/experiments body) with provenance stamped from the run."""
    experiment_id = f"exp-{run.run_id[4:16]}-{uuid.uuid4().hex[:8]}"
    body = {
        "experiment_id": experiment_id,
        "hypothesis": p.hypothesis,
        "baseline_strategy_id": p.baseline_strategy_id,
        "baseline_strategy_version": "",
        "baseline_config_digest": "",
        "observed_problem": p.observed_problem,
        "supporting_evidence": p.supporting_evidence,
        "proposed_change": p.proposed_change,
        "expected_mechanism": p.expected_mechanism,
        "required_datasets": p.required_datasets,
        "evaluation_metrics": p.evaluation_metrics,
        "evaluation_periods": p.evaluation_periods,
        "transaction_cost_assumptions": p.transaction_cost_assumptions,
        "acceptance_criteria": p.acceptance_criteria,
        "out_of_sample_methodology": p.out_of_sample_methodology,
        "created_at": iso(now()),
        "model_id": run.model_id,
        "producer_run_id": run.run_id,
        "evidence": await rendered_evidence(run.run_id, p.supporting_evidence, now()),
        "invalidation_conditions": list(p.invalidation_conditions),
        # Incomplete challenges are sent as-is and rejected by the REST grounding check
        # with a message naming the missing part.
        "thesis_challenge": {
            "devils_advocate": p.devils_advocate,
            "challenge_evidence": list(p.challenge_evidence),
            "pre_mortem": p.pre_mortem,
            "prior_evidence": p.prior_evidence,
        },
    }
    if p.variant is not None:
        body["variant"] = p.variant.model_dump(exclude_none=True)
    return experiment_id, body


def queue_full_detail(status: int, res: Any) -> dict[str, Any] | None:
    """The 409 EXPERIMENT_QUEUE_FULL detail of a create response, else None."""
    detail: Any = res.get("detail") if isinstance(res, dict) else None
    if status == 409 and isinstance(detail, dict) and detail.get("error") == "EXPERIMENT_QUEUE_FULL":
        return detail
    return None


def is_duplicate(status: int, res: Any) -> bool:
    return status == 200 and isinstance(res, dict) and bool(res.get("duplicate"))


def guard_outcome(res: Any, queue_full: dict[str, Any] | None, variant: Any) -> dict[str, Any]:
    """The ledger record of a server-side guard outcome (queue full / duplicate): its
    evidence id is what report_no_op accepts (the agent cannot fabricate it)."""
    if queue_full is not None:
        return {
            "outcome": "queue_full",
            "queue": {"active": queue_full.get("active"), "max_queued": queue_full.get("max_queued"), "full": True},
        }
    return {
        "outcome": "duplicate",
        "existing_experiment_id": res.get("experiment_id"),
        "existing_status": res.get("status"),
        "verdict": res.get("verdict"),
        "replication_verdict": res.get("replication_verdict"),
        "overrides": (variant.overrides if variant else None),
    }


# ── experiment results ───────────────────────────────────────────────────────


@dataclass(frozen=True)
class ResultRequest:
    """The arguments of publish_experiment_result (metrics already resolved)."""

    experiment_id: str
    source_type: str
    sample_size: int
    acceptance_met: bool | None
    is_bar_modeled: bool
    out_of_sample: bool
    additional_limitations: list[str]
    evidence_ids: list[str]


def metric_refs(baseline: dict[str, Any], variant: dict[str, Any]) -> dict[str, Any]:
    named = {f"baseline_metrics.{k}": v for k, v in baseline.items()}
    return named | {f"variant_metrics.{k}": v for k, v in variant.items()}


def single_metrics(values: dict[str, Any], baseline: dict[str, Any], variant: dict[str, Any]) -> tuple[dict, dict]:
    """(baseline, variant) metric dicts; every reference must resolve to one number."""
    try:
        metrics = {n: as_numbers(n, v) for n, v in values.items()}
    except RefError as exc:
        raise AgentToolRefused(f"input reference refused: {exc}") from None
    bad = [n for n, v in metrics.items() if len(v) != 1]
    if bad:
        raise AgentToolRefused(f"metrics must resolve to a single number: {bad}")
    base = {k: metrics[f"baseline_metrics.{k}"][0] for k in baseline}
    var = {k: metrics[f"variant_metrics.{k}"][0] for k in variant}
    return base, var


def _given_limitations(limitations: list[str], inputs: list[dict[str, Any]]) -> list[str]:
    given = given_flags(inputs)
    if not given:
        return limitations
    return [
        *limitations,
        f"{len(given)} metric value(s) were agent-supplied literals (from=given), "
        "not read from a recorded evaluation: " + ", ".join(i["name"] for i in inputs if i["from"] == "given"),
    ]


def result_body(
    run: ActiveRun, req: ResultRequest, metrics: tuple[dict, dict], inputs: list[dict[str, Any]]
) -> tuple[str, dict[str, Any]]:
    """(result id, POST /v1/experiments/{id}/results body) with provenance from the run."""
    result_id = f"res-{run.run_id[4:16]}-{uuid.uuid4().hex[:8]}"
    base, variant = metrics
    return result_id, {
        "result_id": result_id,
        "experiment_id": req.experiment_id,
        "source_type": req.source_type,
        "baseline_metrics": base,
        "variant_metrics": variant,
        "inputs": inputs,
        "sample_size": req.sample_size,
        "acceptance_met": req.acceptance_met,
        "is_bar_modeled": req.is_bar_modeled,
        "out_of_sample": req.out_of_sample,
        "additional_limitations": _given_limitations(req.additional_limitations, inputs),
        "evidence_ids": list(req.evidence_ids),
        "model_id": run.model_id,
        "producer_run_id": run.run_id,
    }
