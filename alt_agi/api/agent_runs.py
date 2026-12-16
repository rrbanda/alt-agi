"""Agent-tier run ledger and on-demand trigger.

GET  /v1/agent/runs          (read)  — recent runs with status / verification
GET  /v1/agent/runs/{run_id} (read)
POST /v1/agent/runs          (admin) — run one named agent skill now with JSON args.
     Admin, not write: it spends LLM budget and drives an agent that holds a write
     token, and the agent's own (write) principal must not be able to spawn runs.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from alt_agi.agent_tier import service
from alt_agi.api.auth import require_token
from alt_agi.storage.agent_runs import AgentRunRepo
from alt_agi.storage.duckdb_database import get_duck

router = APIRouter(prefix="/v1/agent", tags=["agent"])


class AgentRunRequest(BaseModel):
    skill: str = Field(description="Agent skill name (skills/<name>/SKILL.md)")
    args: dict[str, Any] = Field(default_factory=dict, description="Skill arguments (JSON data)")
    session_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")


@router.get("/runs")
async def list_agent_runs(
    skill: str | None = Query(None),
    status: str | None = Query(None),
    session_date: str | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
    _auth=Depends(require_token),
) -> dict:
    items = await AgentRunRepo(get_duck()).list(skill=skill, status=status,
                                                session_date=session_date, limit=limit)
    active = service.current_run()
    return {"items": items, "count": len(items),
            "active_run_id": active.run_id if active else None,
            "allowed_skills": sorted(service.AGENT_SKILLS)}


@router.get("/runs/{run_id}")
async def get_agent_run(run_id: str, _auth=Depends(require_token)) -> dict:
    row = await AgentRunRepo(get_duck()).get(run_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"agent run {run_id!r} not found")
    return row


@router.post("/runs", status_code=202)
async def trigger_agent_run(body: AgentRunRequest, principal=Depends(require_token)) -> dict:
    args = dict(body.args)
    if body.session_date:
        args.setdefault("session_date", body.session_date)
    try:
        run_id = await service.start_run(
            body.skill, args, trigger="on_demand",
            requested_by=getattr(principal, "name", "unknown"),
            session_date=body.session_date or args.get("session_date"),
        )
    except service.AgentTierDisabled as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None
    except service.UnknownSkill as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except service.AgentBusy as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    return {"run_id": run_id, "status": "queued",
            "message": "Agent run started — poll GET /v1/agent/runs/{run_id}"}
