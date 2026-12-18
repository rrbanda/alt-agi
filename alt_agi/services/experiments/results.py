"""POST /v1/experiments/{id}/results — free-form results from agents / researchers."""

from __future__ import annotations

import re
from typing import Any

from alt_agi.analytics.research import assess_limitations, compare_experiments
from alt_agi.contracts.core import SourceType
from alt_agi.contracts.errors import EnvironmentForbidden, NotFound, ValidationFailed
from alt_agi.services.experiments.common import metrics_errors, repo, result_visible
from alt_agi.services.experiments.create import check_experiment_provenance
from alt_agi.services.provenance import GroundingCheck

# Runner results are stored as <experiment_id>-primary / -replication / -forward-<date>; a
# client id with that suffix could squat another experiment's slot.
RESERVED_RESULT_SUFFIXES = ("-primary", "-replication")
_FORWARD_RESULT_ID = re.compile(r"-forward-\d{4}-\d{2}-\d{2}$")
_VALID_SOURCE_TYPES = {st.value for st in SourceType}


def _check_result_id(body: dict[str, Any]) -> Any:
    result_id = body.get("result_id")
    if not result_id:
        raise ValidationFailed(detail="result_id required")
    if str(result_id).endswith(RESERVED_RESULT_SUFFIXES) or _FORWARD_RESULT_ID.search(str(result_id)):
        raise ValidationFailed(
            detail="result ids ending in -primary / -replication / -forward-<date> are reserved for runner results",
        )
    return result_id


def _source_type_errors(source_type: str, principal: Any) -> list[str]:
    if source_type not in _VALID_SOURCE_TYPES:
        return [f"source_type must be one of {sorted(_VALID_SOURCE_TYPES)}, got {source_type!r}"]
    if not result_visible(principal, source_type):
        raise EnvironmentForbidden(
            detail={
                "error": "ENVIRONMENT_FORBIDDEN",
                "principal": getattr(principal, "name", None),
                "detail": f"{source_type} results are outside this principal's environments",
            },
        )
    return []


def _field_errors(experiment_id: str, body: dict[str, Any]) -> list[str]:
    errors = []
    if body.get("experiment_id") not in (None, experiment_id):
        errors.append(f"body experiment_id {body.get('experiment_id')!r} does not match path {experiment_id!r}")
    errors += metrics_errors("baseline_metrics", body.get("baseline_metrics", {}))
    errors += metrics_errors("variant_metrics", body.get("variant_metrics", {}))
    if body.get("acceptance_met") is not None and not isinstance(body.get("acceptance_met"), bool):
        errors.append("acceptance_met must be a boolean or null")
    if body.get("sample_size") is not None and (
        not isinstance(body.get("sample_size"), int) or body["sample_size"] < 0
    ):
        errors.append("sample_size must be a non-negative integer")
    return errors


def _result_document(experiment_id: str, result_id: Any, source_type: str, body: dict[str, Any]) -> dict[str, Any]:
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
    # Provenance travels with the result only when supplied (keeps existing digests stable).
    for key in ("model_id", "producer_run_id", "evidence_ids", "evidence", "inputs"):
        if body.get(key):
            result[key] = body[key]
    return result


async def add_experiment_result(
    experiment_id: str, body: dict[str, Any], principal: Any, grounding: GroundingCheck | None = None
) -> dict[str, Any]:
    results_repo = repo()
    if await results_repo.get_spec(experiment_id) is None:
        raise NotFound(detail=f"Experiment {experiment_id!r} not found")
    result_id = _check_result_id(body)
    source_type = body.get("source_type") or ""
    errors = _source_type_errors(source_type, principal)
    errors += _field_errors(experiment_id, body)
    errors += await check_experiment_provenance(getattr(principal, "name", None), body, "experiment_result", grounding)
    if errors:
        raise ValidationFailed(detail={"errors": errors})
    result = _result_document(experiment_id, result_id, source_type, body)
    row = {"result_id": result_id, "experiment_id": experiment_id, "source_type": source_type, "result": result}
    status = await results_repo.insert_result(row)  # ConflictError -> 409
    return {"created": status == "created", "result_id": result_id, "comparison": result["comparison"]}
