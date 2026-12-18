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
import re
from typing import Any

from alt_agi.contracts.sanitize import neutralise_markdown as neutralise
from alt_agi.contracts.experiments import (
    AMBIGUITY_UNAVAILABLE,
    fidelity_provisional_reasons,
    is_clean_engine_ref,
    is_valid_engine_digest,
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
PROMOTED_STATUSES = (
    "PROMOTED",
    "MONITORING",
    "FORWARD_CONFIRMED",
    "REVERSAL_PROPOSED",
    "REVERSAL_PR_OPENED",
    "REVERTED",
)
PROMOTABLE_FAMILY = ("PROMOTABLE", "PR_OPENED", "PROMOTED", "MONITORING", "FORWARD_CONFIRMED")
REVERT_MARKER = "alt-agi-experiment-revert"

# Fixed, server-authored explanation of every blocker / warning code (the markdown card
# renders these, never a free-text detail that could carry proposer-supplied strings).
BLOCKER_TEXT: dict[str, str] = {
    "NOT_RUNNABLE": "the variant is not a runnable catalog variant",
    "FAILED": "the runner failed on every attempt",
    "REJECTED": "rejected (promotion PR closed unmerged or admin override)",
    "PENDING_PRIMARY": "the primary backtest has not reported yet",
    "MISSING_PRIMARY": "no primary result is stored",
    "PRIMARY_NOT_IMPROVED": "the primary verdict is not IMPROVED",
    "PROVISIONAL": "the verdict is provisional (fidelity gap, engine provenance or no corners)",
    "FIDELITY_GAP": "an unbracketed engine-vs-live fidelity gap affects an overridden parameter or all parameters",
    "NO_CORNERS": "no bracket corners were posted (ambiguity robustness unavailable)",
    "CORNER_DISAGREEMENT": "the bracket corners disagree, so the combined verdict is INCONCLUSIVE",
    "INSUFFICIENT_TRADES": "too few trades (full window or out-of-sample) at one or more corners",
    "ENGINE_PROVENANCE": "engine_ref is not a clean 40-hex sha or engine_digest is missing",
    "PENDING_REPLICATION": "the replication backtest has not reported yet",
    "MISSING_REPLICATION": "no replication result (no replication window or none recorded)",
    "NOT_REPLICATED": "the replication did not reproduce the IMPROVED primary verdict",
    "REPLICATION_NOT_COMPARABLE": "the replication ran another engine_digest or baseline than the primary",
    "FORWARD_WORSE": "after promotion the forward window was WORSE at every corner (revert proposed)",
    "REVERTED": "the promoted change was reverted",
    "STATUS_NOT_PROMOTABLE": "the lifecycle status is not a promotable status",
    # warnings (never block)
    "CATALOG_NOT_FOUND": "the catalog version is not stored: old values are unknown",
    "REQUIRED_CORNERS_UNDECLARED": "the catalog declared no required_corners (any >= 2 corners accepted)",
    "FORWARD_INFORMATIONAL": "the latest forward result is informational only (too few days or provisional)",
    "FORWARD_BASELINE_UNKNOWN": "the forward baseline (old values) is unknown: not forward-monitored",
    "FORWARD_NOT_RUN": "promoted, but no forward result is stored yet",
}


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
    from alt_agi.analytics.experiment_eval import changed_params  # noqa: PLC0415

    overrides = changed_params(variant)
    regime_condition = (
        (variant.get("playbook") or {}).get("when") if isinstance(variant.get("playbook"), dict) else None
    )
    run_id = exp.get("producer_run_id") or spec.get("producer_run_id") or None
    agent = bool(run_id) and str(run_id).startswith(AGENT_RUN_PREFIX)

    identity = {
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
    hypothesis = {
        "text": str(exp.get("hypothesis") or spec.get("hypothesis") or ""),
        "label": "UNVERIFIED_AGENT_TEXT" if agent else "UNVERIFIED_PROPOSER_TEXT",
    }

    # fidelity: stamped into the plan at the latest claim (authoritative) else the catalog's
    if plan.get("fidelity") is not None:
        fid_source, fidelity = "plan", normalize_fidelity(plan.get("fidelity"))
        pf = {k: bool(v) for k, v in _d(plan.get("param_fidelity")).items()}
    elif catalog is not None:
        fid_source = "catalog"
        fidelity = normalize_fidelity(catalog.get("fidelity"))
        all_pf = param_fidelity(catalog)
        pf = {n: all_pf.get(n, False) for n in sorted(overrides)}
    else:
        fid_source, fidelity, pf = "none", None, {}
    blocking = fidelity_provisional_reasons(fidelity, pf, overrides) if fidelity is not None else []

    params = {p.get("name"): p for p in _l((catalog or {}).get("params")) if isinstance(p, dict)}
    parameters = []
    for name in sorted(overrides):
        p = params.get(name)
        gaps = [
            _gap(g)
            for g in _l((fidelity or {}).get("gaps"))
            if g.get("affects") == "all" or (isinstance(g.get("affects"), list) and name in g["affects"])
        ]
        ok = pf.get(name)
        if ok is None and fidelity is not None and not gaps and p is not None:
            ok = p.get("fidelity_ok") if p.get("fidelity_ok") is not None else True
        parameters.append(
            {
                "name": name,
                "old_value": p.get("current") if p else None,
                "proposed_value": overrides[name],
                "old_value_known": p is not None,
                "description": (p or {}).get("description") or None,
                "fidelity_ok": ok,
                "blocking_gaps": gaps,
            }
        )
    change = {
        "runnable": bool(exp.get("variant_digest")),
        "base_preset": variant.get("base_preset"),
        "catalog_version": exp.get("catalog_version"),
        "catalog_found": catalog is not None,
        "variant_digest": exp.get("variant_digest"),
        "parameters": parameters,
        "regime_condition": regime_condition,
    }

    evidence = {
        "provisional": exp.get("provisional"),
        "provisional_reasons": [str(x) for x in _l(exp.get("provisional_gaps"))],
        "fidelity_source": fid_source,
        "fidelity": {"status": fidelity["status"], "gaps": [_gap(g) for g in fidelity.get("gaps") or []]}
        if fidelity is not None
        else None,
        "param_fidelity": pf,
        "fidelity_blocking": blocking,
        "primary_engine_ref": plan.get("primary_engine_ref"),
        "primary_engine_ref_clean": is_clean_engine_ref(plan.get("primary_engine_ref"))
        if plan.get("primary_engine_ref")
        else None,
        "primary_engine_digest": plan.get("primary_engine_digest"),
        "baseline_digest": plan.get("baseline_digest"),
        "required_corners": plan.get("required_corners"),
    }
    plan_section = {
        "plan_version": plan.get("plan_version"),
        "primary_metric": plan.get("primary_metric"),
        "test": plan.get("test"),
        "calendar": plan.get("calendar"),
        "thresholds": plan.get("thresholds"),
        "primary_window": plan.get("primary"),
        "replication_window": plan.get("replication"),
        "replication_note": plan.get("replication_note"),
    }

    phases = []
    for rid in (exp.get("primary_result_id"), exp.get("replication_result_id")):
        if rid and rid in results:
            phases.append(phase_result(results[rid]))
    fstate = _d(exp.get("forward_state"))
    history = [h for h in _l(fstate.get("history")) if isinstance(h, dict)]
    fwd_ids = forward_result_ids(exp)
    shown = [rid for rid in fwd_ids if rid in results]
    phases += [phase_result(results[rid]) for rid in shown]
    forward = None
    if exp.get("promoted_at") or fstate:
        forward = {
            "old_values": fstate.get("old_values") if isinstance(fstate.get("old_values"), dict) else None,
            "new_values": fstate.get("new_values") if isinstance(fstate.get("new_values"), dict) else None,
            "verdict": exp.get("forward_verdict"),
            "mode_verdicts": exp.get("forward_mode_verdicts"),
            "days": exp.get("forward_days"),
            "checked_through": fstate.get("checked_through"),
            "baseline_unknown": fstate.get("baseline_unknown"),
            "history": [
                {
                    k: h.get(k)
                    for k in (
                        "result_id",
                        "window_end",
                        "days",
                        "verdict",
                        "mode_verdicts",
                        "actionable",
                        "transition",
                        "recorded_at",
                    )
                }
                for h in history
            ],
            "results_total": len(
                {h.get("result_id") for h in history if h.get("result_id")}
                | ({exp["forward_result_id"]} if exp.get("forward_result_id") else set())
            ),
            "results_shown": len(shown),
        }

    status = identity["status"]
    promotion = {
        "pr_url": exp.get("pr_url"),
        "pr_state": _pr_state(exp),
        "reversal_proposed": status in ("REVERSAL_PROPOSED", "REVERSAL_PR_OPENED", "REVERTED"),
        "reversal_pr_url": exp.get("reversal_pr_url"),
        "reversal_pr_state": {"REVERSAL_PR_OPENED": "open", "REVERTED": "merged"}.get(status, "none")
        if exp.get("reversal_pr_url")
        else "none",
        "reversal_prs": [
            {"pr_url": str(p.get("pr_url")), "state": p.get("state"), "synced_at": p.get("synced_at")}
            for p in _l(fstate.get("reversal_prs"))
            if isinstance(p, dict) and p.get("pr_url")
        ],
        "revert_marker": f"{REVERT_MARKER}: {exp['experiment_id']}",
    }
    card: dict[str, Any] = {
        "schema_version": "v1",
        "card_version": 1,
        "kind": "ExperimentProofCard",
        "identity": identity,
        "hypothesis": hypothesis,
        "change": change,
        "evidence_quality": evidence,
        "plan": plan_section,
        "phases": phases,
        "forward": forward,
        "promotion": promotion,
        "caveats": list(caveats),
    }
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


# ── readiness ───────────────────────────────────────────────────────────────


def _state(status: str) -> str:
    return {
        "QUEUED": "PENDING",
        "RUNNING": "PENDING",
        "PROMOTABLE": "PROMOTABLE",
        "PR_OPENED": "PR_OPENED",
        "PROMOTED": "PROMOTED",
        "MONITORING": "PROMOTED",
        "FORWARD_CONFIRMED": "FORWARD_CONFIRMED",
        "REVERSAL_PROPOSED": "REVERSAL",
        "REVERSAL_PR_OPENED": "REVERSAL",
        "REVERTED": "REVERTED",
        "REJECTED": "REJECTED",
        "FAILED": "FAILED",
        "NOT_RUNNABLE": "NOT_RUNNABLE",
    }.get(status, "BLOCKED")


def _phase_blockers(ph: dict[str, Any], add) -> None:
    name = ph.get("phase")
    if ph.get("provisional"):
        add("PROVISIONAL", "; ".join(ph.get("provisional_reasons") or []) or "provisional", name)
    if ph.get("corners_agree") is False:
        verdicts = ", ".join(f"{c.get('name')} {c.get('verdict')}" for c in ph.get("corners") or [])
        add("CORNER_DISAGREEMENT", f"{ph.get('corner_sensitivity') or 'corners disagree'}: {verdicts}", name)
    elif ph.get("corners_agree") is None:
        add("NO_CORNERS", AMBIGUITY_UNAVAILABLE, name)
    short = []
    for c in ph.get("corners") or []:
        checks = c.get("checks") or {}
        m = c.get("metrics") or {}
        if checks.get("enough_trades") is False or checks.get("enough_oos_trades") is False:
            short.append(
                f"{c.get('name')}: trades {m.get('baseline_trades')}/{m.get('variant_trades')}, "
                f"OOS {m.get('baseline_oos_trades')}/{m.get('variant_oos_trades')}"
            )
    if short:
        add("INSUFFICIENT_TRADES", "; ".join(short), name)
    bad = []
    if not is_clean_engine_ref(ph.get("engine_ref")):
        bad.append("engine_ref not clean")
    if not is_valid_engine_digest(ph.get("engine_digest")):
        bad.append("engine_digest missing")
    if bad:
        add("ENGINE_PROVENANCE", ", ".join(bad), name)


def compute_readiness(card: dict[str, Any]) -> dict[str, Any]:
    """Deterministic readiness from the card's stored fields → {promotable, state, blockers,
    warnings}. ``promotable`` = no blocker. Every rule is listed in BLOCKER_TEXT."""
    blockers: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    def add(code: str, detail: str, phase: str | None = None, *, warn: bool = False) -> None:
        item = {"code": code, "detail": str(detail), "phase": phase}
        target = warnings if warn else blockers
        if item not in target:
            target.append(item)

    ident = _d(card.get("identity"))
    status = str(ident.get("status") or "NOT_RUNNABLE")
    reasons = "; ".join(ident.get("status_reasons") or [])
    ev = _d(card.get("evidence_quality"))
    plan = _d(card.get("plan"))
    phases = [p for p in _l(card.get("phases")) if isinstance(p, dict)]
    primary = next((p for p in phases if p.get("phase") == "primary"), None)
    replication = next((p for p in phases if p.get("phase") == "replication"), None)
    forwards = [p for p in phases if p.get("phase") == "forward"]

    if status == "NOT_RUNNABLE":
        add("NOT_RUNNABLE", reasons or "not runnable")
    elif status == "FAILED":
        add("FAILED", reasons or "attempts exhausted")
    elif status == "REJECTED":
        add("REJECTED", reasons or "rejected")

    if primary is None:
        if status not in ("NOT_RUNNABLE",):
            add(
                "PENDING_PRIMARY" if status in ("QUEUED", "RUNNING") else "MISSING_PRIMARY",
                f"status {status}",
                "primary",
            )
    else:
        if primary.get("verdict") != "IMPROVED":
            add("PRIMARY_NOT_IMPROVED", f"primary verdict {primary.get('verdict')}", "primary")
        _phase_blockers(primary, add)
    if ev.get("fidelity_blocking"):
        add("FIDELITY_GAP", "; ".join(ev["fidelity_blocking"]))
    if ev.get("provisional") and not any(b["code"] == "PROVISIONAL" for b in blockers):
        add("PROVISIONAL", "; ".join(ev.get("provisional_reasons") or []) or "provisional")

    if primary is not None and primary.get("verdict") == "IMPROVED":
        if replication is None:
            if plan.get("replication_window") is None:
                add(
                    "MISSING_REPLICATION",
                    plan.get("replication_note") or "no replication window in the plan",
                    "replication",
                )
            elif status in ("QUEUED", "RUNNING"):
                add("PENDING_REPLICATION", f"status {status}", "replication")
            else:
                add("MISSING_REPLICATION", f"no replication result stored (status {status})", "replication")
        else:
            if replication.get("verdict") != "IMPROVED":
                add("NOT_REPLICATED", f"replication verdict {replication.get('verdict')}", "replication")
            pins = []
            if ev.get("primary_engine_digest") and replication.get("engine_digest") != ev["primary_engine_digest"]:
                pins.append("engine_digest differs from the primary's")
            if not ev.get("primary_engine_digest"):
                pins.append("no primary engine_digest pinned")
            if ev.get("baseline_digest") and replication.get("baseline_digest") != ev["baseline_digest"]:
                pins.append("baseline_digest differs from the primary's")
            if pins:
                add("REPLICATION_NOT_COMPARABLE", "; ".join(pins), "replication")
            _phase_blockers(replication, add)
    if status == "NOT_REPLICATED" and not any(
        b["code"] in ("NOT_REPLICATED", "MISSING_REPLICATION", "REPLICATION_NOT_COMPARABLE") for b in blockers
    ):
        add("NOT_REPLICATED", reasons or "status NOT_REPLICATED", "replication")
    if status in ("REVERSAL_PROPOSED", "REVERSAL_PR_OPENED"):
        add("FORWARD_WORSE", reasons or f"status {status}", "forward")
    if status == "REVERTED":
        add("REVERTED", reasons or "reverted", "forward")
    if not blockers and status not in PROMOTABLE_FAMILY:
        add("STATUS_NOT_PROMOTABLE", f"status {status}")

    # warnings — never block
    change = _d(card.get("change"))
    if change.get("runnable") and not change.get("catalog_found"):
        add("CATALOG_NOT_FOUND", f"catalog_version {change.get('catalog_version')}", warn=True)
    if primary is not None and ev.get("required_corners") is None:
        add("REQUIRED_CORNERS_UNDECLARED", "any >= 2 corners accepted", warn=True)
    fwd = _d(card.get("forward"))
    if fwd.get("baseline_unknown"):
        add("FORWARD_BASELINE_UNKNOWN", str(fwd["baseline_unknown"]), "forward", warn=True)
    if forwards:
        latest = forwards[-1]
        if not _d(latest.get("forward")).get("actionable"):
            add(
                "FORWARD_INFORMATIONAL",
                str(_d(latest.get("forward")).get("reason") or "not actionable"),
                "forward",
                warn=True,
            )
    elif status in PROMOTED_STATUSES and status != "REVERTED":
        add("FORWARD_NOT_RUN", f"status {status}", "forward", warn=True)

    return {"promotable": not blockers, "state": _state(status), "blockers": blockers, "warnings": warnings}


# ── markdown ────────────────────────────────────────────────────────────────

_SAFE_ID = re.compile(r"[^A-Za-z0-9._:-]")
# Blocker codes whose detail is built only from server values (verdicts, numbers, catalog
# fidelity gap texts, engine pins). Others render the fixed BLOCKER_TEXT only.
_SAFE_DETAIL = frozenset(
    {
        "PRIMARY_NOT_IMPROVED",
        "PROVISIONAL",
        "FIDELITY_GAP",
        "NO_CORNERS",
        "CORNER_DISAGREEMENT",
        "INSUFFICIENT_TRADES",
        "ENGINE_PROVENANCE",
        "PENDING_PRIMARY",
        "MISSING_PRIMARY",
        "PENDING_REPLICATION",
        "REPLICATION_NOT_COMPARABLE",
        "STATUS_NOT_PROMOTABLE",
        "REQUIRED_CORNERS_UNDECLARED",
        "FORWARD_INFORMATIONAL",
        "FORWARD_NOT_RUN",
    }
)


def cell(value: Any, limit: int = 200) -> str:
    """Table / inline text: neutralised (@-mentions, ``<!--``), no pipes, newlines or backticks."""
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        text = f"{value:.6g}"
    elif isinstance(value, (dict, list)):
        text = json.dumps(value, sort_keys=True, default=str)
    else:
        text = str(value)
    text = text.replace("\r", " ").replace("\n", " ").replace("`", "'")[:limit]
    return neutralise(text).replace("|", "\\|").replace("<", "&lt;")


def fenced(text: str) -> str:
    """A fence the text cannot close (longer than any backtick or tilde run inside it)."""
    longest = max([len(m) for m in re.findall(r"`+|~+", text)] + [0])
    fence = "~" * max(4, longest + 1)
    return f"{fence}text\n{text}\n{fence}"


def _num_cell(v: Any, signed: bool = False) -> str:
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:+.4f}" if signed else f"{v:.4g}"
    return str(v)


def render_markdown(card: dict[str, Any], *, show_hypothesis: bool, withheld_reason: str) -> str:
    """GitHub-flavoured markdown for a (possibly PUBLIC) PR body.

    Rendered only from server-computed fields. Agent / proposer free text (the hypothesis)
    appears only when ``show_hypothesis`` (the caller checked the proposing run read no
    non-public evidence) — fenced, labelled unverified and neutralised; otherwise the
    ``withheld_reason`` line. A non-runnable variant (unvalidated, proposer-supplied
    overrides) is not rendered. Status reasons, runner notes and errors are never rendered."""
    ident, change, ev = card["identity"], card["change"], card["evidence_quality"]
    plan, ready, promo = card["plan"], card["readiness"], card["promotion"]
    exp_id = str(ident["experiment_id"])
    digest = card["provenance"]["content_digest"]
    safe_id = _SAFE_ID.sub("_", exp_id)[:200]
    out: list[str] = [
        f"<!-- alt-agi-proof-card: {safe_id} {digest} -->",
        f"## Proof card — `{cell(exp_id)}`",
        "",
        f"**Card digest:** `{digest}` (schema {card['schema_version']}, card v{card['card_version']}) — "
        "deterministic, rendered by alt-agi from stored data; no LLM involvement. Verify: "
        f"`GET /v1/experiments/{cell(exp_id)}/proof` → `provenance.content_digest`.",
        "",
        "### Readiness",
        "",
        f"**Promotable: {'yes' if ready['promotable'] else 'no'}** · state `{ready['state']}` · "
        f"status `{ident['status']}`",
        "",
    ]
    if ready["blockers"]:
        out += ["| Blocker | Phase | Detail |", "|---|---|---|"]
        for b in ready["blockers"]:
            detail = b["detail"] if b["code"] in _SAFE_DETAIL else BLOCKER_TEXT.get(b["code"], b["code"])
            out.append(f"| `{b['code']}` | {cell(b['phase'])} | {cell(detail, 400)} |")
        out.append("")
    if ready["warnings"]:
        out.append(
            "Warnings: "
            + "; ".join(
                f"`{w['code']}` ({cell(w['detail'] if w['code'] in _SAFE_DETAIL else BLOCKER_TEXT.get(w['code']), 200)})"
                for w in ready["warnings"]
            )
        )
        out.append("")

    prop = ident["proposer"]
    out += [
        "### Identity",
        "",
        "| Field | Value |",
        "|---|---|",
        f"| Experiment | `{cell(exp_id)}` |",
        f"| Status / phase | `{ident['status']}` / {cell(ident['phase'])} |",
        # a run id is shown only when it is a run in alt-agi's ledger (server-minted); any
        # other value was supplied by the proposer
        f"| Proposer | {cell(prop['created_by'])} · run "
        f"{cell(prop['producer_run_id']) if prop['run_found'] else 'not an alt-agi agent run'} · "
        f"agent-produced: {cell(prop['agent_produced'])} · skill {cell(prop['skill'])} |",
        f"| Created / decided / promoted | {cell(ident['created_at'])} / {cell(ident['decided_at'])} / "
        f"{cell(ident['promoted_at'])} |",
        "",
    ]

    out += ["### Hypothesis (unverified agent text)", ""]
    if show_hypothesis:
        out += [
            "> Unverified free text written by the proposer — the server did not check it. Only the "
            "verdicts, metrics and pins in this card are server-computed.",
            "",
            fenced(neutralise(card["hypothesis"]["text"])),
            "",
        ]
    else:
        out += [f"_{withheld_reason}_", ""]

    out += ["### The change", ""]
    if change["runnable"]:
        out += [
            f"Catalog `{cell(change['catalog_version'])}` · base preset `{cell(change['base_preset'])}` · "
            f"variant digest `{cell(change['variant_digest'])}`",
            "",
        ]
        if change.get("regime_condition"):
            out += [
                f"**Regime playbook:** these values apply only on `{cell(change['regime_condition'])}` "
                "sessions; both arms were measured on those sessions only.",
                "",
            ]
        out += ["| Parameter | Old (catalog current) | Proposed | fidelity_ok |", "|---|---|---|---|"]
        for p in change["parameters"]:
            old = cell(p["old_value"]) if p["old_value_known"] else "unknown (catalog not stored)"
            out.append(f"| `{cell(p['name'])}` | {old} | {cell(p['proposed_value'])} | {cell(p['fidelity_ok'])} |")
        out.append("")
    else:
        out += ["_Not a runnable catalog variant — not rendered (see the authenticated card)._", ""]

    fid = ev["fidelity"]
    out += [
        "### Evidence quality",
        "",
        f"- Provisional: **{cell(ev['provisional'])}**"
        + (f" — {cell('; '.join(ev['provisional_reasons']), 600)}" if ev["provisional_reasons"] else ""),
        f"- Fidelity ({ev['fidelity_source']}): " + (f"`{fid['status']}`" if fid else "unknown"),
    ]
    for g in (fid or {}).get("gaps") or []:
        affects = g["affects"] if g["affects"] == "all" else ", ".join(g["affects"])
        out.append(f"  - `{cell(g['id'])}`: {cell(g['description'], 300)} (affects: {cell(affects)})")
    if ev["fidelity_blocking"]:
        out.append(f"- Fidelity blocks this change: {cell('; '.join(ev['fidelity_blocking']), 600)}")
    out += [
        f"- Engine pins: engine_ref `{cell(ev['primary_engine_ref'])}` (clean: "
        f"{cell(ev['primary_engine_ref_clean'])}) · engine_digest `{cell(ev['primary_engine_digest'])}` · "
        f"baseline_digest `{cell(ev['baseline_digest'])}`",
        f"- Required corners: {cell(', '.join(ev['required_corners']) if ev['required_corners'] else None, 600)}",
        "",
    ]

    th = plan["thresholds"]
    out += ["### Pre-registered thresholds", ""]
    if th:
        out += [
            "| min_trades | min_oos_trades | min_delta_r | max_p | max_dd_worsening | sharpe_tolerance |",
            "|---|---|---|---|---|---|",
            "| "
            + " | ".join(
                cell(th[k])
                for k in (
                    "min_trades",
                    "min_oos_trades",
                    "min_delta_r",
                    "max_p",
                    "max_dd_worsening",
                    "sharpe_tolerance",
                )
            )
            + " |",
            "",
        ]
        for label, w in (
            ("Primary window", plan["primary_window"]),
            ("Replication window", plan["replication_window"]),
        ):
            if w:
                out.append(
                    f"- {label}: {w['start']} → {w['end']} ({w['trading_days']} trading days; "
                    f"out-of-sample from {w['out_of_sample_start']})"
                )
        if not plan["replication_window"] and plan["replication_note"]:
            out.append(f"- Replication: {cell(plan['replication_note'], 300)}")
        out.append("")
    else:
        out += ["_No evaluation plan (not runnable)._", ""]

    out += ["### Results", ""]
    if not card["phases"]:
        out += ["_No results stored yet._", ""]
    for ph in card["phases"]:
        agree = {True: "yes", False: "**no**", None: "no corners posted"}[ph["corners_agree"]]
        win = ph["window"] or {}
        head = (
            f"#### {cell(ph['phase'])} — combined verdict `{cell(ph['verdict'])}` · corners agree: {agree}"
            + (f" ({cell(ph['corner_sensitivity'])})" if ph["corner_sensitivity"] else "")
            + f" · provisional: {cell(ph['provisional'])}"
        )
        out += [
            head,
            "",
            f"Result `{cell(ph['result_id'])}` · window {cell(win.get('start'))} → {cell(win.get('end'))} "
            f"({cell(win.get('trading_days'))} days) · engine_digest `{cell(ph['engine_digest'])}` · "
            f"label {cell(ph['label'])}",
        ]
        if ph["provisional_reasons"]:
            out.append(f"Provisional because: {cell('; '.join(ph['provisional_reasons']), 600)}")
        if ph["forward"]:
            f = ph["forward"]
            out.append(
                f"Forward: {cell(f.get('days'))}/{cell(f.get('min_days'))} days · actionable "
                f"{cell(f.get('actionable'))} · transition {cell(f.get('transition'))}"
            )
        out += [
            "",
            "| Corner | Verdict | Δexp R full | Δexp R OOS | Trades b/v | OOS trades b/v | p (paired) | "
            "DD worsening | Sharpe Δ |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
        for c in ph["corners"]:
            m = c["metrics"]
            out.append(
                f"| `{cell(c['name'])}` | `{cell(c['verdict'])}` | {_num_cell(m['delta_expectancy_r_full'], True)} | "
                f"{_num_cell(m['delta_expectancy_r_out_of_sample'], True)} | "
                f"{_num_cell(m['baseline_trades'])}/{_num_cell(m['variant_trades'])} | "
                f"{_num_cell(m['baseline_oos_trades'])}/{_num_cell(m['variant_oos_trades'])} | "
                f"{_num_cell(m['paired_p_value'])} | {_num_cell(m['drawdown_worsening'], True)} | "
                f"{_num_cell(m['sharpe_delta'], True)} |"
            )
        out.append("")
    fwd = card["forward"]
    if fwd and fwd["results_total"] > fwd["results_shown"]:
        out += [
            f"_Forward: {fwd['results_shown']} of {fwd['results_total']} forward results shown in full; "
            "every window is in `forward.history` of the JSON card._",
            "",
        ]

    out += [
        "### Promotion",
        "",
        f"- Promotion PR: {cell(promo['pr_url'])} (`{promo['pr_state']}`)",
        f"- Reversal proposed: {cell(promo['reversal_proposed'])} · revert PR: {cell(promo['reversal_pr_url'])} "
        f"(`{promo['reversal_pr_state']}`)",
    ]
    for p in promo["reversal_prs"]:
        out.append(f"  - {cell(p['pr_url'])}: {cell(p['state'])} ({cell(p['synced_at'])})")
    if fwd:
        out.append(
            f"- Forward: verdict {cell(fwd['verdict'])} over {cell(fwd['days'])} trading days · "
            f"old {cell(fwd['old_values'])} → new {cell(fwd['new_values'])}"
        )
    out.append("")
    if card["caveats"]:
        out += ["### Caveats", ""] + [f"- {cell(c, 400)}" for c in card["caveats"]] + [""]
    return "\n".join(out).rstrip() + "\n"
