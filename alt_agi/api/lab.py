"""Strategy Lab API (spec 0017) — thin HTTP adapter over ``alt_agi.services.lab`` / ``lab_trials``.

* ``PUT /v1/lab/knowledge`` (experiment-runner) / ``GET`` (read): the knowledge catalog.
* ``GET /v1/lab/ideas`` / ``{id}`` (read); ``POST /v1/lab/ideas`` and ``PUT {id}`` (intake),
  ``POST {id}/research``, ``POST {id}/spec`` (owner-approved), ``POST {id}/reported``.
* ``GET /v1/lab/reports/pending`` (read): ideas whose state @quant has not reported yet.
* Runner: ``GET /v1/lab/specs``, ``POST /v1/lab/specs/{id}/issue|build``, ``POST /v1/lab/trials/claim``,
  ``POST /v1/lab/trials/{id}/results``.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse, Response

from alt_agi.api.auth import require_token
from alt_agi.services import lab, lab_trials

router = APIRouter(prefix="/v1/lab", tags=["lab"])


@router.put("/knowledge")
async def put_knowledge(body: dict[str, Any], principal=Depends(require_token)) -> JSONResponse:
    out = await lab.put_knowledge(body, principal)
    return JSONResponse(status_code=201 if out["created"] else 200, content=out)


@router.get("/knowledge")
async def get_knowledge(_auth=Depends(require_token)) -> dict:
    return await lab.get_knowledge()


@router.get("/ideas")
async def list_ideas(state: str | None = Query(default=None), limit: int = Query(default=50, ge=1, le=200),
                     _auth=Depends(require_token)) -> dict:
    return await lab.list_ideas(state, limit)


@router.get("/ideas/{idea_id}")
async def get_idea(idea_id: str, _auth=Depends(require_token)) -> dict:
    return await lab.get_idea(idea_id)


@router.post("/ideas", status_code=201)
async def create_idea(body: dict[str, Any], principal=Depends(require_token)) -> dict:
    return await lab.create_idea(body, principal)


@router.put("/ideas/{idea_id}")
async def refine_idea(idea_id: str, body: dict[str, Any], principal=Depends(require_token)) -> dict:
    return await lab.refine_idea(idea_id, body, principal)


@router.post("/ideas/{idea_id}/research")
async def publish_research(idea_id: str, body: dict[str, Any], principal=Depends(require_token)) -> dict:
    return await lab.publish_research(idea_id, body, principal)


@router.post("/ideas/{idea_id}/spec", status_code=201)
async def submit_spec(idea_id: str, body: dict[str, Any], principal=Depends(require_token)) -> dict:
    return await lab.submit_spec(idea_id, body, principal)


@router.post("/ideas/{idea_id}/reported")
async def mark_reported(idea_id: str, body: dict[str, Any], principal=Depends(require_token)) -> dict:
    return await lab.mark_reported(idea_id, body, principal)


@router.get("/reports/pending")
async def pending_reports(_auth=Depends(require_token)) -> dict:
    return await lab.pending_reports()


@router.get("/specs")
async def list_specs(principal=Depends(require_token)) -> dict:
    return await lab_trials.list_specs(principal)


@router.post("/specs/{spec_id}/issue")
async def set_issue(spec_id: str, body: dict[str, Any], principal=Depends(require_token)) -> dict:
    return await lab_trials.set_issue(spec_id, body, principal)


@router.post("/specs/{spec_id}/build")
async def register_build(spec_id: str, body: dict[str, Any], principal=Depends(require_token)) -> dict:
    return await lab_trials.register_build(spec_id, body, principal)


@router.post("/trials/claim", response_model=None)
async def claim(principal=Depends(require_token)) -> dict | Response:
    out = await lab_trials.claim(principal)
    return Response(status_code=204) if out is None else out


@router.post("/trials/{trial_id}/results")
async def post_result(trial_id: str, body: dict[str, Any], principal=Depends(require_token)) -> dict:
    return await lab_trials.post_result(trial_id, body, principal)
