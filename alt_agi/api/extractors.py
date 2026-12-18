"""Extractor provenance API.

GET  /v1/extractors/tasks          — registered tasks with version + prompt_sha256 (read)
GET  /v1/extractors/runs           — audit log of extractor runs, filterable (read)
GET  /v1/extractors/runs/{run_id}  — one run including input and raw response (read)
POST /v1/extractors/runs           — record a run (write; used by the pipeline recorder)
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query
from alt_agi.contracts.errors import NotFound, ValidationFailed
from alt_agi.api.auth import require_scope
from alt_agi.services import extractor_runs
from alt_agi.services.extractor_runs import ExtractorRunIn
from alt_agi.storage.repos.extractor_runs import ExtractorRunFilter, ExtractorRunRepo
from alt_agi.extractors.tasks import TASKS
from alt_agi.storage.duckdb_database import get_duck

router = APIRouter(prefix="/v1/extractors", tags=["extractors"])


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
    return await extractor_runs.record_run(body, _p)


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
            raise ValidationFailed(detail=f"{name} must be timezone-aware")
    items, total = await ExtractorRunRepo(get_duck()).list(
        ExtractorRunFilter(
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
    )
    return {"items": items, "count": len(items), "total": total, "limit": limit, "offset": offset}


@router.get("/runs/{run_id}")
async def get_run(run_id: str, _p=Depends(require_scope("read"))) -> dict:
    row = await ExtractorRunRepo(get_duck()).get(run_id)
    if row is None:
        raise NotFound(detail=f"extractor run {run_id!r} not found")
    return row
