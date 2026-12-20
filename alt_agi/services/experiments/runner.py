"""Runner callbacks: POST /v1/experiments/{id}/runner-result and /runner-failure.

IMPROVED primary → automatic replication on a non-overlapping window → PROMOTABLE |
NOT_REPLICATED; v1.7 forward windows → FORWARD_CONFIRMED | REVERSAL_PROPOSED.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from alt_agi.analytics.experiment_eval import changed_params, trial_corrected_max_p
from alt_agi.config import settings
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.experiment_trials import trials_on_window
from alt_agi.contracts.errors import Conflict, NotFound, ValidationFailed
from alt_agi.contracts.experiments import RunnerFailure, RunnerResult, is_valid_engine_digest, normalize_fidelity
from alt_agi.services.experiments.common import loop, parse_model, require_runner
from alt_agi.services.experiments.evaluation import ResultContext, common_provisional, evaluate_posted, result_body


@dataclass(frozen=True)
class RunnerOutcome:
    """``created`` False → the router answers 200 instead of 201 (idempotent replay)."""

    payload: dict[str, Any]
    created: bool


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
        return _worse_transition(evals_all)
    if verdict == "IMPROVED":
        return "FORWARD_CONFIRMED", "IMPROVED at every corner"
    if verdict == "NO_EFFECT" and all(e["delta_expectancy_r"]["full"] >= 0 for e in evals_all):
        return "FORWARD_CONFIRMED", "NO_EFFECT with non-negative Δexpectancy_r at every corner"
    return None, f"forward verdict {verdict} — monitoring continues"


def _worse_transition(evals_all: list[dict[str, Any]]) -> tuple[str | None, str]:
    # WORSE already requires the trade minimums at each corner; checked again here because a
    # revert proposal on a handful of trades must be impossible.
    if not all(e["checks"]["enough_trades"] and e["checks"]["enough_oos_trades"] for e in evals_all):
        return None, "forward verdict WORSE without enough trades at every corner — monitoring continues"
    return "REVERSAL_PROPOSED", "WORSE at every corner — revert proposed"


async def _claimed_experiment(experiment_id: str, posted: RunnerResult) -> tuple[dict[str, Any], str]:
    exp = await loop().get(experiment_id, include_claim=True)
    if exp is None:
        raise NotFound(detail=f"Experiment {experiment_id!r} not found")
    phase = exp.get("phase") or "primary"
    if posted.phase is not None and posted.phase.value != phase:
        raise ValidationFailed(detail=f"phase {posted.phase.value!r} does not match the claimed phase {phase!r}")
    return exp, phase


def _replication_blockers(phase: str, posted: RunnerResult, plan: dict[str, Any]) -> list[str]:
    """Replication must run the same engine code (engine_digest, not engine_ref — v1.4) on
    the same baseline as the primary."""
    blockers: list[str] = []
    if phase == "replication":
        if posted.engine_digest != plan.get("primary_engine_digest"):
            blockers.append("engine changed (engine_digest differs from the primary's)")
        if posted.baseline_digest != plan.get("baseline_digest"):
            blockers.append("baseline changed (baseline_digest differs from the primary's)")
    return blockers


def _plan_for_phase(exp: dict[str, Any], posted: RunnerResult, phase: str) -> dict[str, Any]:
    if posted.catalog_version != exp.get("catalog_version"):
        raise ValidationFailed(
            detail=f"catalog_version {posted.catalog_version!r} is not the experiment's {exp.get('catalog_version')!r}",
        )
    plan = exp.get("evaluation_plan") or {}
    if not plan.get(phase):
        raise Conflict(detail=f"experiment has no {phase} window in its evaluation plan")
    return plan


def _plan_pins(phase: str, posted: RunnerResult) -> dict[str, Any] | None:
    if phase != "primary":
        return None
    return {
        "primary_engine_ref": posted.engine_ref,
        "baseline_digest": posted.baseline_digest,
        "primary_engine_digest": posted.engine_digest if is_valid_engine_digest(posted.engine_digest) else None,
    }


async def _thresholds(experiment_id: str, phase: str, plan: dict[str, Any]) -> dict[str, Any]:
    thresholds = dict(plan["thresholds"])
    if phase != "primary":
        return thresholds
    trials = await trials_on_window(get_duck(), plan["primary"], exclude=experiment_id) + 1
    method = settings.EXPERIMENT_TRIAL_CORRECTION
    thresholds.update(
        trials=trials,
        trial_correction=method,
        improved_max_p=trial_corrected_max_p(float(thresholds["max_p"]), trials, method),
    )
    return thresholds


async def runner_result(experiment_id: str, body: dict[str, Any], principal: Any) -> RunnerOutcome:
    name = require_runner(principal)
    posted = parse_model(RunnerResult, body)
    exp, phase = await _claimed_experiment(experiment_id, posted)
    if phase == "forward":
        return await forward_result(experiment_id, exp, posted, name)
    plan = _plan_for_phase(exp, posted, phase)
    # The plan's thresholds, never current config — plus, for a primary result, the trial
    # correction of the IMPROVED level (variants evaluated on this window, this one included).
    thresholds = await _thresholds(experiment_id, phase, plan)
    ev = evaluate_posted(posted, plan[phase], thresholds, plan.get("required_corners"))
    evaluation = ev["evaluation"]
    # Engine fidelity stamped at claim time (missing → partial, fail closed); v1.6: only gaps
    # affecting "all" or an overridden parameter (fidelity_ok=false) make it provisional.
    fidelity = normalize_fidelity(plan.get("fidelity"))
    overridden = changed_params(exp.get("variant"))
    provisional_reasons = common_provisional(
        posted, fidelity, plan.get("param_fidelity"), overridden, ev["corner_arms"] is not None
    )
    replication_blockers = _replication_blockers(phase, posted, plan)
    provisional = bool(provisional_reasons or replication_blockers)
    ctx = ResultContext(
        experiment_id,
        f"{experiment_id}-{phase}",
        phase,
        plan[phase],
        provisional,
        provisional_reasons + replication_blockers,
        fidelity,
        name,
    )
    result = result_body(ctx, posted, ev)
    out = await loop().record_result(
        experiment_id,
        claim_id=posted.claim_id,
        phase=phase,
        result=result,
        verdict=evaluation["verdict"],
        provisional_gaps=provisional_reasons or None,
        replication_blockers=replication_blockers or None,
        mode_verdicts=ev["mode_verdicts"],
        plan_pins=_plan_pins(phase, posted),
        sensitivity=ev["sensitivity"],
    )  # ConflictError / LifecycleError -> 409 (alt_agi.api.errors)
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
    return RunnerOutcome(payload, out["created"])


def _forward_claim(exp: dict[str, Any], posted: RunnerResult) -> dict[str, Any]:
    claim = (exp.get("forward_state") or {}).get("claim") or {}
    if exp.get("claim_id") is None or not claim:
        raise Conflict(detail="no active forward claim")
    if posted.catalog_version != claim.get("catalog_version"):
        raise ValidationFailed(
            detail=f"catalog_version {posted.catalog_version!r} is not the "
            f"forward claim's {claim.get('catalog_version')!r}",
        )
    return claim


async def forward_result(experiment_id: str, exp: dict[str, Any], posted: RunnerResult, name: str) -> RunnerOutcome:
    claim = _forward_claim(exp, posted)
    window = claim["window"]
    ev = evaluate_posted(posted, window, claim["thresholds"], claim.get("required_corners"))
    evaluation = ev["evaluation"]
    fidelity = normalize_fidelity(claim.get("fidelity"))
    provisional_reasons = common_provisional(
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
    ctx = ResultContext(
        experiment_id,
        f"{experiment_id}-forward-{window['end']}",
        "forward",
        window,
        bool(provisional_reasons),
        provisional_reasons,
        fidelity,
        name,
    )
    result = result_body(ctx, posted, ev)
    result["acceptance_met"] = transition == "FORWARD_CONFIRMED"
    out = await loop().record_forward_result(
        experiment_id,
        claim_id=posted.claim_id,
        result=result,
        verdict=evaluation["verdict"],
        mode_verdicts=ev["mode_verdicts"],
        transition=transition,
        days=days,
    )  # ConflictError / LifecycleError -> 409 (alt_agi.api.errors)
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
    return RunnerOutcome(payload, out["created"])


async def runner_failure(experiment_id: str, body: dict[str, Any], principal: Any) -> dict[str, Any]:
    require_runner(principal)
    posted = parse_model(RunnerFailure, body)
    if await loop().get(experiment_id) is None:
        raise NotFound(detail=f"Experiment {experiment_id!r} not found")
    # LifecycleError -> 409 (alt_agi.api.errors)
    return await loop().record_failure(experiment_id, posted.claim_id, posted.error, settings.EXPERIMENT_MAX_ATTEMPTS)
