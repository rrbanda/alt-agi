"""Experiment specification and result API — DuckDB backed — plus the experiment loop.

Experiment loop (docs/concepts/experiment-loop.md):

* ``PUT /v1/experiments/catalog`` (runner) / ``GET`` (read) — backtest parameter catalog.
* ``POST /v1/experiments`` — a ``variant`` (1–3 catalog overrides) is validated against the
  current catalog; runnable → QUEUED with a server-stamped, immutable evaluation plan;
  otherwise NOT_RUNNABLE with reasons (still stored). Identical variants are deduped;
  agent principals are capped (queue size, one runnable proposal per run).
* ``POST /v1/experiments/claim`` / ``{id}/runner-result`` / ``{id}/runner-failure``
  (runner) — FIFO claims (24 h expiry, 3 attempts); alt-agi computes the verdict from the
  posted per-arm metrics (never trusts a runner verdict). IMPROVED primary → automatic
  replication on a non-overlapping window → PROMOTABLE | NOT_REPLICATED.
* ``GET /v1/experiments/promotions`` (read), ``{id}/promotion-pr`` and
  ``{id}/promotion-status`` (promoter) — PROMOTABLE → PR_OPENED → PROMOTED | REJECTED.
  ``{id}/promotion`` (admin) — REJECTED override only.

Verdicts, replication scheduling and promotion state are deterministic server logic;
the agent only proposes.
"""
from __future__ import annotations

import math
from datetime import date, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse, Response
from pydantic import ValidationError

from alt_agi.analytics.experiment_eval import (
    build_evaluation_plan,
    daily_coverage_errors,
    daily_digest,
    evaluate_arms,
    segment_dates,
    validate_variant,
    variant_digest,
)
from alt_agi.analytics.research import assess_limitations, compare_experiments
from alt_agi.api.auth import Principal, require_token
from alt_agi.api.provenance import (
    deterministic_producers,
    grounding_errors,
    is_agent_principal,
    provenance_errors,
)
from alt_agi.config import settings
from alt_agi.contracts.core import SourceType
from alt_agi.contracts.experiments import (
    AMBIGUITY_MODES,
    AMBIGUITY_SENSITIVE,
    AMBIGUITY_UNAVAILABLE,
    AdminPromotionDecision,
    EvaluationPlan,
    ExperimentCatalog,
    ExperimentVariant,
    effective_fidelity,
    is_clean_engine_ref,
    is_valid_engine_digest,
    PromotionPR,
    PromotionStatusUpdate,
    RunnerFailure,
    RunnerResult,
    combine_mode_verdicts,
)
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.duckdb_repositories import ConflictError, ExperimentRepo
from alt_agi.storage.experiment_loop import (
    CatalogChanged,
    ExperimentLoopRepo,
    LifecycleError,
    QueueFull,
    RunLimit,
)

router = APIRouter(prefix="/v1/experiments", tags=["experiments"])

# Fields only the server sets on an experiment (422 when a client sends them).
SERVER_FIELDS = ("evaluation_plan", "verdict", "replication_verdict", "attempts", "claim_id",
                 "status_reasons", "pr_url", "replication_result", "primary_result")
BACKTEST_CAVEATS = [
    "an experiment can reach PROMOTABLE only while the engine models the live entry rules "
    "(catalog fidelity 'matched'); under 'partial' fidelity verdicts are provisional",
    "BAR_MODELED: fills are modeled from bars, not replayed from the order book",
    "historical bars are SIP (consolidated); the live paper worker trades on IEX data",
    "evaluated only inside the catalog data_window (2016–2023 for the current runner)",
    "small production expectancy: many experiments are expected to be INCONCLUSIVE or NO_EFFECT",
]


def _repo() -> ExperimentRepo:
    return ExperimentRepo(get_duck())


def _loop() -> ExperimentLoopRepo:
    return ExperimentLoopRepo(get_duck())


def _names(raw: str) -> set[str]:
    return {p.strip() for p in raw.split(",") if p.strip()}


def runner_principals() -> set[str]:
    return _names(settings.EXPERIMENT_RUNNER_PRINCIPALS)


def promoter_principals() -> set[str]:
    return _names(settings.EXPERIMENT_PROMOTER_PRINCIPALS)


def _require_role(principal: Any, allowed: set[str], role: str) -> str:
    """403 unless the authenticated principal is one of ``allowed`` and is neither an agent
    principal nor a deterministic producer (a misconfigured overlap fails closed)."""
    name = getattr(principal, "name", None)
    if name not in allowed:
        raise HTTPException(status_code=403, detail={
            "error": f"{role.upper().replace('-', '_')}_ONLY", "principal": name,
            "detail": f"only {role} principals {sorted(allowed)} may call this endpoint"})
    if is_agent_principal(name) or name in deterministic_producers():
        raise HTTPException(status_code=403, detail={
            "error": "ROLE_CONFLICT", "principal": name,
            "detail": f"{name!r} is also an agent principal or deterministic producer — "
                      f"a {role} must be a dedicated principal"})
    return name


def _thresholds() -> dict[str, Any]:
    return {"min_trades": settings.EXPERIMENT_MIN_TRADES,
            "min_oos_trades": settings.EXPERIMENT_MIN_OOS_TRADES,
            "min_delta_r": settings.EXPERIMENT_MIN_DELTA_R,
            "max_p": settings.EXPERIMENT_MAX_P,
            "max_dd_worsening": settings.EXPERIMENT_MAX_DD_WORSENING,
            "sharpe_tolerance": settings.EXPERIMENT_SHARPE_TOLERANCE}


def _validation_422(exc: ValidationError) -> HTTPException:
    return HTTPException(status_code=422, detail={"errors": [
        f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()]})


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


_RESULT_ENVIRONMENT = {"LIVE_ACTUAL": "live", "PAPER_ACTUAL": "paper"}


def _result_visible(principal: Any, source_type: str | None) -> bool:
    """Account-scoped results (PAPER/LIVE_ACTUAL) follow the principal's environments list;
    research results (HISTORICAL_REPLAY, SHADOW_SIMULATION, ...) are visible to every reader."""
    env = _RESULT_ENVIRONMENT.get(source_type or "")
    if env is None or not isinstance(principal, Principal):
        return True
    return principal.can_access_environment(env)


# ── catalog ──────────────────────────────────────────────────────────────────

@router.put("/catalog")
async def put_catalog(body: dict[str, Any], principal=Depends(require_token)) -> JSONResponse:
    name = _require_role(principal, runner_principals(), "experiment-runner")
    try:
        catalog = ExperimentCatalog.model_validate(body)
    except ValidationError as exc:
        raise _validation_422(exc) from None
    try:
        out = await _loop().put_catalog(catalog.model_dump(mode="json"), name)
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return JSONResponse(status_code=201 if out["created"] else 200, content=out)


@router.get("/catalog")
async def get_catalog(_auth=Depends(require_token)) -> dict:
    """The current parameter catalog (``catalog: null`` when none is published yet — then
    no variant is runnable) and the agent queue state."""
    loop = _loop()
    latest = await loop.latest_catalog()
    queue = await loop.queue_state(settings.EXPERIMENT_MAX_QUEUED)
    if latest is None:
        return {"catalog": None, "queue": queue,
                "detail": "no catalog published — no experiment is runnable yet"}
    return {**latest, "fidelity": effective_fidelity(latest["catalog"]), "queue": queue,
            "caveats": BACKTEST_CAVEATS}


# ── create ───────────────────────────────────────────────────────────────────

async def _lifecycle_for(body: dict[str, Any], producer: str | None) -> dict[str, Any]:
    raw_variant = body.get("variant")
    variant = None
    if raw_variant is not None:
        try:
            variant = ExperimentVariant.model_validate(raw_variant).model_dump()
        except ValidationError as exc:
            raise _validation_422(exc) from None
    latest = await _loop().latest_catalog()
    catalog = latest["catalog"] if latest else None
    normalized, reasons = validate_variant(variant, catalog)
    lifecycle: dict[str, Any] = {"created_by": producer,
                                 "producer_run_id": (body.get("producer_run_id") or "").strip() or None}
    plan = None
    if normalized is not None:
        window = catalog["data_window"]
        plan = build_evaluation_plan(
            catalog_version=catalog["catalog_version"],
            data_start=date.fromisoformat(window["start"]), data_end=date.fromisoformat(window["end"]),
            window_years=settings.EXPERIMENT_WINDOW_YEARS,
            split_fraction=settings.EXPERIMENT_SPLIT_FRACTION,
            min_replication_days=settings.EXPERIMENT_MIN_REPLICATION_DAYS,
            thresholds=_thresholds())
        if plan is None:
            reasons = ["catalog data_window has fewer than 2 trading days — nothing to backtest"]
    if normalized is not None and plan is not None:
        lifecycle.update(status="QUEUED", phase="primary", status_reasons=[], variant=normalized,
                         variant_digest=variant_digest(normalized, catalog),
                         catalog_version=normalized["catalog_version"],
                         evaluation_plan=EvaluationPlan.model_validate(plan).model_dump(mode="json"))
    else:
        lifecycle.update(status="NOT_RUNNABLE", status_reasons=reasons, variant=variant,
                         catalog_version=(variant or {}).get("catalog_version"))
    return lifecycle


@router.post("", status_code=201)
async def create_experiment(body: dict[str, Any], _auth=Depends(require_token)):
    experiment_id = body.get("experiment_id")
    if not experiment_id:
        raise HTTPException(status_code=422, detail="experiment_id required")
    for f in ["hypothesis", "baseline_strategy_id", "created_at"]:
        if not body.get(f):
            raise HTTPException(status_code=422, detail=f"Missing required field: {f}")
    ts_error = _tz_aware_error("created_at", body["created_at"])
    if ts_error:
        raise HTTPException(status_code=422, detail=ts_error)
    server_set = [f for f in SERVER_FIELDS if f in body]
    if body.get("status") not in (None, "PROPOSED"):
        server_set.append("status")
    if server_set:
        raise HTTPException(status_code=422, detail={"errors": [
            f"{f} is server-assigned and may not be supplied" for f in server_set]})
    producer = getattr(_auth, "name", None)
    prov = await provenance_errors(
        producer=producer, model_id=body.get("model_id"),
        producer_run_id=body.get("producer_run_id"),
    )
    if not prov:
        prov = await grounding_errors(
            producer=producer, producer_run_id=body.get("producer_run_id"),
            kind="experiment", body=body)
    if prov:
        raise HTTPException(status_code=422, detail={"errors": prov})

    lifecycle = await _lifecycle_for(body, producer)
    spec = {k: v for k, v in body.items() if k != "status"}   # status is server-owned
    try:
        out = await _loop().create(
            spec=spec, lifecycle=lifecycle, enforce_agent_limits=is_agent_principal(producer),
            max_queued=settings.EXPERIMENT_MAX_QUEUED, max_per_run=settings.EXPERIMENT_MAX_PER_RUN)
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except QueueFull as exc:
        raise HTTPException(status_code=409, detail={
            "error": "EXPERIMENT_QUEUE_FULL", "active": exc.active, "max_queued": exc.limit,
            "detail": f"{exc} — wait for the runner to drain the queue"}) from exc
    except RunLimit as exc:
        raise HTTPException(status_code=409, detail={
            "error": "EXPERIMENT_RUN_LIMIT", "count": exc.count, "max_per_run": exc.limit,
            "detail": str(exc)}) from exc
    except CatalogChanged as exc:
        raise HTTPException(status_code=409, detail={"error": "CATALOG_CHANGED", "detail": str(exc)}) from exc
    if out["result"] == "duplicate":
        existing = await _loop().get(out["experiment_id"]) or {}
        return JSONResponse(status_code=200, content={
            "created": False, "duplicate": True, "experiment_id": out["experiment_id"],
            "requested_experiment_id": experiment_id, "status": out["status"],
            "verdict": existing.get("verdict"), "replication_verdict": existing.get("replication_verdict"),
            "detail": "an identical variant (same base_preset, catalog_version and overrides) "
                      "already exists — no new experiment was created"})
    response: dict[str, Any] = {"created": out["result"] == "created", "experiment_id": experiment_id,
                                "status": out["status"]}
    if out["result"] == "created":
        response.update(status_reasons=lifecycle.get("status_reasons") or [],
                        variant=lifecycle.get("variant"),
                        evaluation_plan=lifecycle.get("evaluation_plan"))
    return response


# ── runner ───────────────────────────────────────────────────────────────────

def _claim_payload(exp: dict[str, Any]) -> dict[str, Any]:
    plan = exp.get("evaluation_plan") or {}
    phase = exp.get("phase") or "primary"
    window = plan.get(phase)
    return {
        "claim_id": exp["claim_id"], "claim_expires_at": exp.get("claim_expires_at"),
        "phase": phase, "window": window, "catalog_version": exp.get("catalog_version"),
        # every ``daily`` series of the result must list exactly these dates
        "trading_dates": segment_dates(window) if window else None,
        "pinned": {"engine_digest": plan.get("primary_engine_digest"), "baseline_digest": plan.get("baseline_digest"),
                   "engine_ref": plan.get("primary_engine_ref")}
        if phase == "replication" else None,
        "variant": exp.get("variant"), "attempt": int(exp.get("attempts") or 0) + 1,
        "experiment": {k: v for k, v in exp.items() if k != "claim_id"},
    }


@router.post("/claim")
async def claim_experiment(principal=Depends(require_token)):
    name = _require_role(principal, runner_principals(), "experiment-runner")
    exp = await _loop().claim(principal=name, ttl=timedelta(hours=settings.EXPERIMENT_CLAIM_TTL_HOURS),
                              max_attempts=settings.EXPERIMENT_MAX_ATTEMPTS)
    if exp is None:
        return Response(status_code=204)
    return _claim_payload(exp)


@router.post("/{experiment_id}/runner-result", status_code=201)
async def runner_result(experiment_id: str, body: dict[str, Any], principal=Depends(require_token)):
    name = _require_role(principal, runner_principals(), "experiment-runner")
    try:
        posted = RunnerResult.model_validate(body)
    except ValidationError as exc:
        raise _validation_422(exc) from None
    exp = await _loop().get(experiment_id, include_claim=True)
    if exp is None:
        raise HTTPException(status_code=404, detail=f"Experiment {experiment_id!r} not found")
    phase = exp.get("phase") or "primary"
    if posted.phase is not None and posted.phase.value != phase:
        raise HTTPException(status_code=422, detail=f"phase {posted.phase.value!r} does not match the "
                                                    f"claimed phase {phase!r}")
    if posted.catalog_version != exp.get("catalog_version"):
        raise HTTPException(status_code=422, detail=f"catalog_version {posted.catalog_version!r} is not the "
                                                    f"experiment's {exp.get('catalog_version')!r}")
    plan = exp.get("evaluation_plan") or {}
    if not plan.get(phase):
        raise HTTPException(status_code=409, detail=f"experiment has no {phase} window in its evaluation plan")
    arms = posted.arms.model_dump(mode="json")
    coverage = daily_coverage_errors(arms, plan[phase])
    # v1.5: each ambiguity mode is validated exactly like `arms` (pydantic shape/sums above,
    # daily coverage of the plan window here) and evaluated with the same pure functions.
    mode_arms = ({m: getattr(posted.modes, m).model_dump(mode="json") for m in AMBIGUITY_MODES}
                 if posted.modes is not None else None)
    for m, m_arms in (mode_arms or {}).items():
        coverage += [f"modes.{m}: {e}" for e in daily_coverage_errors(m_arms, plan[phase])]
    if coverage:
        raise HTTPException(status_code=422, detail={"errors": coverage})
    # The plan's thresholds, never current config.
    mode_evaluations = ({m: evaluate_arms(a, plan["thresholds"]) for m, a in mode_arms.items()}
                        if mode_arms is not None else None)
    if mode_evaluations is not None:
        mode_verdicts = {m: e["verdict"] for m, e in mode_evaluations.items()}
        combined = combine_mode_verdicts(mode_verdicts)
        evaluation = dict(mode_evaluations["conservative"], verdict=combined, mode_verdicts=mode_verdicts)
        if len(set(mode_verdicts.values())) > 1:
            evaluation["reasons"] = [f"{AMBIGUITY_SENSITIVE}: conservative {mode_verdicts['conservative']}, "
                                     f"optimistic {mode_verdicts['optimistic']}"] + list(evaluation["reasons"])
    else:
        mode_verdicts = None
        evaluation = dict(evaluate_arms(arms, plan["thresholds"]), mode_verdicts=None)
    # Engine fidelity stamped at claim time; missing → partial (fail closed).
    fidelity = plan.get("fidelity") or effective_fidelity(None)
    provisional_reasons: list[str] = []
    if fidelity.get("status") != "matched":
        provisional_reasons += list(fidelity.get("gaps") or ["fidelity partial"])
    if not is_clean_engine_ref(posted.engine_ref):
        provisional_reasons.append("engine_ref not clean")
    if mode_arms is None:
        provisional_reasons.append(AMBIGUITY_UNAVAILABLE)
    engine_digest_ok = is_valid_engine_digest(posted.engine_digest)
    if not engine_digest_ok:
        provisional_reasons.append("engine_digest missing")
    # Replication must run the same engine code (engine_digest, not engine_ref — v1.4) on the
    # same baseline as the primary.
    replication_blockers: list[str] = []
    if phase == "replication":
        if posted.engine_digest != plan.get("primary_engine_digest"):
            replication_blockers.append("engine changed (engine_digest differs from the primary's)")
        if posted.baseline_digest != plan.get("baseline_digest"):
            replication_blockers.append("baseline changed (baseline_digest differs from the primary's)")
    provisional = bool(provisional_reasons or replication_blockers)
    base_full = {k: v for k, v in arms["baseline"]["full"].items() if k != "daily"}
    var_full = {k: v for k, v in arms["variant"]["full"].items() if k != "daily"}
    stored_arms = {arm: {seg: {k: v for k, v in m.items() if k != "daily"} for seg, m in segs.items()}
                   for arm, segs in arms.items()}
    limitations = assess_limitations(is_bar_modeled=posted.label == "BAR_MODELED", volume_approximated=False,
                                     no_intraday_capital_reuse=False,
                                     sample_size=min(base_full["n_trades"], var_full["n_trades"]),
                                     out_of_sample=True)
    result = {
        "result_id": f"{experiment_id}-{phase}",
        "experiment_id": experiment_id,
        "source_type": "HISTORICAL_REPLAY",
        "baseline_metrics": base_full,
        "variant_metrics": var_full,
        "comparison": compare_experiments(base_full, var_full, sorted(base_full)),
        "limitations": limitations + [c for c in BACKTEST_CAVEATS if c not in limitations],
        "acceptance_met": evaluation["verdict"] == "IMPROVED" and not provisional,
        "phase": phase,
        "window": plan[phase],
        "arms": stored_arms,
        "daily_digest": daily_digest(arms),
        "daily_days": evaluation["paired"]["days"],
        "evaluation": evaluation,
        "engine_ref": posted.engine_ref,
        "engine_ref_clean": is_clean_engine_ref(posted.engine_ref),
        "engine_digest": posted.engine_digest,
        "catalog_version": posted.catalog_version,
        "baseline_config_hash": posted.baseline_config_hash,
        "variant_config_hash": posted.variant_config_hash,
        "baseline_digest": posted.baseline_digest,
        "runtime_seconds": posted.runtime_seconds,
        "label": posted.label,
        "notes": list(posted.notes),
        "provisional": provisional,
        "provisional_reasons": provisional_reasons + replication_blockers,
        "fidelity": fidelity,
        "mode_arms": ({m: {arm: {seg: {k: v for k, v in mm.items() if k != "daily"} for seg, mm in segs.items()}
                           for arm, segs in a.items()} for m, a in mode_arms.items()}
                      if mode_arms is not None else None),
        "mode_evaluations": mode_evaluations,
        "mode_verdicts": mode_verdicts,
        "mode_daily_digests": ({m: daily_digest(a) for m, a in mode_arms.items()}
                               if mode_arms is not None else None),
        "claim_id": posted.claim_id,
        "model_id": "deterministic",
        "produced_by": name,
    }
    try:
        out = await _loop().record_result(
            experiment_id, claim_id=posted.claim_id, phase=phase, result=result, verdict=evaluation["verdict"],
            provisional_gaps=provisional_reasons or None,
            replication_blockers=replication_blockers or None,
            mode_verdicts=mode_verdicts,
            plan_pins={"primary_engine_ref": posted.engine_ref, "baseline_digest": posted.baseline_digest,
                       "primary_engine_digest": posted.engine_digest if engine_digest_ok else None}
            if phase == "primary" else None)
    except (ConflictError, LifecycleError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    payload = {"created": out["created"], "result_id": result["result_id"], "phase": phase,
               "verdict": evaluation["verdict"], "evaluation": evaluation, "status": out["status"],
               "provisional": provisional, "provisional_reasons": result["provisional_reasons"],
               "fidelity": fidelity, "mode_verdicts": mode_verdicts}
    return payload if out["created"] else JSONResponse(status_code=200, content=payload)


@router.post("/{experiment_id}/runner-failure")
async def runner_failure(experiment_id: str, body: dict[str, Any], principal=Depends(require_token)) -> dict:
    _require_role(principal, runner_principals(), "experiment-runner")
    try:
        posted = RunnerFailure.model_validate(body)
    except ValidationError as exc:
        raise _validation_422(exc) from None
    if await _loop().get(experiment_id) is None:
        raise HTTPException(status_code=404, detail=f"Experiment {experiment_id!r} not found")
    try:
        return await _loop().record_failure(experiment_id, posted.claim_id, posted.error,
                                            settings.EXPERIMENT_MAX_ATTEMPTS)
    except LifecycleError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


# ── promotion ────────────────────────────────────────────────────────────────

@router.get("/promotions")
async def list_promotions(_auth=Depends(require_token)) -> dict:
    """PROMOTABLE / PR_OPENED experiments with everything a promotion PR needs: the exact
    overrides, the catalog's current values, the plan, both results (per-arm metrics +
    verdicts) and the caveats."""
    loop = _loop()
    items = []
    for exp in await loop.list(statuses=["PROMOTABLE", "PR_OPENED"], limit=200):
        variant = exp.get("variant") or {}
        overrides = variant.get("overrides") or {}
        catalog = await loop.catalog_by_version(exp.get("catalog_version") or "") or {}
        params = {p["name"]: p for p in catalog.get("params") or []}
        results = await loop.results([exp.get("primary_result_id"), exp.get("replication_result_id")])
        items.append({
            "experiment_id": exp["experiment_id"], "status": exp["status"], "hypothesis": exp["hypothesis"],
            "variant": variant,
            "current_values": {k: params.get(k, {}).get("current") for k in overrides},
            "parameter_descriptions": {k: params.get(k, {}).get("description") for k in overrides},
            "engine_ref": catalog.get("engine_ref"),
            "evaluation_plan": exp.get("evaluation_plan"),
            "primary_result": results.get(exp.get("primary_result_id") or ""),
            "replication_result": results.get(exp.get("replication_result_id") or ""),
            "pr_url": exp.get("pr_url"), "caveats": BACKTEST_CAVEATS,
            "producer_run_id": exp.get("producer_run_id"),
        })
    return {"items": items, "count": len(items)}


async def _transition(coro):
    try:
        return await coro
    except KeyError:
        raise HTTPException(status_code=404, detail="Experiment not found") from None
    except LifecycleError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/{experiment_id}/promotion-pr")
async def record_promotion_pr(experiment_id: str, body: dict[str, Any], principal=Depends(require_token)):
    name = _require_role(principal, promoter_principals(), "experiment-promoter")
    try:
        posted = PromotionPR.model_validate(body)
    except ValidationError as exc:
        raise _validation_422(exc) from None
    out = await _transition(_loop().set_pr(experiment_id, posted.pr_url, name))
    return JSONResponse(status_code=201 if out["created"] else 200,
                        content={**out, "experiment_id": experiment_id, "pr_url": posted.pr_url})


@router.post("/{experiment_id}/promotion-status")
async def record_promotion_status(experiment_id: str, body: dict[str, Any], principal=Depends(require_token)):
    name = _require_role(principal, promoter_principals(), "experiment-promoter")
    try:
        posted = PromotionStatusUpdate.model_validate(body)
    except ValidationError as exc:
        raise _validation_422(exc) from None
    out = await _transition(_loop().set_pr_state(experiment_id, posted.pr_url, posted.state, name))
    return {**out, "experiment_id": experiment_id}


@router.post("/{experiment_id}/promotion")
async def admin_promotion_override(experiment_id: str, body: dict[str, Any],
                                   principal=Depends(require_token)) -> dict:
    """Admin override (admin scope, admin_audit_log): REJECTED only."""
    try:
        posted = AdminPromotionDecision.model_validate(body)
    except ValidationError as exc:
        raise _validation_422(exc) from None
    out = await _transition(_loop().admin_reject(experiment_id, posted.reference,
                                                 getattr(principal, "name", "unknown")))
    return {**out, "experiment_id": experiment_id}


# ── results (free-form, agent / researcher) ──────────────────────────────────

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
    if str(result_id).endswith(RESERVED_RESULT_SUFFIXES):
        # Runner results are stored as <experiment_id>-primary / -replication; a client id
        # with that suffix could squat another experiment's slot.
        raise HTTPException(status_code=422, detail="result ids ending in -primary / -replication are "
                                                    "reserved for runner results")

    errors: list[str] = []
    source_type = body.get("source_type") or ""
    valid_source_types = {st.value for st in SourceType}
    if source_type not in valid_source_types:
        errors.append(f"source_type must be one of {sorted(valid_source_types)}, got {source_type!r}")
    elif not _result_visible(_auth, source_type):
        raise HTTPException(status_code=403, detail={
            "error": "ENVIRONMENT_FORBIDDEN", "principal": getattr(_auth, "name", None),
            "detail": f"{source_type} results are outside this principal's environments"})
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


# ── reads ────────────────────────────────────────────────────────────────────

RESERVED_RESULT_SUFFIXES = ("-primary", "-replication")

STATUS_VALUES = frozenset({"QUEUED", "NOT_RUNNABLE", "RUNNING", "EVALUATED", "PROMOTABLE", "NOT_REPLICATED",
                           "FAILED", "PR_OPENED", "PROMOTED", "REJECTED"})


@router.get("")
async def list_experiments(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    status: str | None = Query(None, description="Comma-separated lifecycle statuses "
                                                 "(QUEUED, RUNNING, EVALUATED, PROMOTABLE, ...)"),
    _auth=Depends(require_token),
) -> dict:
    statuses = [s.strip().upper() for s in status.split(",") if s.strip()] if status else None
    bad = [s for s in statuses or [] if s not in STATUS_VALUES]
    if bad:
        raise HTTPException(status_code=422, detail=f"unknown status {bad}; one of {sorted(STATUS_VALUES)}")
    loop = _loop()
    rows = await loop.list(statuses=statuses, limit=limit, offset=offset)
    return {"items": rows, "count": len(rows),
            "queue": await loop.queue_state(settings.EXPERIMENT_MAX_QUEUED)}


@router.get("/{experiment_id}")
async def get_experiment(experiment_id: str, _auth=Depends(require_token)) -> dict:
    spec = await _loop().get(experiment_id)
    if spec is None:
        raise HTTPException(status_code=404, detail=f"Experiment {experiment_id!r} not found")
    results = [r for r in await _repo().list_results(experiment_id)
               if _result_visible(_auth, r.get("source_type"))]
    return {"spec": spec, "results": results}
