"""POST /v1/experiments/claim — FIFO claims for the runner (primary / replication / forward)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any, cast

from alt_agi.analytics.experiment_eval import segment_dates
from alt_agi.config import settings
from alt_agi.contracts.errors import ValidationFailed
from alt_agi.contracts.experiments import ExperimentPhase
from alt_agi.services.experiments.common import loop, require_runner

DEFAULT_CLAIM_PHASES = frozenset({"primary", "replication"})


def _forward_meta(exp: dict[str, Any], claim: dict[str, Any], window: dict[str, Any] | None) -> dict[str, Any]:
    days = (window or {}).get("trading_days")
    return {
        "promoted_at": exp.get("promoted_at"),
        "days": days,
        "min_days": claim.get("min_days"),
        "informational": (days or 0) < (claim.get("min_days") or 0),
        "catalog_current": claim.get("catalog_current"),
        "engine_ref": claim.get("engine_ref"),
        "thresholds": claim.get("thresholds"),
        "fidelity": claim.get("fidelity"),
        "param_fidelity": claim.get("param_fidelity"),
        "data_dir_note": "forward bars go to the runner's FORWARD_DATA_DIR, never backtest_data/",
    }


def forward_claim_payload(exp: dict[str, Any]) -> dict[str, Any]:
    """v1.7 FORWARD claim: baseline = the old values, variant = the promoted values, both
    applied to the CURRENT base preset / catalog / engine, over the trading days since the
    promotion (same result shape as primary / replication, ``phase: "forward"``)."""
    fstate = exp.get("forward_state") or {}
    claim = fstate.get("claim") or {}
    window = claim.get("window")
    base_preset = (exp.get("variant") or {}).get("base_preset") or "production"
    playbook = {"playbook": claim["playbook"]} if claim.get("playbook") else {}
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
            **playbook,
        },
        "baseline": {"base_preset": base_preset, "overrides": claim.get("baseline_overrides") or {}},
        "forward": _forward_meta(exp, claim, window),
        "attempt": int(fstate.get("attempts") or 0) + 1,
        "experiment": {k: v for k, v in exp.items() if k != "claim_id"},
    }


def forward_cfg() -> dict[str, Any]:
    return {
        "every_days": settings.EXPERIMENT_FORWARD_EVERY_DAYS,
        "confirmed_every_days": settings.EXPERIMENT_FORWARD_CONFIRMED_EVERY_DAYS,
        "min_days": settings.EXPERIMENT_FORWARD_MIN_DAYS,
        "min_trades": settings.EXPERIMENT_FORWARD_MIN_TRADES,
        "min_oos_trades": settings.EXPERIMENT_FORWARD_MIN_OOS_TRADES,
    }


def claim_payload(exp: dict[str, Any]) -> dict[str, Any]:
    plan = exp.get("evaluation_plan") or {}
    phase = exp.get("phase") or "primary"
    if phase == "forward":
        return forward_claim_payload(exp)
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


def _valid_phases(phases: Any, known: set[str]) -> bool:
    return (
        isinstance(phases, list)
        and bool(phases)
        and len(phases) <= len(known)
        and all(isinstance(p, str) and p in known for p in phases)
    )


def claim_phases(body: Any) -> frozenset[str]:
    """The phases a runner can run: body ``{"phases": [...]}``; absent → primary + replication."""
    if body is None or (isinstance(body, dict) and body.get("phases") is None and not set(body) - {"phases"}):
        return DEFAULT_CLAIM_PHASES
    known = {p.value for p in ExperimentPhase}
    phases = body.get("phases") if isinstance(body, dict) else None
    if not isinstance(body, dict) or set(body) - {"phases"} or not _valid_phases(phases, known):
        raise ValidationFailed(
            detail={"errors": [f'body must be {{"phases": [...]}} with a non-empty subset of {sorted(known)}']},
        )
    return frozenset(cast(list[str], phases))


async def claim(body: Any, principal: Any) -> dict[str, Any] | None:
    """The next claim payload, or None when nothing is claimable (204)."""
    name = require_runner(principal)
    phases = claim_phases(body)
    exp = await loop().claim(
        principal=name,
        ttl=timedelta(hours=settings.EXPERIMENT_CLAIM_TTL_HOURS),
        max_attempts=settings.EXPERIMENT_MAX_ATTEMPTS,
        forward=forward_cfg() if "forward" in phases else None,
        phases=sorted(phases - {"forward"}),
    )
    return None if exp is None else claim_payload(exp)
