"""POST /v1/experiments — validate a proposal, stamp its lifecycle, enqueue or dedupe.

A ``variant`` (1-3 catalog overrides) is validated against the current catalog: runnable
→ QUEUED with a server-stamped, immutable evaluation plan; otherwise NOT_RUNNABLE with
reasons (still stored). Identical variants are deduped; agent principals are capped
(queue size, proposals per run).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any, cast

from alt_agi.analytics.experiment_eval import build_evaluation_plan, validate_variant, variant_digest
from alt_agi.config import settings
from alt_agi.contracts.errors import Conflict, ValidationFailed
from alt_agi.contracts.experiments import EvaluationPlan, ExperimentVariant
from alt_agi.services.experiments.common import (
    EXPERIMENT_ID_RE,
    SERVER_FIELDS,
    loop,
    parse_model,
    thresholds,
    tz_aware_error,
)
from alt_agi.services.agent_runs import COPILOT_SKILL, OPERATOR_COPILOT_SKILL, active_run_by_id
from alt_agi.services.provenance import GroundingCheck, grounding_errors, is_agent_principal, provenance_errors
from alt_agi.storage.experiment_loop import CatalogChanged, QueueFull, RunLimit


@dataclass(frozen=True)
class CreateOutcome:
    """``duplicate`` → an identical variant already exists (the router answers 200, else 201)."""

    body: dict[str, Any]
    duplicate: bool = False


def check_proposal(body: dict[str, Any]) -> str:
    """The experiment id; 422 for a missing / unsafe id, missing fields, a naive
    created_at or any server-assigned field."""
    experiment_id = body.get("experiment_id")
    if not experiment_id:
        raise ValidationFailed(detail="experiment_id required")
    if not isinstance(experiment_id, str) or not EXPERIMENT_ID_RE.fullmatch(experiment_id):
        raise ValidationFailed(detail="experiment_id must be 1-200 characters of letters, digits, '.', '_', ':' or '-'")
    for f in ["hypothesis", "baseline_strategy_id", "created_at"]:
        if not body.get(f):
            raise ValidationFailed(detail=f"Missing required field: {f}")
    ts_error = tz_aware_error("created_at", body["created_at"])
    if ts_error:
        raise ValidationFailed(detail=ts_error)
    server_set = [f for f in SERVER_FIELDS if f in body]
    if body.get("status") not in (None, "PROPOSED"):
        server_set.append("status")
    if server_set:
        raise ValidationFailed(
            detail={"errors": [f"{f} is server-assigned and may not be supplied" for f in server_set]}
        )
    return experiment_id


async def check_experiment_provenance(
    producer: str | None, body: dict[str, Any], kind: str, grounding: GroundingCheck | None = None
) -> list[str]:
    """Provenance rules, then (only when those pass) evidence grounding (``grounding`` is
    the agent tier's ledger check, injected by the interface)."""
    prov = await provenance_errors(
        producer=producer, model_id=body.get("model_id"), producer_run_id=body.get("producer_run_id")
    )
    return prov or await grounding_errors(
        producer=producer, producer_run_id=body.get("producer_run_id"), kind=kind, body=body, check=grounding
    )


def parameter_family(variant: dict[str, Any] | None) -> tuple[str, ...]:
    from alt_agi.analytics.experiment_variants import changed_params  # noqa: PLC0415

    return tuple(sorted(changed_params(variant)))


def _replicated(exp: dict[str, Any]) -> bool:
    """The experiment ran (or is queued to run) its replication: only then is its window spent (spec 0021)."""
    return bool(exp.get("replication_result_id") or exp.get("replication_verdict")) or exp.get("phase") == "replication"


_PAGE = 1000


async def used_replication_windows(family: tuple[str, ...]) -> tuple[tuple[str, str], ...]:
    """(start, end) of the replication windows this parameter family already spent."""
    used = []
    offset = 0
    while True:
        page = await loop().list(limit=_PAGE, offset=offset)
        for exp in page:
            plan = exp.get("evaluation_plan") or {}
            rep = plan.get("replication") if isinstance(plan, dict) else None
            if rep and _replicated(exp) and parameter_family(exp.get("variant")) == family:
                used.append((str(rep.get("start"))[:10], str(rep.get("end"))[:10]))
        if len(page) < _PAGE:
            return tuple(used)
        offset += _PAGE


def _plan_for(catalog: dict[str, Any], used: tuple[tuple[str, str], ...] = ()) -> dict[str, Any] | None:
    window = catalog["data_window"]
    return build_evaluation_plan(
        catalog_version=catalog["catalog_version"],
        data_start=date.fromisoformat(window["start"]),
        data_end=date.fromisoformat(window["end"]),
        window_years=settings.EXPERIMENT_WINDOW_YEARS,
        split_fraction=settings.EXPERIMENT_SPLIT_FRACTION,
        min_replication_days=settings.EXPERIMENT_MIN_REPLICATION_DAYS,
        thresholds=thresholds(),
        used_replication_windows=used,
    )


async def lifecycle_for(body: dict[str, Any], producer: str | None) -> dict[str, Any]:
    raw_variant = body.get("variant")
    variant = parse_model(ExperimentVariant, raw_variant).model_dump() if raw_variant is not None else None
    latest = await loop().latest_catalog()
    catalog = latest["catalog"] if latest else None
    normalized, reasons = validate_variant(variant, catalog)
    lifecycle: dict[str, Any] = {
        "created_by": producer,
        "producer_run_id": (body.get("producer_run_id") or "").strip() or None,
    }
    plan = None
    if normalized is not None:
        used = await used_replication_windows(parameter_family(normalized))
        plan = _plan_for(cast(dict[str, Any], catalog), used)  # normalized is None whenever catalog is None
        if plan is None:
            reasons = ["catalog data_window has fewer than 2 trading days — nothing to backtest"]
    if normalized is not None and plan is not None:
        lifecycle.update(
            status="QUEUED",
            phase="primary",
            status_reasons=[],
            variant=normalized,
            variant_digest=variant_digest(normalized, cast(dict[str, Any], catalog)),
            catalog_version=normalized["catalog_version"],
            evaluation_plan=EvaluationPlan.model_validate(plan).model_dump(mode="json"),
        )
    else:
        lifecycle.update(
            status="NOT_RUNNABLE",
            status_reasons=reasons,
            variant=variant,
            catalog_version=(variant or {}).get("catalog_version"),
        )
    return lifecycle


def max_per_run(producer_run_id: Any) -> int:
    """Runnable experiments one agent run may create: EXPERIMENT_MAX_PER_RUN, or
    COPILOT_MAX_PROPOSALS for the active strategy-copilot run (a user may ask for up to 3), 0 for
    an operator-copilot run (read-only)."""
    run = active_run_by_id(producer_run_id)
    if run is not None:
        if run.skill == COPILOT_SKILL:
            return settings.COPILOT_MAX_PROPOSALS
        if run.skill == OPERATOR_COPILOT_SKILL:
            return 0  # read-only: an operator question never queues a backtest
    return settings.EXPERIMENT_MAX_PER_RUN


async def _enqueue(body: dict[str, Any], lifecycle: dict[str, Any], producer: str | None) -> dict[str, Any]:
    """Store the experiment; agent caps / a catalog race → 409 with a stable error code."""
    spec = {k: v for k, v in body.items() if k != "status"}  # status is server-owned
    try:
        return await loop().create(
            spec=spec,
            lifecycle=lifecycle,
            enforce_agent_limits=is_agent_principal(producer),
            max_queued=settings.EXPERIMENT_MAX_QUEUED,
            max_per_run=max_per_run(body.get("producer_run_id")),
        )  # ConflictError -> 409 (alt_agi.api.errors)
    except QueueFull as exc:
        raise Conflict(
            detail={
                "error": "EXPERIMENT_QUEUE_FULL",
                "active": exc.active,
                "max_queued": exc.limit,
                "detail": f"{exc} — wait for the runner to drain the queue",
            },
        ) from exc
    except RunLimit as exc:
        raise Conflict(
            detail={"error": "EXPERIMENT_RUN_LIMIT", "count": exc.count, "max_per_run": exc.limit, "detail": str(exc)},
        ) from exc
    except CatalogChanged as exc:
        raise Conflict(detail={"error": "CATALOG_CHANGED", "detail": str(exc)}) from exc


async def _duplicate_body(out: dict[str, Any], experiment_id: str) -> dict[str, Any]:
    existing = await loop().get(out["experiment_id"]) or {}
    return {
        "created": False,
        "duplicate": True,
        "experiment_id": out["experiment_id"],
        "requested_experiment_id": experiment_id,
        "status": out["status"],
        "verdict": existing.get("verdict"),
        "replication_verdict": existing.get("replication_verdict"),
        "detail": "an identical variant (same base_preset, catalog_version and overrides) "
        "already exists — no new experiment was created",
    }


async def create_experiment(
    body: dict[str, Any], principal: Any, grounding: GroundingCheck | None = None
) -> CreateOutcome:
    experiment_id = check_proposal(body)
    producer = getattr(principal, "name", None)
    prov = await check_experiment_provenance(producer, body, "experiment", grounding)
    if prov:
        raise ValidationFailed(detail={"errors": prov})
    lifecycle = await lifecycle_for(body, producer)
    out = await _enqueue(body, lifecycle, producer)
    if out["result"] == "duplicate":
        return CreateOutcome(await _duplicate_body(out, experiment_id), duplicate=True)
    response: dict[str, Any] = {
        "created": out["result"] == "created",
        "experiment_id": experiment_id,
        "status": out["status"],
    }
    if out["result"] == "created":
        response.update(
            status_reasons=lifecycle.get("status_reasons") or [],
            variant=lifecycle.get("variant"),
            evaluation_plan=lifecycle.get("evaluation_plan"),
        )
    return CreateOutcome(response)
