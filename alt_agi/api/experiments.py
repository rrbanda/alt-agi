"""Experiment specification and result API — DuckDB backed."""
from __future__ import annotations

import math
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query

from alt_agi.api.auth import require_token
from alt_agi.api.provenance import grounding_errors, provenance_errors
from alt_agi.contracts.core import SourceType
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.duckdb_repositories import ConflictError, ExperimentRepo
from alt_agi.analytics.research import compare_experiments, assess_limitations

router = APIRouter(prefix="/v1/experiments", tags=["experiments"])


def _repo() -> ExperimentRepo:
    return ExperimentRepo(get_duck())


def _tz_aware_error(field: str, value: Any) -> str | None:
    if not isinstance(value, str):
        return f"{field} must be an ISO 8601 timestamp string"
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return f"{field} must be an ISO 8601 timestamp"
    if dt.tzinfo is None:
        return f"{field} must be timezone-aware"
    return None


def _metrics_errors(name: str, metrics: Any) -> list[str]:
    if not isinstance(metrics, dict):
        return [f"{name} must be an object"]
    errors = []
    for k, v in metrics.items():
        if isinstance(v, bool):
            continue
        if isinstance(v, (int, float)):
            if not math.isfinite(v):
                errors.append(f"{name}.{k} has non-finite value")
        elif isinstance(v, str):
            try:
                if not math.isfinite(float(v)):
                    errors.append(f"{name}.{k} has non-finite value")
            except ValueError:
                pass  # descriptive string metric
    return errors


@router.post("", status_code=201)
async def create_experiment(body: dict[str, Any], _auth=Depends(require_token)) -> dict:
    experiment_id = body.get("experiment_id")
    if not experiment_id:
        raise HTTPException(status_code=422, detail="experiment_id required")
    for f in ["hypothesis", "baseline_strategy_id", "created_at"]:
        if not body.get(f):
            raise HTTPException(status_code=422, detail=f"Missing required field: {f}")
    ts_error = _tz_aware_error("created_at", body["created_at"])
    if ts_error:
        raise HTTPException(status_code=422, detail=ts_error)
    prov = await provenance_errors(
        producer=getattr(_auth, "name", None), model_id=body.get("model_id"),
        producer_run_id=body.get("producer_run_id"),
    )
    if not prov:
        prov = await grounding_errors(
            producer=getattr(_auth, "name", None), producer_run_id=body.get("producer_run_id"),
            kind="experiment", body=body)
    if prov:
        raise HTTPException(status_code=422, detail={"errors": prov})

    repo = _repo()
    row = {
        "experiment_id": experiment_id,
        "hypothesis": body["hypothesis"],
        "spec": body,
        "created_at": body["created_at"],
    }
    try:
        result = await repo.insert_spec(row)
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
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

    errors: list[str] = []
    source_type = body.get("source_type") or ""
    valid_source_types = {st.value for st in SourceType}
    if source_type not in valid_source_types:
        errors.append(f"source_type must be one of {sorted(valid_source_types)}, got {source_type!r}")
    if body.get("experiment_id") not in (None, experiment_id):
        errors.append(
            f"body experiment_id {body.get('experiment_id')!r} does not match path {experiment_id!r}"
        )
    baseline_metrics = body.get("baseline_metrics", {})
    variant_metrics = body.get("variant_metrics", {})
    errors += _metrics_errors("baseline_metrics", baseline_metrics)
    errors += _metrics_errors("variant_metrics", variant_metrics)
    if body.get("acceptance_met") is not None and not isinstance(body.get("acceptance_met"), bool):
        errors.append("acceptance_met must be a boolean or null")
    if body.get("sample_size") is not None and (
        not isinstance(body.get("sample_size"), int) or body["sample_size"] < 0
    ):
        errors.append("sample_size must be a non-negative integer")
    prov = await provenance_errors(
        producer=getattr(_auth, "name", None), model_id=body.get("model_id"),
        producer_run_id=body.get("producer_run_id"),
    )
    errors += prov or await grounding_errors(
        producer=getattr(_auth, "name", None), producer_run_id=body.get("producer_run_id"),
        kind="experiment_result", body=body)
    if errors:
        raise HTTPException(status_code=422, detail={"errors": errors})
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
    # Provenance travels with the result only when supplied (keeps existing digests stable).
    for key in ("model_id", "producer_run_id", "evidence_ids", "evidence", "inputs"):
        if body.get(key):
            result[key] = body[key]
    row = {
        "result_id": result_id,
        "experiment_id": experiment_id,
        "source_type": source_type,
        "result": result,
    }
    try:
        status = await repo.insert_result(row)
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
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
