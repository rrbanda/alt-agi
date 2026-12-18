"""Experiment proof card — pure, deterministic assembly, readiness and markdown rendering.

Inputs are stored rows only (``ExperimentLoopRepo.get`` / ``results`` /
``catalog_by_version`` and the agent run row); nothing here performs I/O, calls an LLM
or reads configuration, so the same stored data always yields the same card and digest.

Readiness (``compute_readiness``) — ``promotable`` is true iff there is no blocker:
the stored evidence meets every promotion rule (primary AND replication IMPROVED at every
corner, non-provisional, comparable replication, enough trades, clean engine provenance)
and nothing after it withdrew it (rejection, forward WORSE / revert). See ``BLOCKER_TEXT``.
"""

from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import dataclass
from typing import Any

from alt_agi.analytics.experiment_eval import changed_params
from alt_agi.analytics.proof_card_markdown import cell, fenced, render_markdown
from alt_agi.analytics.proof_card_readiness import (
    BLOCKER_TEXT,
    PROMOTABLE_FAMILY,
    PROMOTED_STATUSES,
    compute_readiness,
)
from alt_agi.contracts.experiments import (
    fidelity_provisional_reasons,
    is_clean_engine_ref,
    normalize_fidelity,
    param_fidelity,
)
from alt_agi.contracts.proof_card import ExperimentProofCard

AGENT_RUN_PREFIX = "agr_"
DIGEST_ALGORITHM = (
    "sha256 over canonical JSON (sort_keys, separators=(',', ':'), UTF-8) of the card "
    "without provenance.generated_at and provenance.content_digest"
)
MAX_FORWARD_RESULTS = 10  # forward results shown in full (history lists every window)
REVERT_MARKER = "alt-agi-experiment-revert"

# ── digest ──────────────────────────────────────────────────────────────────


def canonical_json(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode("utf-8")


def card_digest(card: dict[str, Any]) -> str:
    """``sha256:<hex>`` of the card without the volatile provenance fields."""
    body = copy.deepcopy(card)
    prov = dict(body.get("provenance") or {})
    prov.pop("generated_at", None)
    prov.pop("content_digest", None)
    body["provenance"] = prov
    return "sha256:" + hashlib.sha256(canonical_json(body)).hexdigest()


# ── helpers ─────────────────────────────────────────────────────────────────


def _d(v: Any) -> dict[str, Any]:
    return v if isinstance(v, dict) else {}


def _l(v: Any) -> list[Any]:
    return v if isinstance(v, list) else []


def _num(v: Any) -> Any:
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _int(v: Any) -> int | None:
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _gap(g: dict[str, Any]) -> dict[str, Any]:
    return {"id": str(g.get("id")), "description": str(g.get("description")), "affects": g.get("affects") or []}


def corner_metrics(evaluation: dict[str, Any], arms: dict[str, Any]) -> dict[str, Any]:
    e, a = _d(evaluation), _d(arms)
    b, v = _d(a.get("baseline")), _d(a.get("variant"))
    bf, vf = _d(b.get("full")), _d(v.get("full"))
    bo, vo = _d(b.get("out_of_sample")), _d(v.get("out_of_sample"))
    d, p = _d(e.get("delta_expectancy_r")), _d(e.get("paired"))
    return {
        "delta_expectancy_r_full": _num(d.get("full")),
        "delta_expectancy_r_in_sample": _num(d.get("in_sample")),
        "delta_expectancy_r_out_of_sample": _num(d.get("out_of_sample")),
        "mean_daily_diff_full": _num(_d(p.get("mean_daily_diff")).get("full")),
        "paired_t": _num(p.get("t")),
        "paired_p_value": _num(p.get("p_value")),
        "paired_days": _int(p.get("days")),
        "baseline_trades": _int(bf.get("n_trades")),
        "variant_trades": _int(vf.get("n_trades")),
        "baseline_oos_trades": _int(bo.get("n_trades")),
        "variant_oos_trades": _int(vo.get("n_trades")),
        "baseline_expectancy_r": _num(bf.get("expectancy_r")),
        "variant_expectancy_r": _num(vf.get("expectancy_r")),
        "baseline_max_drawdown": _num(bf.get("max_drawdown")),
        "variant_max_drawdown": _num(vf.get("max_drawdown")),
        "drawdown_worsening": _num(e.get("drawdown_worsening")),
        "baseline_sharpe": _num(bf.get("sharpe")),
        "variant_sharpe": _num(vf.get("sharpe")),
        "sharpe_delta": _num(e.get("sharpe_delta")),
    }


def _corner(name: str, evaluation: dict[str, Any], arms: dict[str, Any]) -> dict[str, Any]:
    e = _d(evaluation)
    return {
        "name": name,
        "verdict": e.get("verdict"),
        "metrics": corner_metrics(e, arms),
        "checks": {k: bool(v) for k, v in _d(e.get("checks")).items()},
        "reasons": [str(r) for r in _l(e.get("reasons"))],
    }


def phase_result(result: dict[str, Any]) -> dict[str, Any]:
    """One stored runner result → the card's per-phase section (claim_id never copied)."""
    r = _d(result)
    evaluation = _d(r.get("evaluation"))
    mode_evals, mode_arms = r.get("mode_evaluations"), r.get("mode_arms")
    if isinstance(mode_evals, dict) and mode_evals:
        corners = [_corner(n, mode_evals[n], _d(mode_arms).get(n) or {}) for n in sorted(mode_evals)]
        verdicts = {c["verdict"] for c in corners}
        agree: bool | None = len(verdicts) == 1
    else:
        corners = [_corner("single", evaluation, _d(r.get("arms")))]
        agree = None
    fwd = evaluation.get("forward")
    return {
        "phase": str(r.get("phase") or "unknown"),
        "result_id": str(r.get("result_id")),
        "recorded_at": r.get("recorded_at"),
        "window": r.get("window") if isinstance(r.get("window"), dict) else None,
        "catalog_version": r.get("catalog_version"),
        "verdict": evaluation.get("verdict"),
        "corners_agree": agree,
        "corner_sensitivity": evaluation.get("corner_sensitivity"),
        "provisional": r.get("provisional"),
        "provisional_reasons": [str(x) for x in _l(r.get("provisional_reasons"))],
        "acceptance_met": r.get("acceptance_met"),
        "label": r.get("label"),
        "engine_ref": r.get("engine_ref"),
        "engine_ref_clean": is_clean_engine_ref(r.get("engine_ref")),
        "engine_digest": r.get("engine_digest"),
        "baseline_digest": r.get("baseline_digest"),
        "thresholds": evaluation.get("thresholds") if isinstance(evaluation.get("thresholds"), dict) else None,
        "corners": corners,
        "forward": {k: fwd.get(k) for k in ("days", "min_days", "actionable", "transition", "reason")}
        if isinstance(fwd, dict)
        else None,
        "live_trades": r.get("live_trades") if isinstance(r.get("live_trades"), dict) else None,
    }


def _pr_state(exp: dict[str, Any]) -> str:
    if not exp.get("pr_url"):
        return "none"
    status = exp.get("status")
    if status == "PR_OPENED":
        return "open"
    if status in PROMOTED_STATUSES:
        return "merged"
    if status == "REJECTED" and str(exp.get("decision_reference") or "").startswith("PR closed:"):
        return "closed"
    return "unknown"


# ── assembly ────────────────────────────────────────────────────────────────


def _proposer_run(exp: dict[str, Any], spec: dict[str, Any]) -> tuple[Any, bool]:
    run_id = exp.get("producer_run_id") or spec.get("producer_run_id") or None
    return run_id, bool(run_id) and str(run_id).startswith(AGENT_RUN_PREFIX)


def _identity(exp: dict[str, Any], spec: dict[str, Any], run: dict[str, Any] | None) -> dict[str, Any]:
    run_id, agent = _proposer_run(exp, spec)
    return {
        "experiment_id": exp["experiment_id"],
        "status": exp.get("status") or "NOT_RUNNABLE",
        "phase": exp.get("phase"),
        "status_reasons": [str(x) for x in _l(exp.get("status_reasons"))],
        "attempts": int(exp.get("attempts") or 0),
        "proposer": {
            "created_by": exp.get("created_by"),
            "producer_run_id": run_id,
            "agent_produced": agent,
            "skill": (run or {}).get("skill"),
            "run_found": run is not None,
        },
        "created_at": exp.get("created_at"),
        "recorded_at": exp.get("recorded_at"),
        "decided_at": exp.get("decided_at"),
        "promoted_at": exp.get("promoted_at"),
        "forward_confirmed_at": exp.get("forward_confirmed_at"),
        "reverted_at": exp.get("reverted_at"),
    }


def _hypothesis(exp: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    _run_id, agent = _proposer_run(exp, spec)
    return {
        "text": str(exp.get("hypothesis") or spec.get("hypothesis") or ""),
        "label": "UNVERIFIED_AGENT_TEXT" if agent else "UNVERIFIED_PROPOSER_TEXT",
    }


@dataclass(frozen=True)
class _Fidelity:
    source: str  # plan | catalog | none
    fidelity: dict[str, Any] | None
    per_param: dict[str, bool]
    blocking: list[str]


def _fidelity(plan: dict[str, Any], catalog: dict[str, Any] | None, overrides: dict[str, Any]) -> _Fidelity:
    """Fidelity stamped into the plan at the latest claim (authoritative), else the catalog's."""
    if plan.get("fidelity") is not None:
        source, fidelity = "plan", normalize_fidelity(plan.get("fidelity"))
        pf = {k: bool(v) for k, v in _d(plan.get("param_fidelity")).items()}
    elif catalog is not None:
        source = "catalog"
        fidelity = normalize_fidelity(catalog.get("fidelity"))
        all_pf = param_fidelity(catalog)
        pf = {n: all_pf.get(n, False) for n in sorted(overrides)}
    else:
        source, fidelity, pf = "none", None, {}
    blocking = fidelity_provisional_reasons(fidelity, pf, overrides) if fidelity is not None else []
    return _Fidelity(source, fidelity, pf, blocking)


def _param_gaps(fidelity: dict[str, Any] | None, name: str) -> list[dict[str, Any]]:
    return [
        _gap(g)
        for g in _l((fidelity or {}).get("gaps"))
        if g.get("affects") == "all" or (isinstance(g.get("affects"), list) and name in g["affects"])
    ]


def _parameter(name: str, value: Any, p: dict[str, Any] | None, fid: _Fidelity) -> dict[str, Any]:
    gaps = _param_gaps(fid.fidelity, name)
    ok = fid.per_param.get(name)
    if ok is None and fid.fidelity is not None and not gaps and p is not None:
        ok = p.get("fidelity_ok") if p.get("fidelity_ok") is not None else True
    return {
        "name": name,
        "old_value": p.get("current") if p else None,
        "proposed_value": value,
        "old_value_known": p is not None,
        "description": (p or {}).get("description") or None,
        "fidelity_ok": ok,
        "blocking_gaps": gaps,
    }


def _change(
    exp: dict[str, Any],
    variant: dict[str, Any],
    overrides: dict[str, Any],
    catalog: dict[str, Any] | None,
    fid: _Fidelity,
) -> dict[str, Any]:
    params = {p.get("name"): p for p in _l((catalog or {}).get("params")) if isinstance(p, dict)}
    playbook = variant.get("playbook")
    return {
        "runnable": bool(exp.get("variant_digest")),
        "base_preset": variant.get("base_preset"),
        "catalog_version": exp.get("catalog_version"),
        "catalog_found": catalog is not None,
        "variant_digest": exp.get("variant_digest"),
        "parameters": [_parameter(name, overrides[name], params.get(name), fid) for name in sorted(overrides)],
        "regime_condition": (playbook or {}).get("when") if isinstance(playbook, dict) else None,
    }


def _evidence_quality(exp: dict[str, Any], plan: dict[str, Any], fid: _Fidelity) -> dict[str, Any]:
    fidelity = fid.fidelity
    engine_ref = plan.get("primary_engine_ref")
    return {
        "provisional": exp.get("provisional"),
        "provisional_reasons": [str(x) for x in _l(exp.get("provisional_gaps"))],
        "fidelity_source": fid.source,
        "fidelity": {"status": fidelity["status"], "gaps": [_gap(g) for g in fidelity.get("gaps") or []]}
        if fidelity is not None
        else None,
        "param_fidelity": fid.per_param,
        "fidelity_blocking": fid.blocking,
        "primary_engine_ref": engine_ref,
        "primary_engine_ref_clean": is_clean_engine_ref(engine_ref) if engine_ref else None,
        "primary_engine_digest": plan.get("primary_engine_digest"),
        "baseline_digest": plan.get("baseline_digest"),
        "required_corners": plan.get("required_corners"),
    }


def _plan_section(plan: dict[str, Any]) -> dict[str, Any]:
    return {
        "plan_version": plan.get("plan_version"),
        "primary_metric": plan.get("primary_metric"),
        "test": plan.get("test"),
        "calendar": plan.get("calendar"),
        "thresholds": plan.get("thresholds"),
        "primary_window": plan.get("primary"),
        "replication_window": plan.get("replication"),
        "replication_note": plan.get("replication_note"),
    }


_HISTORY_KEYS = (
    "result_id",
    "window_end",
    "days",
    "verdict",
    "mode_verdicts",
    "actionable",
    "transition",
    "recorded_at",
)


def _phases(exp: dict[str, Any], results: dict[str, dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    """Per-phase sections (primary, replication, shown forwards) and the shown forward ids."""
    phases = [
        phase_result(results[rid])
        for rid in (exp.get("primary_result_id"), exp.get("replication_result_id"))
        if rid and rid in results
    ]
    shown = [rid for rid in forward_result_ids(exp) if rid in results]
    return phases + [phase_result(results[rid]) for rid in shown], shown


def _dict_or_none(v: Any) -> dict[str, Any] | None:
    return v if isinstance(v, dict) else None


def _forward(exp: dict[str, Any], shown: list[str]) -> dict[str, Any] | None:
    fstate = _d(exp.get("forward_state"))
    if not (exp.get("promoted_at") or fstate):
        return None
    history = [h for h in _l(fstate.get("history")) if isinstance(h, dict)]
    result_ids = {h.get("result_id") for h in history if h.get("result_id")}
    if exp.get("forward_result_id"):
        result_ids.add(exp["forward_result_id"])
    return {
        "old_values": _dict_or_none(fstate.get("old_values")),
        "new_values": _dict_or_none(fstate.get("new_values")),
        "verdict": exp.get("forward_verdict"),
        "mode_verdicts": exp.get("forward_mode_verdicts"),
        "days": exp.get("forward_days"),
        "checked_through": fstate.get("checked_through"),
        "baseline_unknown": fstate.get("baseline_unknown"),
        "history": [{k: h.get(k) for k in _HISTORY_KEYS} for h in history],
        "results_total": len(result_ids),
        "results_shown": len(shown),
    }


def _promotion(exp: dict[str, Any], status: str) -> dict[str, Any]:
    fstate = _d(exp.get("forward_state"))
    reversal_state = {"REVERSAL_PR_OPENED": "open", "REVERTED": "merged"}.get(status, "none")
    return {
        "pr_url": exp.get("pr_url"),
        "pr_state": _pr_state(exp),
        "reversal_proposed": status in ("REVERSAL_PROPOSED", "REVERSAL_PR_OPENED", "REVERTED"),
        "reversal_pr_url": exp.get("reversal_pr_url"),
        "reversal_pr_state": reversal_state if exp.get("reversal_pr_url") else "none",
        "reversal_prs": [
            {"pr_url": str(p.get("pr_url")), "state": p.get("state"), "synced_at": p.get("synced_at")}
            for p in _l(fstate.get("reversal_prs"))
            if isinstance(p, dict) and p.get("pr_url")
        ],
        "revert_marker": f"{REVERT_MARKER}: {exp['experiment_id']}",
    }


def _finalize(card: dict[str, Any], generated_at: str) -> dict[str, Any]:
    card["readiness"] = compute_readiness(card)
    card["provenance"] = {
        "generated_at": generated_at,
        "content_digest": "sha256:" + "0" * 64,
        "digest_algorithm": DIGEST_ALGORITHM,
        "sources": ["experiments", "experiment_lifecycle", "experiment_results", "experiment_catalogs", "agent_runs"],
    }
    # Round-trip through the typed model so the card always matches the published schema.
    card = ExperimentProofCard.model_validate(card).model_dump(mode="json")
    card["provenance"]["content_digest"] = card_digest(card)
    return card


def build_card(
    exp: dict[str, Any],
    results: dict[str, dict[str, Any]],
    catalog: dict[str, Any] | None,
    run: dict[str, Any] | None,
    *,
    caveats: list[str],
    generated_at: str,
) -> dict[str, Any]:
    """The validated card (``ExperimentProofCard`` JSON) with readiness and content digest.

    ``exp``: ``ExperimentLoopRepo.get`` row (no claim id); ``results``: result_id → stored
    result for the primary / replication / forward ids; ``catalog``: the catalog body of
    ``exp.catalog_version`` (None when not stored); ``run``: the agent run row of
    ``exp.producer_run_id`` (None when unknown)."""
    spec = _d(exp.get("spec"))
    plan = _d(exp.get("evaluation_plan"))
    variant = _d(exp.get("variant"))
    overrides = changed_params(variant)
    fid = _fidelity(plan, catalog, overrides)
    identity = _identity(exp, spec, run)
    phases, shown = _phases(exp, results)
    card: dict[str, Any] = {
        "schema_version": "v1",
        "card_version": 1,
        "kind": "ExperimentProofCard",
        "identity": identity,
        "hypothesis": _hypothesis(exp, spec),
        "change": _change(exp, variant, overrides, catalog, fid),
        "evidence_quality": _evidence_quality(exp, plan, fid),
        "plan": _plan_section(plan),
        "phases": phases,
        "forward": _forward(exp, shown),
        "promotion": _promotion(exp, identity["status"]),
        "caveats": list(caveats),
    }
    return _finalize(card, generated_at)


def forward_result_ids(exp: dict[str, Any]) -> list[str]:
    """The latest MAX_FORWARD_RESULTS forward result ids, oldest first (bounded)."""
    ids = [
        h["result_id"]
        for h in _l(_d(exp.get("forward_state")).get("history"))
        if isinstance(h, dict) and isinstance(h.get("result_id"), str)
    ]
    if exp.get("forward_result_id") and exp["forward_result_id"] not in ids:
        ids.append(exp["forward_result_id"])
    return list(dict.fromkeys(ids))[-MAX_FORWARD_RESULTS:]


__all__ = [
    "BLOCKER_TEXT",
    "PROMOTABLE_FAMILY",
    "PROMOTED_STATUSES",
    "build_card",
    "card_digest",
    "cell",
    "compute_readiness",
    "fenced",
    "forward_result_ids",
    "phase_result",
    "render_markdown",
]
