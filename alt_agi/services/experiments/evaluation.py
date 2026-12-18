"""Verdicts from posted per-arm metrics — alt-agi never trusts a runner verdict.

``evaluate_posted`` validates daily coverage and every bracket corner against the window,
evaluates each corner with the pure functions in ``analytics.experiment_eval`` and
combines them (a verdict only when every corner agrees); ``result_body`` builds the stored
result document.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, cast

from alt_agi.analytics.experiment_eval import daily_coverage_errors, daily_digest, evaluate_arms
from alt_agi.analytics.research import assess_limitations, compare_experiments
from alt_agi.contracts.core import SourceType
from alt_agi.contracts.errors import ValidationFailed
from alt_agi.contracts.experiments import (
    AMBIGUITY_UNAVAILABLE,
    RunnerResult,
    combine_mode_verdicts,
    corner_sensitivity_label,
    fidelity_provisional_reasons,
    is_clean_engine_ref,
    is_valid_engine_digest,
    reference_corner,
)
from alt_agi.services.experiments.common import BACKTEST_CAVEATS


def _check_required_corners(posted: RunnerResult, required_corners: list[str] | None) -> None:
    if required_corners:
        missing = sorted(set(required_corners) - set(posted.modes or {}))
        if missing:
            raise ValidationFailed(
                detail={"errors": [f"modes must cover the catalog's required_corners; missing {missing}"]},
            )


def _corner_evaluation(
    posted: RunnerResult, corner_arms: dict[str, Any], thresholds: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], str | None]:
    """(evaluation, corner_evals, mode_verdicts, sensitivity) across bracket corners."""
    corner_evals = {name: evaluate_arms(a, thresholds) for name, a in corner_arms.items()}
    mode_verdicts = {name: e["verdict"] for name, e in corner_evals.items()}
    combined = combine_mode_verdicts(mode_verdicts)
    ref = reference_corner(cast(dict[str, Any], posted.modes), posted.arms)
    evaluation = dict(corner_evals[ref], verdict=combined, mode_verdicts=mode_verdicts)
    sensitivity = None
    if len(set(mode_verdicts.values())) > 1:
        sensitivity = corner_sensitivity_label(mode_verdicts)
        evaluation["reasons"] = [
            f"{sensitivity}: " + ", ".join(f"{n} {v}" for n, v in mode_verdicts.items()),
            *evaluation["reasons"],
        ]
    evaluation["corner_sensitivity"] = sensitivity
    return evaluation, corner_evals, mode_verdicts, sensitivity


def evaluate_posted(
    posted: RunnerResult, window: dict[str, Any], thresholds: dict[str, Any], required_corners: list[str] | None = None
) -> dict[str, Any]:
    """Validate the daily coverage of ``arms`` and every posted corner against ``window``
    (422 on any error), evaluate each corner with the same pure functions and combine them
    (v1.5 rule generalised in v1.6: a verdict only when every corner agrees). When the
    catalog declared ``required_corners`` (stamped at claim), every one must be posted (422)."""
    _check_required_corners(posted, required_corners)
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
        raise ValidationFailed(detail={"errors": coverage})
    corner_evals: dict[str, Any] | None = None
    mode_verdicts: dict[str, Any] | None = None
    sensitivity = None
    if corner_arms is not None:
        evaluation, corner_evals, mode_verdicts, sensitivity = _corner_evaluation(posted, corner_arms, thresholds)
    else:
        evaluation = dict(evaluate_arms(arms, thresholds), mode_verdicts=None, corner_sensitivity=None)
    return {
        "arms": arms,
        "corner_arms": corner_arms,
        "corner_evals": corner_evals,
        "mode_verdicts": mode_verdicts,
        "evaluation": evaluation,
        "sensitivity": sensitivity,
    }


def strip_daily(arms: dict[str, Any]) -> dict[str, Any]:
    return {
        arm: {seg: {k: v for k, v in m.items() if k != "daily"} for seg, m in segs.items()}
        for arm, segs in arms.items()
    }


@dataclass(frozen=True)
class ResultContext:
    """Identity and provisional status of one runner result being stored."""

    experiment_id: str
    result_id: str
    phase: str
    window: dict[str, Any]
    provisional: bool
    provisional_reasons: list[str]
    fidelity: dict[str, Any]
    name: str


def _mode_fields(ev: dict[str, Any]) -> dict[str, Any]:
    corner_arms = ev["corner_arms"]
    return {
        "mode_arms": ({m: strip_daily(a) for m, a in corner_arms.items()} if corner_arms is not None else None),
        "mode_evaluations": ev["corner_evals"],
        "mode_verdicts": ev["mode_verdicts"],
        "mode_daily_digests": (
            {m: daily_digest(a) for m, a in corner_arms.items()} if corner_arms is not None else None
        ),
    }


def _engine_fields(posted: RunnerResult) -> dict[str, Any]:
    return {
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
    }


def result_body(ctx: ResultContext, posted: RunnerResult, ev: dict[str, Any]) -> dict[str, Any]:
    arms, evaluation = ev["arms"], ev["evaluation"]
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
        "result_id": ctx.result_id,
        "experiment_id": ctx.experiment_id,
        "source_type": SourceType.HISTORICAL_REPLAY.value,
        "baseline_metrics": base_full,
        "variant_metrics": var_full,
        "comparison": compare_experiments(base_full, var_full, sorted(base_full)),
        "limitations": limitations + [c for c in BACKTEST_CAVEATS if c not in limitations],
        "acceptance_met": evaluation["verdict"] == "IMPROVED" and not ctx.provisional,
        "phase": ctx.phase,
        "window": ctx.window,
        "arms": strip_daily(arms),
        "daily_digest": daily_digest(arms),
        "daily_days": evaluation["paired"]["days"],
        "evaluation": evaluation,
        **_engine_fields(posted),
        "provisional": ctx.provisional,
        "provisional_reasons": ctx.provisional_reasons,
        "fidelity": ctx.fidelity,
        **_mode_fields(ev),
        "claim_id": posted.claim_id,
        "model_id": "deterministic",
        "produced_by": ctx.name,
    }
    if posted.live_trades is not None:
        result["live_trades"] = posted.live_trades.model_dump(mode="json")
    return result


def common_provisional(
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
