"""Agent value measurement API — findings review and the value report.

GET  /v1/agent/findings                     (read)  — filters: status, kind, window_days
GET  /v1/agent/findings/{finding_id}        (read)
POST /v1/agent/findings/{finding_id}/review (admin) — verdict + note (+ actioned_ref);
     admin scope, so every review is persisted in the admin audit log. The agent's own
     (write) principal can never grade its findings.
GET  /v1/agent/value?window_days=30         (read)  — does the agent tier earn its cost?

Automatic escalation (agent_tier/escalation.py) — issue-filer principals or admin only:
GET  /v1/agent/findings/escalations         — eligible defects not yet filed (title/body/labels)
POST /v1/agent/findings/{id}/issue-filed    — record the GitHub issue (idempotent; audited)
POST /v1/agent/findings/{id}/issue-state    — sync open/closed + state_reason (audited)
"""

from __future__ import annotations

from datetime import datetime, timedelta, UTC
from typing import Literal

import logging

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field, model_validator

from alt_agi.contracts.core import SourceType
from alt_agi.contracts.errors import Conflict, Forbidden, NotFound, ValidationFailed
from alt_agi.agent_tier.value import agent_value
from alt_agi.api.agent_runs import principal_environments
from alt_agi.api.auth import enforce_record_access, require_token
from alt_agi.storage.agent_findings import KINDS, STATUSES, AgentFindingsRepo
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.ops_store import OpsRepo

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/agent", tags=["agent"])


class FindingReview(BaseModel):
    verdict: Literal["confirmed", "rejected", "actioned", "duplicate"]
    note: str = Field(min_length=1, max_length=2000, description="Why — shown in the audit trail")
    actioned_ref: str | None = Field(
        default=None,
        max_length=200,
        description="What was done: commit SHA, PR URL/number or experiment id (required for actioned)",
    )

    @model_validator(mode="after")
    def _actioned_needs_ref(self):
        if self.verdict == "actioned" and not (self.actioned_ref or "").strip():
            raise ValueError("verdict 'actioned' requires actioned_ref (commit, PR or experiment id)")
        return self


@router.get("/findings")
async def list_findings(
    status: str | None = Query(None, description=f"One of {', '.join(STATUSES)}"),
    kind: str | None = Query(None, description=f"One of {', '.join(KINDS)}"),
    window_days: int | None = Query(None, ge=1, le=3650, description="Only findings seen in the last N days"),
    environment: str | None = Query(None, description="paper | live | public — the finding's record environment"),
    limit: int = Query(100, ge=1, le=500),
    _auth=Depends(require_token),
) -> dict:
    """Findings visible to the caller: a token with an ``environments`` list sees only
    findings from records in those environments or public ones."""
    if status and status not in STATUSES:
        raise ValidationFailed(detail=f"status must be one of {list(STATUSES)}")
    if kind and kind not in KINDS:
        raise ValidationFailed(detail=f"kind must be one of {list(KINDS)}")
    since = datetime.now(UTC) - timedelta(days=window_days) if window_days else None
    items = await AgentFindingsRepo(get_duck()).list(
        status=status,
        kind=kind,
        since=since,
        limit=limit,
        environments=principal_environments(_auth),
        environment=environment,
    )
    return {"items": items, "count": len(items)}


class IssueFiled(BaseModel):
    issue_url: str = Field(max_length=300, pattern=r"^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/issues/\d+$")
    issue_number: int = Field(ge=1)

    @model_validator(mode="after")
    def _number_matches_url(self):
        if not self.issue_url.endswith(f"/issues/{self.issue_number}"):
            raise ValueError("issue_number does not match issue_url")
        return self


class IssueState(BaseModel):
    state: Literal["open", "closed"]
    state_reason: Literal["completed", "not_planned", "duplicate", "reopened"] | None = None
    # The issue whose state this is. When sent it must equal the stored issue_url (409
    # otherwise) — a filer syncing a different issue than the one recorded is rejected.
    issue_url: str | None = Field(default=None, max_length=300)


def _require_issue_filer(principal) -> None:
    """ISSUE_FILER_PRINCIPALS or admin; agent principals never (the agent must not
    escalate or grade its own findings)."""
    from alt_agi.services.provenance import is_agent_principal  # noqa: PLC0415
    from alt_agi.config.roles import Role, role_registry  # noqa: PLC0415

    name = getattr(principal, "name", None)
    if is_agent_principal(name):
        raise Forbidden(
            detail={"code": "AGENT_WRITE_FORBIDDEN", "message": "agent principals cannot escalate findings"},
        )
    is_admin = bool(getattr(principal, "has", None)) and principal.has("admin")
    if not is_admin and name not in role_registry().names(Role.ISSUE_FILER):
        raise Forbidden(
            detail={
                "code": "ISSUE_FILER_REQUIRED",
                "message": "only ALT_AGI_ISSUE_FILER_PRINCIPALS or admin may read escalations / record issues",
            },
        )


async def _audit(request: Request, principal, params: dict, status_code: int) -> None:
    try:
        await OpsRepo(get_duck()).append_admin_audit(
            actor=getattr(principal, "name", "unknown"),
            authenticated=bool(getattr(principal, "authenticated", False)),
            method=request.method,
            path=request.url.path,
            params=params,
            status_code=status_code,
            outcome="ALLOWED" if status_code < 400 else "ERROR",
            request_id=getattr(request.state, "request_id", None),
            client_ip=request.client.host if request.client else None,
        )
    except Exception as exc:  # never let auditing break the response
        logger.error("issue-filer audit write failed path=%s: %s", request.url.path, exc)


@router.get("/findings/escalations")
async def list_escalations(limit: int = Query(20, ge=1, le=100), principal=Depends(require_token)) -> dict:
    """Defects eligible for automatic escalation that have no issue yet, with the issue
    title / body / labels rendered from server-side evidence (agent_tier/escalation.py).

    Hard caps, applied here whatever ``limit`` asks for: at most
    ``ALT_AGI_AGENT_MAX_ESCALATIONS_PER_DAY`` issues per ET day (issues already recorded
    today count), blocker-first then oldest, and one per (record_id, check) per ET day.
    The filer must file only the returned items."""
    from alt_agi.agent_tier.escalation import et_day_bounds, render_issue, select_escalations  # noqa: PLC0415
    from alt_agi.config import settings  # noqa: PLC0415

    _require_issue_filer(principal)
    severities = settings.auto_escalate_severities
    repo = AgentFindingsRepo(get_duck())
    rows = await repo.escalation_candidates(
        severities,
        environments=principal_environments(principal),
        escalate_environments=settings.auto_escalate_environments,
    )
    day, start, end = et_day_bounds()
    filed_today = await repo.issues_filed_between(start, end)
    chosen, caps = select_escalations(
        rows, filed_today, max_per_day=settings.AGENT_MAX_ESCALATIONS_PER_DAY, limit=limit
    )
    items = [await render_issue(r) for r in chosen]
    return {
        "enabled": bool(severities),
        "severities": list(severities),
        "environments": sorted(settings.auto_escalate_environments),
        "max_per_day": settings.AGENT_MAX_ESCALATIONS_PER_DAY,
        "day_et": day.isoformat(),
        **caps,
        "items": items,
        "count": len(items),
    }


async def _finding_for_filer(finding_id: str, principal) -> dict:
    _require_issue_filer(principal)
    row = await AgentFindingsRepo(get_duck()).get(finding_id)
    if row is None:
        raise NotFound(detail=f"finding {finding_id!r} not found")
    _enforce_finding(principal, row)
    return row


@router.post("/findings/{finding_id}/issue-filed")
async def issue_filed(finding_id: str, body: IssueFiled, request: Request, principal=Depends(require_token)) -> dict:
    """Record the GitHub issue filed for a defect finding (idempotent: a second call
    returns the stored issue with ``created: false``; a different issue → 409)."""
    row = await _finding_for_filer(finding_id, principal)
    if row.get("kind") != "defect":
        raise ValidationFailed(detail="only defect findings are escalated to issues")
    repo = AgentFindingsRepo(get_duck())
    existing = await repo.get_issue(finding_id)
    if existing is not None and existing["issue_url"] != body.issue_url:
        await _audit(request, principal, {"finding_id": finding_id, **body.model_dump()}, 409)
        raise Conflict(detail={"message": "a different issue is already recorded", "issue": existing})
    issue, created = await repo.record_issue(
        finding_id,
        issue_url=body.issue_url,
        issue_number=body.issue_number,
        filed_by=getattr(principal, "name", "unknown"),
    )
    await _audit(request, principal, {"finding_id": finding_id, **body.model_dump(), "created": created}, 200)
    return {"created": created, "issue": issue, "finding": await repo.get(finding_id)}


@router.post("/findings/{finding_id}/issue-state")
async def issue_state(finding_id: str, body: IssueState, request: Request, principal=Depends(require_token)) -> dict:
    """Sync the issue's state. closed+completed → finding confirmed; closed+not_planned /
    duplicate → rejected; reopened → escalated again."""
    await _finding_for_filer(finding_id, principal)
    repo = AgentFindingsRepo(get_duck())
    if body.issue_url is not None:
        stored = await repo.get_issue(finding_id)
        if stored is not None and stored["issue_url"] != body.issue_url:
            await _audit(request, principal, {"finding_id": finding_id, **body.model_dump()}, 409)
            raise Conflict(detail={"message": "issue_url does not match the recorded issue", "issue": stored})
    issue = await repo.apply_issue_state(
        finding_id, state=body.state, state_reason=body.state_reason, updated_by=getattr(principal, "name", "unknown")
    )
    if issue is None:
        await _audit(request, principal, {"finding_id": finding_id, **body.model_dump()}, 404)
        raise NotFound(detail=f"no issue recorded for finding {finding_id!r}")
    await _audit(request, principal, {"finding_id": finding_id, **body.model_dump()}, 200)
    return {"issue": issue, "finding": await AgentFindingsRepo(get_duck()).get(finding_id)}


@router.get("/findings/{finding_id}")
async def get_finding(finding_id: str, _auth=Depends(require_token)) -> dict:
    row = await AgentFindingsRepo(get_duck()).get(finding_id)
    if row is None:
        raise NotFound(detail=f"finding {finding_id!r} not found")
    _enforce_finding(_auth, row)
    row["issue"] = await AgentFindingsRepo(get_duck()).get_issue(finding_id)
    return row


def _enforce_finding(principal, row: dict) -> None:
    env = row.get("environment")
    enforce_record_access(principal, SourceType.PUBLIC_OBSERVATION.value if env == "public" else None, env)


@router.post("/findings/{finding_id}/review")
async def review_finding(finding_id: str, body: FindingReview, principal=Depends(require_token)) -> dict:
    existing = await AgentFindingsRepo(get_duck()).get(finding_id)
    if existing is not None:
        _enforce_finding(principal, existing)
    row = await AgentFindingsRepo(get_duck()).review(
        finding_id,
        verdict=body.verdict,
        note=body.note.strip(),
        reviewer=getattr(principal, "name", "unknown"),
        actioned_ref=(body.actioned_ref or "").strip() or None,
    )
    if row is None:
        raise NotFound(detail=f"finding {finding_id!r} not found")
    return row


@router.get("/value")
async def value_report(
    window_days: int = Query(30, ge=1, le=365),
    environment: str | None = Query(None, description="paper | live — restrict the report to one environment"),
    _auth=Depends(require_token),
) -> dict:
    """Value report over the runs / findings / experiments the caller may see (token
    ``environments`` list honoured, like every other read)."""
    from alt_agi.agent_tier.value import value_verdict  # noqa: PLC0415

    envs = principal_environments(_auth)
    report = await agent_value(window_days, environments=envs, environment=environment)
    try:
        report["verdict"] = await value_verdict(environments=envs, environment=environment)
    except ValueError as exc:  # misconfigured AGENT_VALUE_START_DATE
        report["verdict"] = {"verdict": None, "error": str(exc)}
    return report


@router.get("/evals")
async def agent_evals(
    window_days: int = Query(30, ge=1, le=365),
    skill: str | None = Query(None, max_length=64),
    include_real: bool = Query(True, description="Also group the real (scheduled / harness / on-demand) runs"),
    _auth=Depends(require_token),
) -> dict:
    """Agent evaluation scorecard: finished runs grouped by skill, trigger, label and the
    reviewed skill's sha256 — verified rate, no-ops, average tokens and tool failures per run.
    Evaluation replays are POST /v1/agent/runs with ``args.eval=true`` (+ ``label``,
    ``session_date`` of a past session): their records are SHADOW_SIMULATION (no findings, not
    in the value report)."""
    from alt_agi.storage.repos.agent_value import eval_scorecard  # noqa: PLC0415

    since = datetime.now(UTC) - timedelta(days=window_days)
    groups = await eval_scorecard(get_duck(), since, skill=skill, include_real=include_real)
    return {"window_days": window_days, "groups": groups, "count": len(groups)}
