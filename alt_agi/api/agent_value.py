"""Agent value measurement API — findings review and the value report.

GET  /v1/agent/findings                     (read)  — filters: status, kind, window_days
GET  /v1/agent/findings/{finding_id}        (read)
POST /v1/agent/findings/{finding_id}/review (admin) — verdict + note (+ actioned_ref);
     admin scope, so every review is persisted in the admin audit log. The agent's own
     (write) principal can never grade its findings.
GET  /v1/agent/value?window_days=30         (read)  — does the agent tier earn its cost?
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, model_validator

from alt_agi.agent_tier.value import agent_value
from alt_agi.api.agent_runs import principal_environments
from alt_agi.api.auth import enforce_record_access, require_token
from alt_agi.storage.agent_findings import KINDS, STATUSES, AgentFindingsRepo
from alt_agi.storage.duckdb_database import get_duck

router = APIRouter(prefix="/v1/agent", tags=["agent"])


class FindingReview(BaseModel):
    verdict: Literal["confirmed", "rejected", "actioned", "duplicate"]
    note: str = Field(min_length=1, max_length=2000, description="Why — shown in the audit trail")
    actioned_ref: str | None = Field(
        default=None, max_length=200,
        description="What was done: commit SHA, PR URL/number or experiment id (required for actioned)")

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
        raise HTTPException(status_code=422, detail=f"status must be one of {list(STATUSES)}")
    if kind and kind not in KINDS:
        raise HTTPException(status_code=422, detail=f"kind must be one of {list(KINDS)}")
    since = datetime.now(timezone.utc) - timedelta(days=window_days) if window_days else None
    items = await AgentFindingsRepo(get_duck()).list(status=status, kind=kind, since=since, limit=limit,
                                                     environments=principal_environments(_auth),
                                                     environment=environment)
    return {"items": items, "count": len(items)}


@router.get("/findings/{finding_id}")
async def get_finding(finding_id: str, _auth=Depends(require_token)) -> dict:
    row = await AgentFindingsRepo(get_duck()).get(finding_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"finding {finding_id!r} not found")
    _enforce_finding(_auth, row)
    return row


def _enforce_finding(principal, row: dict) -> None:
    env = row.get("environment")
    enforce_record_access(principal, "PUBLIC_OBSERVATION" if env == "public" else None, env)


@router.post("/findings/{finding_id}/review")
async def review_finding(finding_id: str, body: FindingReview, principal=Depends(require_token)) -> dict:
    existing = await AgentFindingsRepo(get_duck()).get(finding_id)
    if existing is not None:
        _enforce_finding(principal, existing)
    row = await AgentFindingsRepo(get_duck()).review(
        finding_id, verdict=body.verdict, note=body.note.strip(),
        reviewer=getattr(principal, "name", "unknown"),
        actioned_ref=(body.actioned_ref or "").strip() or None)
    if row is None:
        raise HTTPException(status_code=404, detail=f"finding {finding_id!r} not found")
    return row


@router.get("/value")
async def value_report(
    window_days: int = Query(30, ge=1, le=365),
    environment: str | None = Query(None, description="paper | live — restrict the report to one environment"),
    _auth=Depends(require_token),
) -> dict:
    """Value report over the runs / findings / experiments the caller may see (token
    ``environments`` list honoured, like every other read)."""
    return await agent_value(window_days, environments=principal_environments(_auth),
                             environment=environment)
