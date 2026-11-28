"""Experiment specification and result API."""
from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query

from alt_agi.api.auth import require_token
from alt_agi.storage.database import get_db
from alt_agi.storage.repositories import ExperimentRepo
from alt_agi.analytics.research import compare_experiments, assess_limitations

router = APIRouter(prefix="/v1/experiments", tags=["experiments"])


def _repo() -> ExperimentRepo:
    return ExperimentRepo(get_db())


@router.post("", status_code=201)
async def create_experiment(body: dict[str, Any], _auth=Depends(require_token)) -> dict:
    experiment_id = body.get("experiment_id")
    if not experiment_id:
        raise HTTPException(status_code=422, detail="experiment_id required")
    for f in ["hypothesis", "baseline_strategy_id", "created_at"]:
        if not body.get(f):
            raise HTTPException(status_code=422, detail=f"Missing required field: {f}")

    repo = _repo()
    row = {
        "experiment_id": experiment_id,
        "hypothesis": body["hypothesis"],
        "spec_json": json.dumps(body, default=str),
        "created_at": body["created_at"],
    }
    result = await repo.insert_spec(row)
    return {"created": result == "created", "experiment_id": experiment_id}


@router.post("/{experiment_id}/results", status_code=201)
async def add_experiment_result(
    experiment_id: str, body: dict[str, Any], _auth=Depends(require_token)
) -> dict:
    repo = _repo()
    spec = await repo.get_spec(experiment_id)
    if spec is None:
        raise HTTPException(status_code=404, detail=f"Experiment {experiment_id!r} not found")

    result_id = body.get("result_id")
    if not result_id:
        raise HTTPException(status_code=422, detail="result_id required")

    source_type = body.get("source_type", "")
    baseline_metrics = body.get("baseline_metrics", {})
    variant_metrics = body.get("variant_metrics", {})
    metrics_to_compare = body.get("metrics_to_compare", list(baseline_metrics.keys()))

    comparison = compare_experiments(baseline_metrics, variant_metrics, metrics_to_compare)

    limitations = assess_limitations(
        is_bar_modeled=body.get("is_bar_modeled", False),
        volume_approximated=body.get("volume_approximated", False),
        no_intraday_capital_reuse=body.get("no_intraday_capital_reuse", False),
        sample_size=body.get("sample_size"),
        out_of_sample=body.get("out_of_sample", True),
    )
    limitations += body.get("additional_limitations", [])

    result = {
        "result_id": result_id,
        "experiment_id": experiment_id,
        "source_type": source_type,
        "baseline_metrics": baseline_metrics,
        "variant_metrics": variant_metrics,
        "comparison": comparison,
        "limitations": limitations,
        "acceptance_met": body.get("acceptance_met"),
    }
    row = {
        "result_id": result_id,
        "experiment_id": experiment_id,
        "source_type": source_type,
        "result_json": json.dumps(result, default=str),
    }
    status = await repo.insert_result(row)
    return {"created": status == "created", "result_id": result_id, "comparison": comparison}


@router.get("")
async def list_experiments(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    _auth=Depends(require_token),
) -> dict:
    repo = _repo()
    rows = await repo.list_specs(limit=limit, offset=offset)
    return {"items": rows, "count": len(rows)}


@router.get("/{experiment_id}")
async def get_experiment(experiment_id: str, _auth=Depends(require_token)) -> dict:
    repo = _repo()
    spec = await repo.get_spec(experiment_id)
    if spec is None:
        raise HTTPException(status_code=404, detail=f"Experiment {experiment_id!r} not found")
    results = await repo.list_results(experiment_id)
    return {"spec": spec, "results": results}
