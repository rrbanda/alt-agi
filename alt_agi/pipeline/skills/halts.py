"""Regular-session halt re-check of the EligibilityAssessment (every 5 min, 09:30 → close).

Supersedes the eligibility record only when some symbol's ``halt_status`` changed. Halt
lifts are debounced across re-checks by ``HaltLiftTracker`` (new halts publish at once —
the safety direction).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any

from alt_agi.pipeline.skills.common import logger
from alt_agi.pipeline.skills.eligibility import NO_SCAN
from alt_agi.runtime import get_runtime

if TYPE_CHECKING:
    from alt_agi.pipeline.deterministic import DeterministicSkillRunner

# Consecutive regular-session re-checks a halt lift must be observed in before the
# eligibility record drops HALTED (new halts publish at once — the safety direction).
HALT_LIFT_CONFIRM_SLOTS = 2


class HaltLiftTracker:
    """Per-session count of consecutive re-checks in which a HALTED symbol was seen lifted.

    ``pending`` is ``{session_date: {symbol: slots seen}}``; only the current session is
    kept. One instance per process, on ``alt_agi.runtime.AppRuntime`` (``halt_lifts()``)."""

    def __init__(self) -> None:
        self.pending: dict[str, dict[str, int]] = {}

    def for_session(self, session_date: str) -> dict[str, int]:
        for day in [d for d in self.pending if d != session_date]:
            del self.pending[day]
        return self.pending.setdefault(session_date, {})


def halt_lifts() -> HaltLiftTracker:
    """This process's halt-lift debounce state."""
    return get_runtime().slot(HaltLiftTracker)


@dataclass
class HaltChanges:
    changed: dict[str, tuple[Any, Any]] = field(default_factory=dict)
    lifting: set[str] = field(default_factory=set)


def halt_changes(
    prev_entries: dict[str, dict[str, Any]], halts: list[dict[str, Any]], now: datetime, pending: dict[str, int]
) -> HaltChanges:
    """Symbols whose halt status changed since the published record. A lift of a HALTED
    symbol counts only once confirmed in HALT_LIFT_CONFIRM_SLOTS consecutive re-checks;
    ``pending`` is updated in place (lifts not observed this slot are reset)."""
    from alt_agi.adapters.nasdaq_public import halt_status  # noqa: PLC0415

    out = HaltChanges()
    for sym, entry in prev_entries.items():
        new_status = halt_status(halts, sym, now)["status"]
        if new_status == entry.get("halt_status"):
            continue
        if entry.get("halt_status") == "HALTED":
            out.lifting.add(sym)
            pending[sym] = pending.get(sym, 0) + 1
            if pending[sym] < HALT_LIFT_CONFIRM_SLOTS:
                continue  # lift not yet confirmed — keep HALTED for now
        out.changed[sym] = (entry.get("halt_status"), new_status)
    for sym in [s for s in pending if s not in out.lifting]:
        del pending[sym]  # lift not observed this slot (re-halted / flapped): reset
    return out


def carry_forward_halts(
    typed: dict[str, Any], prev_entries: dict[str, dict[str, Any]], changed: dict[str, tuple[Any, Any]]
) -> dict[str, Any]:
    """Keep the previous HALTED entry of any symbol whose lift is not confirmed (pending,
    or first seen by the rebuild's own feed read); recount eligibility (pure)."""
    symbols_out = []
    for entry in typed["symbols"]:
        prev = prev_entries.get(entry["symbol"])
        if (
            prev is not None
            and prev.get("halt_status") == "HALTED"
            and entry["halt_status"] != "HALTED"
            and entry["symbol"] not in changed
        ):
            entry = prev
        symbols_out.append(entry)
    eligible = sum(1 for e in symbols_out if e.get("eligible"))
    return {
        **typed,
        "symbols": symbols_out,
        "eligible_count": eligible,
        "ineligible_count": len(symbols_out) - eligible,
    }


def _unchanged(existing: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {"created": False, "unchanged": True, "existing": existing, **extra}


def _current_record(rt: DeterministicSkillRunner) -> tuple[dict[str, Any] | None, dict[str, Any] | None, list]:
    """(COMPLETE record for the latest scan, latest scan, scan rows) — record None → the
    first publish / retry path (``run_eligibility``)."""
    existing = rt._latest_public("EligibilityAssessment")
    if existing is None or existing.get("status") != "COMPLETE":
        return None, None, []
    scan, rows = rt._eligibility_scan_rows()
    if scan is None:
        return existing, None, []
    if (existing.get("typed_output") or {}).get("scan_intelligence_id") != scan.get("intelligence_id"):
        return None, scan, rows
    return existing, scan, rows


@dataclass(frozen=True)
class HaltRecheck:
    existing: dict[str, Any]  # the COMPLETE record for the latest scan
    scan: dict[str, Any]
    rows: list[dict[str, Any]]
    providers: Any
    halts: dict[str, Any]  # the halts feed read (available)


def _recheck(rt: DeterministicSkillRunner, h: HaltRecheck) -> dict[str, Any]:
    from alt_agi.pipeline.event_risk import build_eligibility  # noqa: PLC0415

    now = rt.now()
    pending = halt_lifts().for_session(rt._session_date)
    prev_typed = h.existing.get("typed_output") or {}
    prev_entries = {e.get("symbol"): e for e in prev_typed.get("symbols") or [] if e.get("symbol")}
    changed = halt_changes(prev_entries, h.halts.get("halts", []), now, pending).changed
    if not changed:
        return _unchanged(h.existing, **({"pending_lifts": dict(pending)} if pending else {}))
    typed, limitations, halts_ok = build_eligibility(
        rt._session_date, h.rows, now, providers=h.providers, scan_intelligence_id=h.scan.get("intelligence_id")
    )
    if not halts_ok:
        return _unchanged(h.existing, reason="halts feed unavailable on rebuild")
    typed = carry_forward_halts(typed, prev_entries, changed)
    logger.info(
        "pipeline: eligibility halt status changed session=%s %s",
        rt._session_date,
        ", ".join(f"{s}:{a}->{b}" for s, (a, b) in sorted(changed.items())),
    )
    result = rt._publish_eligibility(typed, limitations, halts_ok, h.existing)
    for sym in changed:
        pending.pop(sym, None)
    return {**result, "halt_changes": {s: list(v) for s, v in changed.items()}}


def run_eligibility_halt_refresh(rt: DeterministicSkillRunner, providers: Any = None) -> dict[str, Any]:
    """Regular-session halt re-check (every 5 min, 09:30 → close); see the module docstring.

    Re-reads the trade-halts feed (cached provider) for the symbols in the current
    COMPLETE EligibilityAssessment and supersedes it — recomputed in full with
    ``build_eligibility`` on the same scan symbols — ONLY when some symbol's
    ``halt_status`` changed. No change, feed unavailable, or a rebuild without the halts
    feed → nothing published. Without a COMPLETE record for the latest scan this falls
    back to ``run_eligibility`` (first publish / retry of an INSUFFICIENT_DATA record).
    """
    from alt_agi.pipeline.event_risk import EventProviders  # noqa: PLC0415

    existing, scan, rows = _current_record(rt)
    if existing is None:
        return rt.run_eligibility(providers=providers)
    if scan is None:
        return dict(NO_SCAN)
    providers = providers or EventProviders()
    halts = providers.halts()
    if not halts.get("available"):
        return _unchanged(existing, reason=halts.get("error") or "halts feed unavailable")
    return _recheck(rt, HaltRecheck(existing, scan, rows, providers, halts))
