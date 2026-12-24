"""Strategy Lab (spec 0017): the knowledge catalog, ideas, research and approved specs.

Who writes what (every rule is enforced here; the REST and MCP layers only forward):

- ``PUT /v1/lab/knowledge``: experiment-runner principals only. A version is immutable: the same
  version re-published is a no-op, different content under a known version is 409.
- Ideas: a chat principal inside its ``strategy-intake`` run (or a person/admin over REST). Research:
  a public principal inside its ``strategy-research`` run, on a RESEARCHING idea. Reports:
  ``strategy-report`` runs.
- A StrategySpec is stored only once approved: ``lab_submit_spec`` sits on Hermes' untrusted chat
  server, so the call itself runs only after the owner approves it in the thread. Approval freezes the
  spec (digest, time) and counts one trial before any code exists.
"""

from __future__ import annotations

import secrets
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ValidationError

from alt_agi.config import settings
from alt_agi.contracts.errors import Conflict, Forbidden, NotFound, ValidationFailed
from alt_agi.contracts.lab import (
    IdeaState,
    LabIdea,
    LabKnowledge,
    LabResearchReport,
    StrategyReport,
    can_move,
)
from alt_agi.contracts.strategy_spec import StrategySpec, relaxed_overrides
from alt_agi.ops import lab_bridge
from alt_agi.services.agent_runs import current_run, is_chat_principal
from alt_agi.services.experiments.common import require_runner
from alt_agi.services.provenance import is_agent_principal
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.repos.lab import LabRepo, NewIdea, NewSpec

INTAKE_SKILL = "strategy-intake"
RESEARCH_SKILL = "strategy-research"
SPEC_SKILL = "strategy-spec"
REPORT_SKILL = "strategy-report"
REPORTABLE = (IdeaState.FEEDBACK, IdeaState.APPROVED, IdeaState.BUILDING, IdeaState.PASSED, IdeaState.FAILED)


def _now() -> datetime:
    return datetime.now(UTC)


def _repo() -> LabRepo:
    return LabRepo(get_duck())


def _name(principal: Any) -> str:
    return str(getattr(principal, "name", "") or "")


def parse(model: type[BaseModel], body: Any) -> Any:
    try:
        return model.model_validate(body)
    except ValidationError as exc:
        raise ValidationFailed(detail={"errors": exc.errors(include_url=False, include_context=False)}) from None


def _agent_run_for(principal: Any, skill: str) -> str | None:
    """The run an agent's lab write is attributed to: its active run of ``skill`` (else 403). People and
    admins write over REST without a run."""
    name = _name(principal)
    if not is_agent_principal(name):
        return None
    run = current_run(name)
    if run is None or run.skill != skill:
        raise Forbidden(
            detail={
                "error": "AGENT_WRITE_FORBIDDEN",
                "detail": f"an agent writes this only inside its active {skill} run",
            }
        )
    return run.run_id


# ── knowledge ─────────────────────────────────────────────────────────────────


async def put_knowledge(body: dict[str, Any], principal: Any) -> dict[str, Any]:
    name = require_runner(principal)
    catalog = parse(LabKnowledge, body)
    doc = catalog.model_dump(mode="json", by_alias=True)
    repo = _repo()
    existing = await repo.knowledge(catalog.version)
    if existing is not None:
        if existing != doc:
            raise Conflict(
                detail={
                    "error": "KNOWLEDGE_VERSION_IMMUTABLE",
                    "detail": f"version {catalog.version} is already published with other content",
                }
            )
        return {"created": False, "version": catalog.version}
    await repo.put_knowledge(catalog.version, doc, name, _now())
    return {"created": True, "version": catalog.version}


async def get_knowledge() -> dict[str, Any]:
    latest = await _repo().latest_knowledge()
    if latest is None:
        return {"catalog": None, "detail": "no lab knowledge published yet"}
    return {**latest, "global_trials": await global_trials(latest)}


async def global_trials(latest: dict[str, Any] | None = None) -> dict[str, Any]:
    """Every recorded trial (the catalog's alt-data count) plus every approved spec alt-data has not recorded
    yet (approved = pre-registered = counted, before any code exists). The catalog lists the lab specs its
    records already include (``global_trials.recorded_lab_specs``), so a newer catalog never lowers the count."""
    latest = latest if latest is not None else await _repo().latest_knowledge()
    counts = ((latest or {}).get("catalog") or {}).get("global_trials") or {}
    base = int(counts.get("n_trials", 0))
    recorded = set(counts.get("recorded_lab_specs") or [])
    pending = sum(1 for s in await _repo().specs(limit=10_000) if s["spec_id"] not in recorded)
    return {"n_trials": base + pending, "recorded": base, "approved_not_recorded": pending}


# ── ideas ─────────────────────────────────────────────────────────────────────


async def create_idea(body: dict[str, Any], principal: Any) -> dict[str, Any]:
    """A new idea from the thread, straight into RESEARCHING (the intake is the research request)."""
    run_id = _agent_run_for(principal, INTAKE_SKILL)
    idea = parse(LabIdea, body)
    idea_id = "idea_" + secrets.token_hex(8)
    now = _now()
    repo = _repo()
    await repo.insert_idea(
        NewIdea(idea_id, IdeaState.DRAFT.value, idea.title, idea.model_dump(mode="json"), _name(principal), run_id, now)
    )
    await repo.move_idea(idea_id, IdeaState.DRAFT.value, IdeaState.RESEARCHING.value, now)
    out = await get_idea(idea_id)
    _run_now("research", out)
    return out


async def refine_idea(idea_id: str, body: dict[str, Any], principal: Any) -> dict[str, Any]:
    """The owner refined the idea after feedback: new intake, back to RESEARCHING."""
    run_id = _agent_run_for(principal, INTAKE_SKILL)
    idea = parse(LabIdea, body)
    row = await _idea(idea_id)
    await move(idea_id, IdeaState(row["state"]), IdeaState.RESEARCHING)
    await _repo().update_idea(idea_id, idea.model_dump(mode="json"), run_id, _now())
    out = await get_idea(idea_id)
    _run_now("research", out)
    return out


def _run_now(kind: str, idea: dict[str, Any]) -> None:
    """Spec 0020: start the research / report for this idea's new state now (fire-and-forget)."""
    key = f"{idea['state']}@{idea['updated_at']}"
    if kind == "research":
        lab_bridge.research(idea["idea_id"], key)
    elif idea["state"] in {s.value for s in REPORTABLE}:  # e.g. TESTING (holdout queued) has nothing to report
        lab_bridge.report(idea["idea_id"], key)


async def _idea(idea_id: str) -> dict[str, Any]:
    row = await _repo().idea(idea_id)
    if row is None:
        raise NotFound(detail=f"no lab idea {idea_id!r}")
    return row


async def move(idea_id: str, old: IdeaState, new: IdeaState) -> None:
    if not can_move(old, new):
        raise Conflict(detail={"error": "IDEA_STATE", "detail": f"{idea_id}: {old.value} → {new.value} is not allowed"})
    if not await _repo().move_idea(idea_id, old.value, new.value, _now()):
        raise Conflict(detail={"error": "IDEA_STATE_STALE", "detail": f"{idea_id} is no longer {old.value}"})


async def get_idea(idea_id: str) -> dict[str, Any]:
    row = await _idea(idea_id)
    spec = await _repo().spec_for_idea(idea_id)
    trials = await _repo().trials_for_spec(spec["spec_id"]) if spec else []
    return {**row, "spec": spec, "trials": trials}


async def list_ideas(state: str | None = None, limit: int = 50) -> dict[str, Any]:
    if state is not None and state not in IdeaState.__members__:
        raise ValidationFailed(detail=f"unknown state {state!r}")
    return {"ideas": await _repo().ideas(state, min(max(limit, 1), 200))}


# ── research ──────────────────────────────────────────────────────────────────


async def publish_research(idea_id: str, body: dict[str, Any], principal: Any) -> dict[str, Any]:
    """@analyst's report on a RESEARCHING idea; cites the published catalog version it used. Public principals
    only: research never sees account data."""
    if is_agent_principal(_name(principal)) and _name(principal) not in settings.agent_public_principals:
        raise Forbidden(
            detail={"error": "PUBLIC_PRINCIPAL_ONLY", "detail": "Strategy Lab research runs on a public-only principal"}
        )
    run_id = _agent_run_for(principal, RESEARCH_SKILL)
    report = parse(LabResearchReport, {**body, "idea_id": idea_id})
    latest = await _repo().latest_knowledge()
    if (
        latest is None
        or latest["version"] != report.knowledge_version
        or report.cost.knowledge_version != latest["version"]
    ):
        raise ValidationFailed(
            detail={
                "error": "KNOWLEDGE_VERSION",
                "detail": "cite the current lab knowledge version (get_lab_knowledge)",
            }
        )
    _check_cost(report, latest["catalog"])
    _check_findings(report, latest["catalog"])
    row = await _idea(idea_id)
    old = IdeaState(row["state"])
    if not can_move(old, IdeaState.FEEDBACK):
        raise Conflict(detail={"error": "IDEA_STATE", "detail": f"{idea_id} is {old.value}, not RESEARCHING"})
    if not await _repo().move_with_research(idea_id, old.value, report.model_dump(mode="json"), run_id, _now()):
        raise Conflict(detail={"error": "IDEA_STATE_STALE", "detail": f"{idea_id} is no longer {old.value}"})
    out = await get_idea(idea_id)
    _run_now("report", out)
    return out


def _check_cost(report: LabResearchReport, catalog: dict[str, Any]) -> None:
    """The cost line must use the published cost model, never a number from a prompt."""
    charged = (catalog.get("cost_model") or {}).get("charged_by_trials") or {}
    allowed = {float(v.get("stock_side_bps", -1)) for v in charged.values() if isinstance(v, dict)}
    allowed |= {float(v.get("cash_side_bps", -1)) for v in charged.values() if isinstance(v, dict)}
    c = report.cost
    if c.cost_bps_per_side not in allowed:
        raise ValidationFailed(
            detail={
                "error": "COST_MODEL",
                "detail": f"cost_bps_per_side must come from the published cost model {sorted(allowed)}",
            }
        )
    expected = c.turnover_per_year * c.cost_bps_per_side / 100.0
    if abs(expected - c.annual_cost_pct) > max(0.05, expected * 0.02):
        raise ValidationFailed(
            detail={
                "error": "COST_ARITHMETIC",
                "detail": f"annual_cost_pct must be turnover x bps/100 = {expected:.2f}",
            }
        )


def _check_findings(report: LabResearchReport, catalog: dict[str, Any]) -> None:
    known = {f.get("id"): f for f in catalog.get("findings") or []}
    for m in report.record_matches:
        f = known.get(m.finding_id)
        if f is None:
            raise ValidationFailed(detail=f"{m.finding_id} is not in the published findings")
        listed = set(f.get("do_not_retry") or [])
        if any(d not in listed for d in m.do_not_retry):
            raise ValidationFailed(detail=f"{m.finding_id}: quote its do_not_retry entries exactly")


# ── specs ─────────────────────────────────────────────────────────────────────


async def submit_spec(idea_id: str, body: dict[str, Any], principal: Any) -> dict[str, Any]:
    """Store an APPROVED StrategySpec. From an agent: only the chat principal inside its strategy-spec run,
    on Hermes' untrusted server (the owner approved this exact call in the thread)."""
    name = _name(principal)
    if is_agent_principal(name) and not is_chat_principal(name):
        raise Forbidden(
            detail={
                "error": "OWNER_APPROVAL_REQUIRED",
                "detail": "a spec is approved only through the owner's chat approval",
            }
        )
    run_id = _agent_run_for(principal, SPEC_SKILL)
    spec = parse(StrategySpec, body)
    if spec.source.idea_id != idea_id:
        raise ValidationFailed(detail="spec.source.idea_id must be this idea")
    if relaxed_overrides(spec):
        raise ValidationFailed(detail=f"overrides relax the template: {relaxed_overrides(spec)}")
    row = await _idea(idea_id)
    if await _repo().spec_for_idea(idea_id) is not None:
        raise Conflict(detail={"error": "SPEC_FROZEN", "detail": "this idea's spec is approved and immutable"})
    state = IdeaState(row["state"])
    if state == IdeaState.FEEDBACK:
        await move(idea_id, state, IdeaState.SPEC_READY)
        state = IdeaState.SPEC_READY
    if not can_move(state, IdeaState.APPROVED):
        raise Conflict(detail={"error": "IDEA_STATE", "detail": f"{idea_id} is {state.value}: nothing to approve"})
    spec_id = "spec_" + secrets.token_hex(8)
    new = NewSpec(spec_id, idea_id, spec.digest(), spec.document(), name, run_id, _now())
    if not await _repo().approve(new, state.value, IdeaState.APPROVED.value):
        raise Conflict(detail={"error": "IDEA_STATE_STALE", "detail": f"{idea_id} is no longer {state.value}"})
    out = await get_idea(idea_id)
    _run_now("report", out)
    return out


# ── reports ───────────────────────────────────────────────────────────────────


async def pending_reports() -> dict[str, Any]:
    rows = await _repo().unreported(tuple(s.value for s in REPORTABLE))
    return {"ideas": rows}


async def records_for_run(run_id: str) -> list[str]:
    return await _repo().records_for_run(run_id)


async def mark_reported(idea_id: str, body: dict[str, Any], principal: Any) -> dict[str, Any]:
    run_id = _agent_run_for(principal, REPORT_SKILL)
    report = parse(StrategyReport, {**body, "idea_id": idea_id})
    row = await _idea(idea_id)
    if report.state.value != row["state"]:
        raise Conflict(detail={"error": "IDEA_STATE_STALE", "detail": f"{idea_id} is {row['state']} now"})
    await _repo().set_reported(idea_id, row["state"], run_id)
    return {"idea_id": idea_id, "reported_state": row["state"], "summary": report.summary}
