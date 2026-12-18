"""Extractor provenance API.

GET  /v1/extractors/tasks          — registered tasks with version + prompt_sha256 (read)
GET  /v1/extractors/runs           — audit log of extractor runs, filterable (read)
GET  /v1/extractors/runs/{run_id}  — one run including input and raw response (read)
POST /v1/extractors/runs           — record a run (write; used by the pipeline recorder)
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from alt_agi.api.auth import require_scope
from alt_agi.api.provenance import forbid_agent_principal
from alt_agi.extractors.store import ExtractorRunConflict, ExtractorRunRepo
from alt_agi.extractors.tasks import TASKS
from alt_agi.storage.duckdb_database import get_duck

router = APIRouter(prefix="/v1/extractors", tags=["extractors"])

_SHA_PATTERN = r"^[0-9a-f]{64}$"


class ExtractorRunIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(min_length=4, max_length=80, pattern=r"^[A-Za-z0-9_.:-]+$")
    task: str = Field(min_length=1, max_length=64)
    task_version: str = Field(min_length=1, max_length=32)
    prompt_sha256: str = Field(pattern=_SHA_PATTERN)
    model: str = Field(min_length=1, max_length=200)
    provider: str = Field(min_length=1, max_length=64)
    params: dict[str, Any] = Field(default_factory=dict)
    input_digest: str = Field(pattern=_SHA_PATTERN)
    input: dict[str, Any]
    raw_response: str | None = Field(default=None, max_length=65536)
    parsed: dict[str, Any] | None = None
    valid: bool
    error: str | None = Field(default=None, max_length=4000)
    latency_ms: int | None = Field(default=None, ge=0)
    intelligence_id: str | None = Field(default=None, max_length=200)


@router.get("/tasks")
async def list_tasks(_p=Depends(require_scope("read"))) -> dict:
    """Registered extractor tasks. Any prompt or schema edit changes prompt_sha256 and
    requires re-evaluation before the output may be promoted."""
    return {
        "tasks": [
            {"name": t.name, "version": t.version, "prompt_sha256": t.prompt_sha256, "output_schema": t.json_schema()}
            for t in TASKS.values()
        ]
    }


@router.post("/runs", status_code=201)
async def record_run(body: ExtractorRunIn, _p=Depends(require_scope("write"))) -> dict:
    forbid_agent_principal(_p, "extractor runs")
    row = body.model_dump()
    if body.valid and body.parsed is None:
        raise HTTPException(422, detail="valid runs must include parsed output")
    if not body.valid and not body.error:
        raise HTTPException(422, detail="invalid runs must include an error")
    try:
        result = await ExtractorRunRepo(get_duck()).insert(row)
    except ExtractorRunConflict as exc:
        raise HTTPException(409, detail=str(exc)) from exc
    return {"run_id": body.run_id, "created": result == "created"}


@router.get("/runs")
async def list_runs(
    task: str | None = Query(None),
    task_version: str | None = Query(None),
    prompt_sha256: str | None = Query(None),
    model: str | None = Query(None),
    provider: str | None = Query(None),
    valid: bool | None = Query(None),
    intelligence_id: str | None = Query(None),
    input_digest: str | None = Query(None),
    since: datetime | None = Query(None, description="created_at >= since (timezone-aware)"),
    until: datetime | None = Query(None, description="created_at < until (timezone-aware)"),
    include_payload: bool = Query(False, description="include input, params and raw_response"),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    _p=Depends(require_scope("read")),
) -> dict:
    for name, ts in (("since", since), ("until", until)):
        if ts is not None and ts.tzinfo is None:
            raise HTTPException(422, detail=f"{name} must be timezone-aware")
    items, total = await ExtractorRunRepo(get_duck()).list(
        task=task,
        task_version=task_version,
        prompt_sha256=prompt_sha256,
        model=model,
        provider=provider,
        valid=valid,
        intelligence_id=intelligence_id,
        input_digest=input_digest,
        since=since,
        until=until,
        include_payload=include_payload,
        limit=limit,
        offset=offset,
    )
    return {"items": items, "count": len(items), "total": total, "limit": limit, "offset": offset}


@router.get("/runs/{run_id}")
async def get_run(run_id: str, _p=Depends(require_scope("read"))) -> dict:
    row = await ExtractorRunRepo(get_duck()).get(run_id)
    if row is None:
        raise HTTPException(404, detail=f"extractor run {run_id!r} not found")
    return row
