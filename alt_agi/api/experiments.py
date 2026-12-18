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
  ``{id}/promotion-status`` (promoter) — PROMOTABLE → PR_OPENED → MONITORING (merged;
  ``promoted_at``) | REJECTED. ``{id}/promotion`` (admin) — REJECTED override only.
* ``GET /v1/experiments/{id}/proof`` (read; ``?format=markdown`` for PR bodies) — the
  deterministic proof card (``alt_agi.analytics.proof_card``): identity, hypothesis (labelled
  unverified), the change, evidence quality, thresholds, per-phase / per-corner results,
  promotion, readiness and a pinnable content digest. Read-only, no LLM.
* v1.7 forward confirmation: FORWARD claims every EXPERIMENT_FORWARD_EVERY_DAYS trading days
  → FORWARD_CONFIRMED | REVERSAL_PROPOSED; ``GET /v1/experiments/reversals`` (read),
  ``{id}/reversal-pr`` and ``{id}/reversal-status`` (promoter) — REVERSAL_PR_OPENED →
  REVERTED (merged) | MONITORING (closed). Never merged by automation.

Verdicts, replication scheduling and promotion state are deterministic server logic;
the agent only proposes.
"""

from __future__ import annotations

import math
import re
from datetime import date, datetime, timedelta, UTC
from typing import Any, cast
from urllib.parse import quote

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.responses import JSONResponse, Response
from pydantic import ValidationError

from alt_agi.analytics.experiment_eval import (
    build_evaluation_plan,
    changed_params,
    daily_coverage_errors,
    daily_digest,
    evaluate_arms,
    segment_dates,
    validate_variant,
    variant_digest,
)
from alt_agi.analytics.proof_card import build_card, forward_result_ids, render_markdown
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
    AMBIGUITY_UNAVAILABLE,
    AdminPromotionDecision,
    EvaluationPlan,
    ExperimentCatalog,
    ExperimentPhase,
    ExperimentStatus,
    ExperimentVariant,
    PromotionPR,
    PromotionStatusUpdate,
    RunnerFailure,
    RunnerResult,
    combine_mode_verdicts,
    corner_sensitivity_label,
    effective_fidelity,
    fidelity_provisional_reasons,
    is_clean_engine_ref,
    is_valid_engine_digest,
    normalize_fidelity,
    param_fidelity,
    reference_corner,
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
SERVER_FIELDS = (
    "evaluation_plan",
    "verdict",
    "replication_verdict",
    "attempts",
    "claim_id",
    "status_reasons",
    "pr_url",
    "replication_result",
    "primary_result",
    "promoted_at",
    "forward_state",
    "forward_verdict",
    "reversal_pr_url",
)
BACKTEST_CAVEATS = [
    "an experiment can reach PROMOTABLE only if no unbracketed engine-vs-live fidelity gap affects "
    "all parameters or one it overrides (catalog fidelity gaps / per-parameter fidelity_ok); otherwise "
    "its verdicts are provisional",
    "a verdict counts only if it holds at every posted bracket corner (intra-bar ambiguity, fill and "
    "exit-order brackets)",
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


# Safe-id pattern (same alphabet as the other ids at the API boundary): experiment ids end
# up in URL paths, PR branch names and the proof card's HTML comment.
EXPERIMENT_ID_RE = re.compile(r"[A-Za-z0-9._:-]{1,200}")


def runner_principals() -> set[str]:
    return _names(settings.EXPERIMENT_RUNNER_PRINCIPALS)


def promoter_principals() -> set[str]:
    return _names(settings.EXPERIMENT_PROMOTER_PRINCIPALS)


def _require_role(principal: Any, allowed: set[str], role: str) -> str:
    """403 unless the authenticated principal is one of ``allowed`` and is neither an agent
    principal nor a deterministic producer (a misconfigured overlap fails closed)."""
    name = getattr(principal, "name", None)
    if name not in allowed:
        raise HTTPException(
            status_code=403,
            detail={
                "error": f"{role.upper().replace('-', '_')}_ONLY",
                "principal": name,
                "detail": f"only {role} principals {sorted(allowed)} may call this endpoint",
            },
        )
    if is_agent_principal(name) or name in deterministic_producers():
        raise HTTPException(
            status_code=403,
            detail={
                "error": "ROLE_CONFLICT",
                "principal": name,
                "detail": f"{name!r} is also an agent principal or deterministic producer — "
                f"a {role} must be a dedicated principal",
            },
        )
    return name


def _thresholds() -> dict[str, Any]:
    return {
        "min_trades": settings.EXPERIMENT_MIN_TRADES,
        "min_oos_trades": settings.EXPERIMENT_MIN_OOS_TRADES,
        "min_delta_r": settings.EXPERIMENT_MIN_DELTA_R,
        "max_p": settings.EXPERIMENT_MAX_P,
        "max_dd_worsening": settings.EXPERIMENT_MAX_DD_WORSENING,
        "sharpe_tolerance": settings.EXPERIMENT_SHARPE_TOLERANCE,
    }


def _validation_422(exc: ValidationError) -> HTTPException:
    return HTTPException(
        status_code=422, detail={"errors": [f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()]}
    )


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
        return {"catalog": None, "queue": queue, "detail": "no catalog published — no experiment is runnable yet"}
    return {
        **latest,
        "fidelity": effective_fidelity(latest["catalog"]),
        "param_fidelity": param_fidelity(latest["catalog"]),
        "queue": queue,
        "caveats": BACKTEST_CAVEATS,
    }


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
    lifecycle: dict[str, Any] = {
        "created_by": producer,
        "producer_run_id": (body.get("producer_run_id") or "").strip() or None,
    }
    plan = None
    if normalized is not None:
        catalog = cast(dict[str, Any], catalog)  # normalized is None whenever catalog is None
        window = catalog["data_window"]
        plan = build_evaluation_plan(
            catalog_version=catalog["catalog_version"],
            data_start=date.fromisoformat(window["start"]),
            data_end=date.fromisoformat(window["end"]),
            window_years=settings.EXPERIMENT_WINDOW_YEARS,
            split_fraction=settings.EXPERIMENT_SPLIT_FRACTION,
            min_replication_days=settings.EXPERIMENT_MIN_REPLICATION_DAYS,
            thresholds=_thresholds(),
        )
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


def _max_per_run(producer_run_id: Any) -> int:
    """Runnable experiments one agent run may create: EXPERIMENT_MAX_PER_RUN, or
    COPILOT_MAX_PROPOSALS for the active strategy-copilot run (a user may ask for up to 3), 0 for
    an operator-copilot run (read-only)."""
    from alt_agi.agent_tier.service import COPILOT_SKILL, OPERATOR_COPILOT_SKILL, current_run  # noqa: PLC0415

    run = current_run()
    if run is not None and run.run_id == (producer_run_id or "").strip():
        if run.skill == COPILOT_SKILL:
            return settings.COPILOT_MAX_PROPOSALS
        if run.skill == OPERATOR_COPILOT_SKILL:
            return 0  # read-only: an operator question never queues a backtest
    return settings.EXPERIMENT_MAX_PER_RUN


@router.post("", status_code=201)
async def create_experiment(body: dict[str, Any], _auth=Depends(require_token)):
    experiment_id = body.get("experiment_id")
    if not experiment_id:
        raise HTTPException(status_code=422, detail="experiment_id required")
    if not isinstance(experiment_id, str) or not EXPERIMENT_ID_RE.fullmatch(experiment_id):
        raise HTTPException(
            status_code=422, detail=("experiment_id must be 1-200 characters of letters, digits, '.', '_', ':' or '-'")
        )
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
        raise HTTPException(
            status_code=422, detail={"errors": [f"{f} is server-assigned and may not be supplied" for f in server_set]}
        )
    producer = getattr(_auth, "name", None)
    prov = await provenance_errors(
        producer=producer,
        model_id=body.get("model_id"),
        producer_run_id=body.get("producer_run_id"),
    )
    if not prov:
        prov = await grounding_errors(
            producer=producer, producer_run_id=body.get("producer_run_id"), kind="experiment", body=body
        )
    if prov:
        raise HTTPException(status_code=422, detail={"errors": prov})

    lifecycle = await _lifecycle_for(body, producer)
    spec = {k: v for k, v in body.items() if k != "status"}  # status is server-owned
    try:
        out = await _loop().create(
            spec=spec,
            lifecycle=lifecycle,
            enforce_agent_limits=is_agent_principal(producer),
            max_queued=settings.EXPERIMENT_MAX_QUEUED,
            max_per_run=_max_per_run(body.get("producer_run_id")),
        )
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except QueueFull as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "error": "EXPERIMENT_QUEUE_FULL",
                "active": exc.active,
                "max_queued": exc.limit,
                "detail": f"{exc} — wait for the runner to drain the queue",
            },
        ) from exc
    except RunLimit as exc:
        raise HTTPException(
            status_code=409,
            detail={"error": "EXPERIMENT_RUN_LIMIT", "count": exc.count, "max_per_run": exc.limit, "detail": str(exc)},
        ) from exc
    except CatalogChanged as exc:
        raise HTTPException(status_code=409, detail={"error": "CATALOG_CHANGED", "detail": str(exc)}) from exc
    if out["result"] == "duplicate":
        existing = await _loop().get(out["experiment_id"]) or {}
        return JSONResponse(
            status_code=200,
            content={
                "created": False,
                "duplicate": True,
                "experiment_id": out["experiment_id"],
                "requested_experiment_id": experiment_id,
                "status": out["status"],
                "verdict": existing.get("verdict"),
                "replication_verdict": existing.get("replication_verdict"),
                "detail": "an identical variant (same base_preset, catalog_version and overrides) "
                "already exists — no new experiment was created",
            },
        )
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
    return response


# ── runner ───────────────────────────────────────────────────────────────────


def _forward_claim_payload(exp: dict[str, Any]) -> dict[str, Any]:
    """v1.7 FORWARD claim: baseline = the old values, variant = the promoted values, both
    applied to the CURRENT base preset / catalog / engine, over the trading days since the
    promotion (same result shape as primary / replication, ``phase: "forward"``)."""
    claim = (exp.get("forward_state") or {}).get("claim") or {}
    window = claim.get("window")
    variant = exp.get("variant") or {}
    base_preset = variant.get("base_preset") or "production"
    return {
        "claim_id": exp["claim_id"],
        "claim_expires_at": exp.get("claim_expires_at"),
        "phase": "forward",
        "window": window,
        "catalog_version": claim.get("catalog_version"),
        "trading_dates": segment_dates(window) if window else None,
        "required_corners": claim.get("required_corners"),
        "pinned": None,
        "variant": {
            "base_preset": base_preset,
            "catalog_version": claim.get("catalog_version"),
            "overrides": claim.get("variant_overrides") or {},
            **({"playbook": claim["playbook"]} if claim.get("playbook") else {}),
        },
        "baseline": {"base_preset": base_preset, "overrides": claim.get("baseline_overrides") or {}},
        "forward": {
            "promoted_at": exp.get("promoted_at"),
            "days": (window or {}).get("trading_days"),
            "min_days": claim.get("min_days"),
            "informational": ((window or {}).get("trading_days") or 0) < (claim.get("min_days") or 0),
            "catalog_current": claim.get("catalog_current"),
            "engine_ref": claim.get("engine_ref"),
            "thresholds": claim.get("thresholds"),
            "fidelity": claim.get("fidelity"),
            "param_fidelity": claim.get("param_fidelity"),
            "data_dir_note": "forward bars go to the runner's FORWARD_DATA_DIR, never backtest_data/",
        },
        "attempt": int((exp.get("forward_state") or {}).get("attempts") or 0) + 1,
        "experiment": {k: v for k, v in exp.items() if k != "claim_id"},
    }


def _forward_cfg() -> dict[str, Any]:
    return {
        "every_days": settings.EXPERIMENT_FORWARD_EVERY_DAYS,
        "confirmed_every_days": settings.EXPERIMENT_FORWARD_CONFIRMED_EVERY_DAYS,
        "min_days": settings.EXPERIMENT_FORWARD_MIN_DAYS,
        "min_trades": settings.EXPERIMENT_FORWARD_MIN_TRADES,
        "min_oos_trades": settings.EXPERIMENT_FORWARD_MIN_OOS_TRADES,
    }


def _claim_payload(exp: dict[str, Any]) -> dict[str, Any]:
    plan = exp.get("evaluation_plan") or {}
    phase = exp.get("phase") or "primary"
    if phase == "forward":
        return _forward_claim_payload(exp)
    window = plan.get(phase)
    return {
        "claim_id": exp["claim_id"],
        "claim_expires_at": exp.get("claim_expires_at"),
        "phase": phase,
        "window": window,
        "catalog_version": exp.get("catalog_version"),
        # every ``daily`` series of the result must list exactly these dates
        "trading_dates": segment_dates(window) if window else None,
        "required_corners": plan.get("required_corners"),
        "pinned": {
            "engine_digest": plan.get("primary_engine_digest"),
            "baseline_digest": plan.get("baseline_digest"),
            "engine_ref": plan.get("primary_engine_ref"),
        }
        if phase == "replication"
        else None,
        "variant": exp.get("variant"),
        "attempt": int(exp.get("attempts") or 0) + 1,
        "experiment": {k: v for k, v in exp.items() if k != "claim_id"},
    }


DEFAULT_CLAIM_PHASES = frozenset({"primary", "replication"})


def _claim_phases(body: Any) -> frozenset[str]:
    if body is None or (isinstance(body, dict) and body.get("phases") is None and not set(body) - {"phases"}):
        return DEFAULT_CLAIM_PHASES
    known = {p.value for p in ExperimentPhase}
    phases = body.get("phases") if isinstance(body, dict) else None
    if (
        not isinstance(body, dict)
        or set(body) - {"phases"}
        or not isinstance(phases, list)
        or not phases
        or len(phases) > len(known)
        or any(not isinstance(p, str) or p not in known for p in phases)
    ):
        raise HTTPException(
            status_code=422,
            detail={"errors": [f'body must be {{"phases": [...]}} with a non-empty subset of {sorted(known)}']},
        )
    return frozenset(phases)


@router.post("/claim")
async def claim_experiment(body: dict[str, Any] | None = Body(default=None), principal=Depends(require_token)):
    """Optional body ``{"phases": [...]}``: the phases this runner can run. Absent →
    ["primary", "replication"] (runners predating v1.7). Only claims of a listed phase are
    handed out, so a forward window is never claimed (and never burns attempts) by a runner
    that cannot run it."""
    name = _require_role(principal, runner_principals(), "experiment-runner")
    phases = _claim_phases(body)
    exp = await _loop().claim(
        principal=name,
        ttl=timedelta(hours=settings.EXPERIMENT_CLAIM_TTL_HOURS),
        max_attempts=settings.EXPERIMENT_MAX_ATTEMPTS,
        forward=_forward_cfg() if "forward" in phases else None,
        phases=sorted(phases - {"forward"}),
    )
    if exp is None:
        return Response(status_code=204)
    return _claim_payload(exp)


def _evaluate_posted(
    posted: RunnerResult, window: dict[str, Any], thresholds: dict[str, Any], required_corners: list[str] | None = None
) -> dict[str, Any]:
    """Validate the daily coverage of ``arms`` and every posted corner against ``window``
    (422 on any error), evaluate each corner with the same pure functions and combine them
    (v1.5 rule generalised in v1.6: a verdict only when every corner agrees). When the
    catalog declared ``required_corners`` (stamped at claim), every one must be posted (422)."""
    if required_corners:
        missing = sorted(set(required_corners) - set(posted.modes or {}))
        if missing:
            raise HTTPException(
                status_code=422,
                detail={"errors": [f"modes must cover the catalog's required_corners; missing {missing}"]},
            )
    arms = posted.arms.model_dump(mode="json")
    coverage = daily_coverage_errors(arms, window)
    corner_arms = (
        {name: a.model_dump(mode="json") for name, a in sorted(posted.modes.items())}
        if posted.modes is not None
        else None
    )
    for name, c_arms in (corner_arms or {}).items():
        coverage += [f"modes.{name}: {e}" for e in daily_coverage_errors(c_arms, window)]
    if coverage:
        raise HTTPException(status_code=422, detail={"errors": coverage})
    sensitivity = None
    corner_evals: dict[str, dict[str, Any]] | None
    mode_verdicts: dict[str, Any] | None
    if corner_arms is not None:
        corner_evals = {name: evaluate_arms(a, thresholds) for name, a in corner_arms.items()}
        mode_verdicts = {name: e["verdict"] for name, e in corner_evals.items()}
        combined = combine_mode_verdicts(mode_verdicts)
        ref = reference_corner(cast(dict[str, Any], posted.modes), posted.arms)
        evaluation = dict(corner_evals[ref], verdict=combined, mode_verdicts=mode_verdicts)
        if len(set(mode_verdicts.values())) > 1:
            sensitivity = corner_sensitivity_label(mode_verdicts)
            evaluation["reasons"] = [
                f"{sensitivity}: " + ", ".join(f"{n} {v}" for n, v in mode_verdicts.items())
            ] + list(evaluation["reasons"])
        evaluation["corner_sensitivity"] = sensitivity
    else:
        corner_evals = mode_verdicts = None
        evaluation = dict(evaluate_arms(arms, thresholds), mode_verdicts=None, corner_sensitivity=None)
    return {
        "arms": arms,
        "corner_arms": corner_arms,
        "corner_evals": corner_evals,
        "mode_verdicts": mode_verdicts,
        "evaluation": evaluation,
        "sensitivity": sensitivity,
    }


def _strip_daily(arms: dict[str, Any]) -> dict[str, Any]:
    return {
        arm: {seg: {k: v for k, v in m.items() if k != "daily"} for seg, m in segs.items()}
        for arm, segs in arms.items()
    }


def _result_body(
    experiment_id: str,
    result_id: str,
    phase: str,
    window: dict[str, Any],
    posted: RunnerResult,
    ev: dict[str, Any],
    *,
    provisional: bool,
    provisional_reasons: list[str],
    fidelity: dict[str, Any],
    name: str,
) -> dict[str, Any]:
    arms, evaluation, corner_arms = ev["arms"], ev["evaluation"], ev["corner_arms"]
    base_full = {k: v for k, v in arms["baseline"]["full"].items() if k != "daily"}
    var_full = {k: v for k, v in arms["variant"]["full"].items() if k != "daily"}
    limitations = assess_limitations(
        is_bar_modeled=posted.label == "BAR_MODELED",
        volume_approximated=False,
        no_intraday_capital_reuse=False,
        sample_size=min(base_full["n_trades"], var_full["n_trades"]),
        out_of_sample=True,
    )
    result = {
        "result_id": result_id,
        "experiment_id": experiment_id,
        "source_type": "HISTORICAL_REPLAY",
        "baseline_metrics": base_full,
        "variant_metrics": var_full,
        "comparison": compare_experiments(base_full, var_full, sorted(base_full)),
        "limitations": limitations + [c for c in BACKTEST_CAVEATS if c not in limitations],
        "acceptance_met": evaluation["verdict"] == "IMPROVED" and not provisional,
        "phase": phase,
        "window": window,
        "arms": _strip_daily(arms),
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
        "provisional_reasons": provisional_reasons,
        "fidelity": fidelity,
        "mode_arms": ({m: _strip_daily(a) for m, a in corner_arms.items()} if corner_arms is not None else None),
        "mode_evaluations": ev["corner_evals"],
        "mode_verdicts": ev["mode_verdicts"],
        "mode_daily_digests": (
            {m: daily_digest(a) for m, a in corner_arms.items()} if corner_arms is not None else None
        ),
        "claim_id": posted.claim_id,
        "model_id": "deterministic",
        "produced_by": name,
    }
    if posted.live_trades is not None:
        result["live_trades"] = posted.live_trades.model_dump(mode="json")
    return result


def _common_provisional(
    posted: RunnerResult, fidelity: dict[str, Any], param_ok: dict[str, bool] | None, overridden: Any, has_corners: bool
) -> list[str]:
    """Fidelity (v1.6 per-parameter gating), engine provenance and corner availability."""
    reasons = fidelity_provisional_reasons(fidelity, param_ok, overridden)
    if not is_clean_engine_ref(posted.engine_ref):
        reasons.append("engine_ref not clean")
    if not has_corners:
        reasons.append(AMBIGUITY_UNAVAILABLE)
    if not is_valid_engine_digest(posted.engine_digest):
        reasons.append("engine_digest missing")
    return reasons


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
        raise HTTPException(
            status_code=422, detail=f"phase {posted.phase.value!r} does not match the claimed phase {phase!r}"
        )
    if phase == "forward":
        return await _forward_result(experiment_id, exp, posted, name)
    if posted.catalog_version != exp.get("catalog_version"):
        raise HTTPException(
            status_code=422,
            detail=f"catalog_version {posted.catalog_version!r} is not the experiment's {exp.get('catalog_version')!r}",
        )
    plan = exp.get("evaluation_plan") or {}
    if not plan.get(phase):
        raise HTTPException(status_code=409, detail=f"experiment has no {phase} window in its evaluation plan")
    # The plan's thresholds, never current config.
    ev = _evaluate_posted(posted, plan[phase], plan["thresholds"], plan.get("required_corners"))
    evaluation = ev["evaluation"]
    # Engine fidelity stamped at claim time (missing → partial, fail closed); v1.6: only gaps
    # affecting "all" or an overridden parameter (fidelity_ok=false) make it provisional.
    fidelity = normalize_fidelity(plan.get("fidelity"))
    overridden = changed_params(exp.get("variant"))
    provisional_reasons = _common_provisional(
        posted, fidelity, plan.get("param_fidelity"), overridden, ev["corner_arms"] is not None
    )
    engine_digest_ok = is_valid_engine_digest(posted.engine_digest)
    # Replication must run the same engine code (engine_digest, not engine_ref — v1.4) on the
    # same baseline as the primary.
    replication_blockers: list[str] = []
    if phase == "replication":
        if posted.engine_digest != plan.get("primary_engine_digest"):
            replication_blockers.append("engine changed (engine_digest differs from the primary's)")
        if posted.baseline_digest != plan.get("baseline_digest"):
            replication_blockers.append("baseline changed (baseline_digest differs from the primary's)")
    provisional = bool(provisional_reasons or replication_blockers)
    result = _result_body(
        experiment_id,
        f"{experiment_id}-{phase}",
        phase,
        plan[phase],
        posted,
        ev,
        provisional=provisional,
        provisional_reasons=provisional_reasons + replication_blockers,
        fidelity=fidelity,
        name=name,
    )
    try:
        out = await _loop().record_result(
            experiment_id,
            claim_id=posted.claim_id,
            phase=phase,
            result=result,
            verdict=evaluation["verdict"],
            provisional_gaps=provisional_reasons or None,
            replication_blockers=replication_blockers or None,
            mode_verdicts=ev["mode_verdicts"],
            plan_pins={
                "primary_engine_ref": posted.engine_ref,
                "baseline_digest": posted.baseline_digest,
                "primary_engine_digest": posted.engine_digest if engine_digest_ok else None,
            }
            if phase == "primary"
            else None,
            sensitivity=ev["sensitivity"],
        )
    except (ConflictError, LifecycleError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    payload = {
        "created": out["created"],
        "result_id": result["result_id"],
        "phase": phase,
        "verdict": evaluation["verdict"],
        "evaluation": evaluation,
        "status": out["status"],
        "provisional": provisional,
        "provisional_reasons": result["provisional_reasons"],
        "fidelity": fidelity,
        "mode_verdicts": ev["mode_verdicts"],
    }
    return payload if out["created"] else JSONResponse(status_code=200, content=payload)


def forward_transition(
    evaluation: dict[str, Any], corner_evals: dict[str, Any] | None, *, days: int, min_days: int, provisional: bool
) -> tuple[str | None, str]:
    """v1.7 forward verdict rule → (transition, reason).

    Before ``min_days`` trading days, or provisional (fidelity gap on a promoted parameter,
    unclean engine provenance, no corners): informational only (None). Otherwise WORSE at
    every corner (combined WORSE: Δ <= −min_delta, mean daily difference < 0, paired p <
    max_p at each corner) → REVERSAL_PROPOSED; IMPROVED, or NO_EFFECT with a non-negative
    full-window Δexpectancy_r at every corner → FORWARD_CONFIRMED; anything else keeps
    monitoring (None)."""
    verdict = evaluation["verdict"]
    if days < min_days:
        return None, f"informational: {days} of {min_days} forward trading days"
    if provisional:
        return None, f"informational: forward verdict {verdict} is provisional"
    evals_all = list((corner_evals or {}).values()) or [evaluation]
    if verdict == "WORSE":
        # WORSE already requires the trade minimums at each corner; checked again here because a
        # revert proposal on a handful of trades must be impossible.
        if not all(e["checks"]["enough_trades"] and e["checks"]["enough_oos_trades"] for e in evals_all):
            return None, "forward verdict WORSE without enough trades at every corner — monitoring continues"
        return "REVERSAL_PROPOSED", "WORSE at every corner — revert proposed"
    if verdict == "IMPROVED":
        return "FORWARD_CONFIRMED", "IMPROVED at every corner"
    evals = list((corner_evals or {}).values()) or [evaluation]
    if verdict == "NO_EFFECT" and all(e["delta_expectancy_r"]["full"] >= 0 for e in evals):
        return "FORWARD_CONFIRMED", "NO_EFFECT with non-negative Δexpectancy_r at every corner"
    return None, f"forward verdict {verdict} — monitoring continues"


async def _forward_result(experiment_id: str, exp: dict[str, Any], posted: RunnerResult, name: str):
    fstate = exp.get("forward_state") or {}
    claim = fstate.get("claim") or {}
    if exp.get("claim_id") is None or not claim:
        raise HTTPException(status_code=409, detail="no active forward claim")
    if posted.catalog_version != claim.get("catalog_version"):
        raise HTTPException(
            status_code=422,
            detail=f"catalog_version {posted.catalog_version!r} is not the "
            f"forward claim's {claim.get('catalog_version')!r}",
        )
    window = claim["window"]
    ev = _evaluate_posted(posted, window, claim["thresholds"], claim.get("required_corners"))
    evaluation = ev["evaluation"]
    fidelity = normalize_fidelity(claim.get("fidelity"))
    provisional_reasons = _common_provisional(
        posted,
        fidelity,
        claim.get("param_fidelity"),
        (claim.get("playbook") or {}).get("set") or claim.get("variant_overrides") or {},
        ev["corner_arms"] is not None,
    )
    days = int(window["trading_days"])
    min_days = int(claim.get("min_days") or settings.EXPERIMENT_FORWARD_MIN_DAYS)
    transition, reason = forward_transition(
        evaluation, ev["corner_evals"], days=days, min_days=min_days, provisional=bool(provisional_reasons)
    )
    evaluation["forward"] = {
        "days": days,
        "min_days": min_days,
        "actionable": days >= min_days and not provisional_reasons,
        "transition": transition,
        "reason": reason,
        "baseline_overrides": claim.get("baseline_overrides"),
        "variant_overrides": claim.get("variant_overrides"),
    }
    result = _result_body(
        experiment_id,
        f"{experiment_id}-forward-{window['end']}",
        "forward",
        window,
        posted,
        ev,
        provisional=bool(provisional_reasons),
        provisional_reasons=provisional_reasons,
        fidelity=fidelity,
        name=name,
    )
    result["acceptance_met"] = transition == "FORWARD_CONFIRMED"
    try:
        out = await _loop().record_forward_result(
            experiment_id,
            claim_id=posted.claim_id,
            result=result,
            verdict=evaluation["verdict"],
            mode_verdicts=ev["mode_verdicts"],
            transition=transition,
            days=days,
        )
    except (ConflictError, LifecycleError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    payload = {
        "created": out["created"],
        "result_id": result["result_id"],
        "phase": "forward",
        "verdict": evaluation["verdict"],
        "evaluation": evaluation,
        "status": out["status"],
        "forward": evaluation["forward"],
        "provisional": bool(provisional_reasons),
        "provisional_reasons": provisional_reasons,
        "fidelity": fidelity,
        "mode_verdicts": ev["mode_verdicts"],
    }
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
        return await _loop().record_failure(
            experiment_id, posted.claim_id, posted.error, settings.EXPERIMENT_MAX_ATTEMPTS
        )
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
        overrides = changed_params(variant)
        catalog = await loop.catalog_by_version(exp.get("catalog_version") or "") or {}
        params = {p["name"]: p for p in catalog.get("params") or []}
        results = await loop.results([exp.get("primary_result_id"), exp.get("replication_result_id")])
        items.append(
            {
                "experiment_id": exp["experiment_id"],
                "status": exp["status"],
                "hypothesis": exp["hypothesis"],
                "variant": variant,
                "current_values": {k: params.get(k, {}).get("current") for k in overrides},
                "parameter_descriptions": {k: params.get(k, {}).get("description") for k in overrides},
                "engine_ref": catalog.get("engine_ref"),
                "evaluation_plan": exp.get("evaluation_plan"),
                "primary_result": results.get(exp.get("primary_result_id") or ""),
                "replication_result": results.get(exp.get("replication_result_id") or ""),
                "pr_url": exp.get("pr_url"),
                "caveats": BACKTEST_CAVEATS,
                "producer_run_id": exp.get("producer_run_id"),
            }
        )
    return {"items": items, "count": len(items)}


REVERT_MARKER = "alt-agi-experiment-revert"


@router.get("/reversals")
async def list_reversals(_auth=Depends(require_token)) -> dict:
    """REVERSAL_PROPOSED / REVERSAL_PR_OPENED experiments (v1.7) with everything a revert PR
    needs: the promoted values to revert, the old values to restore, the promotion PR, the
    forward results that triggered it and the PR marker. The promoter opens the PR; nothing
    is ever merged by automation."""
    loop = _loop()
    items = []
    for exp in await loop.list(statuses=["REVERSAL_PROPOSED", "REVERSAL_PR_OPENED"], limit=200):
        fstate = exp.get("forward_state") or {}
        history = fstate.get("history") or []
        results = await loop.results([exp.get("forward_result_id")])
        items.append(
            {
                "experiment_id": exp["experiment_id"],
                "status": exp["status"],
                "hypothesis": exp["hypothesis"],
                "variant": exp.get("variant"),
                "promoted_values": fstate.get("new_values"),
                "revert_to": fstate.get("old_values"),
                "promotion_pr_url": exp.get("pr_url"),
                "promoted_at": exp.get("promoted_at"),
                "forward_verdict": exp.get("forward_verdict"),
                "forward_mode_verdicts": exp.get("forward_mode_verdicts"),
                "forward_days": exp.get("forward_days"),
                "forward_result": results.get(exp.get("forward_result_id") or ""),
                "forward_history": history,
                "reversal_pr_url": exp.get("reversal_pr_url"),
                "marker": f"{REVERT_MARKER}: {exp['experiment_id']}",
                "status_reasons": exp.get("status_reasons"),
                "caveats": BACKTEST_CAVEATS,
            }
        )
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
    return JSONResponse(
        status_code=201 if out["created"] else 200,
        content={**out, "experiment_id": experiment_id, "pr_url": posted.pr_url},
    )


@router.post("/{experiment_id}/promotion-status")
async def record_promotion_status(experiment_id: str, body: dict[str, Any], principal=Depends(require_token)):
    name = _require_role(principal, promoter_principals(), "experiment-promoter")
    try:
        posted = PromotionStatusUpdate.model_validate(body)
    except ValidationError as exc:
        raise _validation_422(exc) from None
    out = await _transition(_loop().set_pr_state(experiment_id, posted.pr_url, posted.state, name))
    return {**out, "experiment_id": experiment_id}


@router.post("/{experiment_id}/reversal-pr")
async def record_reversal_pr(experiment_id: str, body: dict[str, Any], principal=Depends(require_token)):
    """Promoter only: REVERSAL_PROPOSED → REVERSAL_PR_OPENED (the revert PR it opened)."""
    name = _require_role(principal, promoter_principals(), "experiment-promoter")
    try:
        posted = PromotionPR.model_validate(body)
    except ValidationError as exc:
        raise _validation_422(exc) from None
    out = await _transition(_loop().set_reversal_pr(experiment_id, posted.pr_url, name))
    return JSONResponse(
        status_code=201 if out["created"] else 200,
        content={**out, "experiment_id": experiment_id, "pr_url": posted.pr_url},
    )


@router.post("/{experiment_id}/reversal-status")
async def record_reversal_status(experiment_id: str, body: dict[str, Any], principal=Depends(require_token)):
    """Promoter only: revert PR merged → REVERTED; closed unmerged → MONITORING resumes."""
    name = _require_role(principal, promoter_principals(), "experiment-promoter")
    try:
        posted = PromotionStatusUpdate.model_validate(body)
    except ValidationError as exc:
        raise _validation_422(exc) from None
    out = await _transition(_loop().set_reversal_state(experiment_id, posted.pr_url, posted.state, name))
    return {**out, "experiment_id": experiment_id}


@router.post("/{experiment_id}/promotion")
async def admin_promotion_override(experiment_id: str, body: dict[str, Any], principal=Depends(require_token)) -> dict:
    """Admin override (admin scope, admin_audit_log): REJECTED only."""
    try:
        posted = AdminPromotionDecision.model_validate(body)
    except ValidationError as exc:
        raise _validation_422(exc) from None
    out = await _transition(
        _loop().admin_reject(experiment_id, posted.reference, getattr(principal, "name", "unknown"))
    )
    return {**out, "experiment_id": experiment_id}


# ── results (free-form, agent / researcher) ──────────────────────────────────


@router.post("/{experiment_id}/results", status_code=201)
async def add_experiment_result(experiment_id: str, body: dict[str, Any], _auth=Depends(require_token)) -> dict:
    repo = _repo()
    spec = await repo.get_spec(experiment_id)
    if spec is None:
        raise HTTPException(status_code=404, detail=f"Experiment {experiment_id!r} not found")

    result_id = body.get("result_id")
    if not result_id:
        raise HTTPException(status_code=422, detail="result_id required")
    if str(result_id).endswith(RESERVED_RESULT_SUFFIXES) or _FORWARD_RESULT_ID.search(str(result_id)):
        # Runner results are stored as <experiment_id>-primary / -replication; a client id
        # with that suffix could squat another experiment's slot.
        raise HTTPException(
            status_code=422,
            detail="result ids ending in -primary / -replication / -forward-<date> are reserved for runner results",
        )

    errors: list[str] = []
    source_type = body.get("source_type") or ""
    valid_source_types = {st.value for st in SourceType}
    if source_type not in valid_source_types:
        errors.append(f"source_type must be one of {sorted(valid_source_types)}, got {source_type!r}")
    elif not _result_visible(_auth, source_type):
        raise HTTPException(
            status_code=403,
            detail={
                "error": "ENVIRONMENT_FORBIDDEN",
                "principal": getattr(_auth, "name", None),
                "detail": f"{source_type} results are outside this principal's environments",
            },
        )
    if body.get("experiment_id") not in (None, experiment_id):
        errors.append(f"body experiment_id {body.get('experiment_id')!r} does not match path {experiment_id!r}")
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
        producer=getattr(_auth, "name", None),
        model_id=body.get("model_id"),
        producer_run_id=body.get("producer_run_id"),
    )
    errors += prov or await grounding_errors(
        producer=getattr(_auth, "name", None),
        producer_run_id=body.get("producer_run_id"),
        kind="experiment_result",
        body=body,
    )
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
_FORWARD_RESULT_ID = re.compile(r"-forward-\d{4}-\d{2}-\d{2}$")

STATUS_VALUES = frozenset(s.value for s in ExperimentStatus)


@router.get("")
async def list_experiments(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    status: str | None = Query(
        None, description="Comma-separated lifecycle statuses (QUEUED, RUNNING, EVALUATED, PROMOTABLE, ...)"
    ),
    _auth=Depends(require_token),
) -> dict:
    statuses = [s.strip().upper() for s in status.split(",") if s.strip()] if status else None
    bad = [s for s in statuses or [] if s not in STATUS_VALUES]
    if bad:
        raise HTTPException(status_code=422, detail=f"unknown status {bad}; one of {sorted(STATUS_VALUES)}")
    loop = _loop()
    rows = await loop.list(statuses=statuses, limit=limit, offset=offset)
    return {"items": rows, "count": len(rows), "queue": await loop.queue_state(settings.EXPERIMENT_MAX_QUEUED)}


PROOF_FORMATS = ("json", "markdown")


async def _proposing_run(run_id: str | None) -> dict[str, Any] | None:
    if not run_id:
        return None
    from alt_agi.storage.agent_runs import AgentRunRepo  # noqa: PLC0415

    return await AgentRunRepo(get_duck()).get(run_id)


async def _hypothesis_disclosure(card: dict[str, Any], run: dict[str, Any] | None = None) -> tuple[bool, str]:
    """(show the hypothesis in markdown?, withheld line). The markdown goes into PUBLIC PR
    bodies: the proposer's free text is shown only when the proposing agent run read no
    non-public evidence (``run_exposure``). Fail closed: no run id, an unknown run, a
    copilot run (its untrusted_user_request text is an operator's private request), or a
    run that read account data → withheld (the JSON card, authenticated, keeps it)."""
    from alt_agi.agent_tier.evidence import run_exposure  # noqa: PLC0415
    from alt_agi.agent_tier.service import COPILOT_SKILLS, COPILOT_TRIGGER  # noqa: PLC0415

    exp_id = quote(str(card["identity"]["experiment_id"]), safe="")
    tail = f"; full text: GET /v1/experiments/{exp_id}/proof (authenticated)"
    proposer = card["identity"]["proposer"]
    if not proposer["producer_run_id"]:
        return False, "Agent rationale withheld (no proposing agent run is recorded)" + tail
    if not proposer["run_found"]:
        return False, "Agent rationale withheld (the proposing run is unknown)" + tail
    if (
        (run or {}).get("trigger") == COPILOT_TRIGGER
        or (run or {}).get("skill") in COPILOT_SKILLS
        or proposer.get("skill") in COPILOT_SKILLS
    ):
        return False, "Agent rationale withheld (proposed by a copilot run from a private request)" + tail
    if (await run_exposure(proposer["producer_run_id"])).read_non_public:
        return False, "Agent rationale withheld (the proposing run read account data)" + tail
    return True, ""


@router.get("/{experiment_id}/proof")
async def get_experiment_proof(
    experiment_id: str,
    format: str = Query("json", description="json (ExperimentProofCard) | markdown (PR body)"),
    _auth=Depends(require_token),
):
    """The experiment's proof card — read-only and deterministic (no LLM): stored lifecycle,
    plan, runner results (same visibility rule as GET /v1/experiments/{id}), the catalog of
    its version and the proposing run. Bounded: one experiment, its primary / replication
    and at most the latest 10 forward results. ``format=markdown`` renders the same card for
    a (public) PR body: server-computed fields only, proposer text only from a public-only
    run, the card digest included."""
    if format not in PROOF_FORMATS:
        raise HTTPException(status_code=422, detail=f"format must be one of {list(PROOF_FORMATS)}")
    loop = _loop()
    exp = await loop.get(experiment_id)
    if exp is None:
        raise HTTPException(status_code=404, detail=f"Experiment {experiment_id!r} not found")
    ids = [exp.get("primary_result_id"), exp.get("replication_result_id"), *forward_result_ids(exp)]
    results = {
        rid: r
        for rid, r in (await loop.results([i for i in ids if i])).items()
        if _result_visible(_auth, r.get("source_type")) and r.get("experiment_id") == experiment_id
    }
    catalog = await loop.catalog_by_version(exp["catalog_version"]) if exp.get("catalog_version") else None
    run = await _proposing_run(exp.get("producer_run_id") or (exp.get("spec") or {}).get("producer_run_id"))
    card = build_card(exp, results, catalog, run, caveats=BACKTEST_CAVEATS, generated_at=datetime.now(UTC).isoformat())
    digest = card["provenance"]["content_digest"]
    if format == "markdown":
        show, withheld = await _hypothesis_disclosure(card, run)
        return Response(
            content=render_markdown(card, show_hypothesis=show, withheld_reason=withheld),
            media_type="text/markdown; charset=utf-8",
            headers={"X-Proof-Card-Digest": digest},
        )
    return JSONResponse(content=card, headers={"X-Proof-Card-Digest": digest})


@router.get("/{experiment_id}")
async def get_experiment(experiment_id: str, _auth=Depends(require_token)) -> dict:
    spec = await _loop().get(experiment_id)
    if spec is None:
        raise HTTPException(status_code=404, detail=f"Experiment {experiment_id!r} not found")
    results = [r for r in await _repo().list_results(experiment_id) if _result_visible(_auth, r.get("source_type"))]
    return {"spec": spec, "results": results}
