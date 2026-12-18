"""Experiment proof card readiness — pure and deterministic.

``compute_readiness`` derives {promotable, state, blockers, warnings} from the card's
stored fields: ``promotable`` is true iff there is no blocker. Every code is explained in
``BLOCKER_TEXT`` (the markdown card renders that fixed text, never proposer strings).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from alt_agi.contracts.experiments import AMBIGUITY_UNAVAILABLE, is_clean_engine_ref, is_valid_engine_digest

PROMOTED_STATUSES = (
    "PROMOTED",
    "MONITORING",
    "FORWARD_CONFIRMED",
    "REVERSAL_PROPOSED",
    "REVERSAL_PR_OPENED",
    "REVERTED",
)
PROMOTABLE_FAMILY = ("PROMOTABLE", "PR_OPENED", "PROMOTED", "MONITORING", "FORWARD_CONFIRMED")
PENDING_STATUSES = ("QUEUED", "RUNNING")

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

_STATE = {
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
}


def _d(v: Any) -> dict[str, Any]:
    return v if isinstance(v, dict) else {}


def _l(v: Any) -> list[Any]:
    return v if isinstance(v, list) else []


def _state(status: str) -> str:
    return _STATE.get(status, "BLOCKED")


@dataclass
class _Findings:
    """Blockers and warnings in insertion order, without duplicates."""

    blockers: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[dict[str, Any]] = field(default_factory=list)

    def add(self, code: str, detail: str, phase: str | None = None, *, warn: bool = False) -> None:
        item = {"code": code, "detail": str(detail), "phase": phase}
        target = self.warnings if warn else self.blockers
        if item not in target:
            target.append(item)

    def has(self, *codes: str) -> bool:
        return any(b["code"] in codes for b in self.blockers)


@dataclass(frozen=True)
class _CardView:
    """The card fields readiness reads."""

    status: str
    reasons: str
    evidence: dict[str, Any]
    plan: dict[str, Any]
    change: dict[str, Any]
    forward: dict[str, Any]
    primary: dict[str, Any] | None
    replication: dict[str, Any] | None
    forwards: list[dict[str, Any]]

    @classmethod
    def of(cls, card: dict[str, Any]) -> _CardView:
        ident = _d(card.get("identity"))
        phases = [p for p in _l(card.get("phases")) if isinstance(p, dict)]
        return cls(
            status=str(ident.get("status") or "NOT_RUNNABLE"),
            reasons="; ".join(ident.get("status_reasons") or []),
            evidence=_d(card.get("evidence_quality")),
            plan=_d(card.get("plan")),
            change=_d(card.get("change")),
            forward=_d(card.get("forward")),
            primary=next((p for p in phases if p.get("phase") == "primary"), None),
            replication=next((p for p in phases if p.get("phase") == "replication"), None),
            forwards=[p for p in phases if p.get("phase") == "forward"],
        )


# ── per-phase blockers ────────────────────────────────────────────────────────


def _short_trade_corners(ph: dict[str, Any]) -> list[str]:
    short = []
    for c in ph.get("corners") or []:
        checks = c.get("checks") or {}
        m = c.get("metrics") or {}
        if checks.get("enough_trades") is False or checks.get("enough_oos_trades") is False:
            short.append(
                f"{c.get('name')}: trades {m.get('baseline_trades')}/{m.get('variant_trades')}, "
                f"OOS {m.get('baseline_oos_trades')}/{m.get('variant_oos_trades')}"
            )
    return short


def _engine_problems(ph: dict[str, Any]) -> list[str]:
    bad = []
    if not is_clean_engine_ref(ph.get("engine_ref")):
        bad.append("engine_ref not clean")
    if not is_valid_engine_digest(ph.get("engine_digest")):
        bad.append("engine_digest missing")
    return bad


def _phase_blockers(ph: dict[str, Any], add) -> None:
    name = ph.get("phase")
    if ph.get("provisional"):
        add("PROVISIONAL", "; ".join(ph.get("provisional_reasons") or []) or "provisional", name)
    if ph.get("corners_agree") is False:
        verdicts = ", ".join(f"{c.get('name')} {c.get('verdict')}" for c in ph.get("corners") or [])
        add("CORNER_DISAGREEMENT", f"{ph.get('corner_sensitivity') or 'corners disagree'}: {verdicts}", name)
    elif ph.get("corners_agree") is None:
        add("NO_CORNERS", AMBIGUITY_UNAVAILABLE, name)
    short = _short_trade_corners(ph)
    if short:
        add("INSUFFICIENT_TRADES", "; ".join(short), name)
    bad = _engine_problems(ph)
    if bad:
        add("ENGINE_PROVENANCE", ", ".join(bad), name)


# ── blocker rules (in the order they are reported) ────────────────────────────


def _status_blockers(v: _CardView, f: _Findings) -> None:
    terminal = {"NOT_RUNNABLE": "not runnable", "FAILED": "attempts exhausted", "REJECTED": "rejected"}
    if v.status in terminal:
        f.add(v.status, v.reasons or terminal[v.status])


def _primary_blockers(v: _CardView, f: _Findings) -> None:
    if v.primary is None:
        if v.status != "NOT_RUNNABLE":
            code = "PENDING_PRIMARY" if v.status in PENDING_STATUSES else "MISSING_PRIMARY"
            f.add(code, f"status {v.status}", "primary")
        return
    if v.primary.get("verdict") != "IMPROVED":
        f.add("PRIMARY_NOT_IMPROVED", f"primary verdict {v.primary.get('verdict')}", "primary")
    _phase_blockers(v.primary, f.add)


def _evidence_blockers(v: _CardView, f: _Findings) -> None:
    ev = v.evidence
    if ev.get("fidelity_blocking"):
        f.add("FIDELITY_GAP", "; ".join(ev["fidelity_blocking"]))
    if ev.get("provisional") and not f.has("PROVISIONAL"):
        f.add("PROVISIONAL", "; ".join(ev.get("provisional_reasons") or []) or "provisional")


def _missing_replication(v: _CardView, f: _Findings) -> None:
    if v.plan.get("replication_window") is None:
        f.add(
            "MISSING_REPLICATION",
            v.plan.get("replication_note") or "no replication window in the plan",
            "replication",
        )
    elif v.status in PENDING_STATUSES:
        f.add("PENDING_REPLICATION", f"status {v.status}", "replication")
    else:
        f.add("MISSING_REPLICATION", f"no replication result stored (status {v.status})", "replication")


def _replication_pins(ev: dict[str, Any], replication: dict[str, Any]) -> list[str]:
    pins = []
    if ev.get("primary_engine_digest") and replication.get("engine_digest") != ev["primary_engine_digest"]:
        pins.append("engine_digest differs from the primary's")
    if not ev.get("primary_engine_digest"):
        pins.append("no primary engine_digest pinned")
    if ev.get("baseline_digest") and replication.get("baseline_digest") != ev["baseline_digest"]:
        pins.append("baseline_digest differs from the primary's")
    return pins


def _replication_blockers(v: _CardView, f: _Findings) -> None:
    if v.primary is None or v.primary.get("verdict") != "IMPROVED":
        return
    if v.replication is None:
        _missing_replication(v, f)
        return
    if v.replication.get("verdict") != "IMPROVED":
        f.add("NOT_REPLICATED", f"replication verdict {v.replication.get('verdict')}", "replication")
    pins = _replication_pins(v.evidence, v.replication)
    if pins:
        f.add("REPLICATION_NOT_COMPARABLE", "; ".join(pins), "replication")
    _phase_blockers(v.replication, f.add)


def _lifecycle_blockers(v: _CardView, f: _Findings) -> None:
    if v.status == "NOT_REPLICATED" and not f.has(
        "NOT_REPLICATED", "MISSING_REPLICATION", "REPLICATION_NOT_COMPARABLE"
    ):
        f.add("NOT_REPLICATED", v.reasons or "status NOT_REPLICATED", "replication")
    if v.status in ("REVERSAL_PROPOSED", "REVERSAL_PR_OPENED"):
        f.add("FORWARD_WORSE", v.reasons or f"status {v.status}", "forward")
    if v.status == "REVERTED":
        f.add("REVERTED", v.reasons or "reverted", "forward")
    if not f.blockers and v.status not in PROMOTABLE_FAMILY:
        f.add("STATUS_NOT_PROMOTABLE", f"status {v.status}")


# ── warnings (never block) ────────────────────────────────────────────────────


def _forward_warnings(v: _CardView, f: _Findings) -> None:
    if v.forward.get("baseline_unknown"):
        f.add("FORWARD_BASELINE_UNKNOWN", str(v.forward["baseline_unknown"]), "forward", warn=True)
    if v.forwards:
        latest = _d(v.forwards[-1].get("forward"))
        if not latest.get("actionable"):
            f.add("FORWARD_INFORMATIONAL", str(latest.get("reason") or "not actionable"), "forward", warn=True)
    elif v.status in PROMOTED_STATUSES and v.status != "REVERTED":
        f.add("FORWARD_NOT_RUN", f"status {v.status}", "forward", warn=True)


def _warnings(v: _CardView, f: _Findings) -> None:
    if v.change.get("runnable") and not v.change.get("catalog_found"):
        f.add("CATALOG_NOT_FOUND", f"catalog_version {v.change.get('catalog_version')}", warn=True)
    if v.primary is not None and v.evidence.get("required_corners") is None:
        f.add("REQUIRED_CORNERS_UNDECLARED", "any >= 2 corners accepted", warn=True)
    _forward_warnings(v, f)


_RULES = (
    _status_blockers,
    _primary_blockers,
    _evidence_blockers,
    _replication_blockers,
    _lifecycle_blockers,
    _warnings,
)


def compute_readiness(card: dict[str, Any]) -> dict[str, Any]:
    """Deterministic readiness from the card's stored fields → {promotable, state, blockers,
    warnings}. ``promotable`` = no blocker. Every rule is listed in BLOCKER_TEXT."""
    view = _CardView.of(card)
    found = _Findings()
    for rule in _RULES:
        rule(view, found)
    return {
        "promotable": not found.blockers,
        "state": _state(view.status),
        "blockers": found.blockers,
        "warnings": found.warnings,
    }
