"""Promotion and reversal lifecycle (promoter callbacks, admin override, read lists).

PROMOTABLE → PR_OPENED → MONITORING (merged; ``promoted_at``) | REJECTED; v1.7
REVERSAL_PROPOSED → REVERSAL_PR_OPENED → REVERTED (merged) | MONITORING (closed). The
promoter opens PRs; nothing is ever merged by automation.
"""

from __future__ import annotations

from collections.abc import Awaitable
from typing import Any

from alt_agi.analytics.experiment_eval import changed_params
from alt_agi.contracts.errors import NotFound
from alt_agi.contracts.experiments import AdminPromotionDecision, PromotionPR, PromotionStatusUpdate
from alt_agi.services.experiments.common import BACKTEST_CAVEATS, loop, parse_model, require_promoter
from alt_agi.storage.experiment_loop import ExperimentLoopRepo

REVERT_MARKER = "alt-agi-experiment-revert"


async def _promotion_item(repo: ExperimentLoopRepo, exp: dict[str, Any]) -> dict[str, Any]:
    variant = exp.get("variant") or {}
    overrides = changed_params(variant)
    catalog = await repo.catalog_by_version(exp.get("catalog_version") or "") or {}
    params = {p["name"]: p for p in catalog.get("params") or []}
    results = await repo.results([exp.get("primary_result_id"), exp.get("replication_result_id")])
    return {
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


async def list_promotions() -> dict[str, Any]:
    repo = loop()
    exps = await repo.list(statuses=["PROMOTABLE", "PR_OPENED"], limit=200)
    items = [await _promotion_item(repo, exp) for exp in exps]
    return {"items": items, "count": len(items)}


async def _reversal_item(repo: ExperimentLoopRepo, exp: dict[str, Any]) -> dict[str, Any]:
    fstate = exp.get("forward_state") or {}
    results = await repo.results([exp.get("forward_result_id")])
    return {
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
        "forward_history": fstate.get("history") or [],
        "reversal_pr_url": exp.get("reversal_pr_url"),
        "marker": f"{REVERT_MARKER}: {exp['experiment_id']}",
        "status_reasons": exp.get("status_reasons"),
        "caveats": BACKTEST_CAVEATS,
    }


async def list_reversals() -> dict[str, Any]:
    repo = loop()
    exps = await repo.list(statuses=["REVERSAL_PROPOSED", "REVERSAL_PR_OPENED"], limit=200)
    items = [await _reversal_item(repo, exp) for exp in exps]
    return {"items": items, "count": len(items)}


async def _transition(coro: Awaitable[dict[str, Any]]) -> dict[str, Any]:
    try:
        return await coro
    except KeyError:
        raise NotFound(detail="Experiment not found") from None
    # LifecycleError -> 409 (alt_agi.api.errors)


async def record_promotion_pr(experiment_id: str, body: dict[str, Any], principal: Any) -> dict[str, Any]:
    """Promoter only: PROMOTABLE → PR_OPENED. ``created`` decides 201 vs 200."""
    name = require_promoter(principal)
    posted = parse_model(PromotionPR, body)
    out = await _transition(loop().set_pr(experiment_id, posted.pr_url, name))
    return {**out, "experiment_id": experiment_id, "pr_url": posted.pr_url}


async def record_promotion_status(experiment_id: str, body: dict[str, Any], principal: Any) -> dict[str, Any]:
    name = require_promoter(principal)
    posted = parse_model(PromotionStatusUpdate, body)
    out = await _transition(loop().set_pr_state(experiment_id, posted.pr_url, posted.state, name))
    return {**out, "experiment_id": experiment_id}


async def record_reversal_pr(experiment_id: str, body: dict[str, Any], principal: Any) -> dict[str, Any]:
    """Promoter only: REVERSAL_PROPOSED → REVERSAL_PR_OPENED. ``created`` decides 201 vs 200."""
    name = require_promoter(principal)
    posted = parse_model(PromotionPR, body)
    out = await _transition(loop().set_reversal_pr(experiment_id, posted.pr_url, name))
    return {**out, "experiment_id": experiment_id, "pr_url": posted.pr_url}


async def record_reversal_status(experiment_id: str, body: dict[str, Any], principal: Any) -> dict[str, Any]:
    name = require_promoter(principal)
    posted = parse_model(PromotionStatusUpdate, body)
    out = await _transition(loop().set_reversal_state(experiment_id, posted.pr_url, posted.state, name))
    return {**out, "experiment_id": experiment_id}


async def admin_reject(experiment_id: str, body: dict[str, Any], principal: Any) -> dict[str, Any]:
    """Admin override (admin scope, admin_audit_log): REJECTED only."""
    posted = parse_model(AdminPromotionDecision, body)
    out = await _transition(loop().admin_reject(experiment_id, posted.reference, getattr(principal, "name", "unknown")))
    return {**out, "experiment_id": experiment_id}
