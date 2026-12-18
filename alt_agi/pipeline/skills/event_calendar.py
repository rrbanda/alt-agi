"""event-calendar: the session's EventCalendar (macro events + scan-symbol earnings).

fetch (existing record, latest premarket scan, calendar sources via ``build_event_calendar``)
→ compute (record, pure) → publish (``<id>-r<ts>`` superseding on refresh).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

from alt_agi.pipeline.skills.common import (
    intel_id,
    isoformat,
    logger,
    producer_run_id,
    session_valid_until,
    source_evidence,
)

if TYPE_CHECKING:
    from alt_agi.pipeline.deterministic import DeterministicSkillRunner


def _symbols_to_check(
    existing: dict[str, Any] | None, scan: dict[str, Any] | None, refresh: bool
) -> tuple[list[str], dict[str, Any] | None]:
    """(symbols to check, result when the existing record is still good)."""
    symbols: list[str] = [
        c.get("symbol") for c in ((scan or {}).get("typed_output") or {}).get("candidates", []) if c.get("symbol")
    ]
    if existing is None:
        return symbols, None
    checked = set(((existing.get("typed_output") or {}).get("symbols_checked")) or [])
    missing = set(symbols) - checked
    if existing.get("status") == "COMPLETE" and not (refresh and missing) and not (symbols and not checked):
        return [], {"created": False, "existing": existing}
    return sorted(checked | set(symbols)), None


@dataclass(frozen=True)
class CalendarBuild:
    """What ``build_event_calendar`` returned, plus the record it revises (if any)."""

    typed: dict[str, Any]
    limitations: list[str]
    status: str
    now: datetime
    existing: dict[str, Any] | None


def build_event_calendar_record(rt: DeterministicSkillRunner, b: CalendarBuild) -> dict[str, Any]:
    """The EventCalendar record (pure given the runner's scope)."""
    sd, typed, now, existing = rt._session_date, b.typed, b.now, b.existing
    base_id = intel_id("event-calendar", sd)
    supersedes = existing.get("intelligence_id") if existing and rt._supersedable(existing, "event-calendar") else None
    n_high = sum(1 for e in typed["market_events"] if e["importance"] == "HIGH")
    return {
        "intelligence_id": base_id if existing is None else f"{base_id}-r{int(now.timestamp())}",
        "supersedes_id": supersedes,
        "producer_run_id": producer_run_id(sd),
        "skill_name": "event-calendar",
        "skill_version": "1.0.0",
        "model_id": "deterministic",
        "context": rt._ctx,
        "input_snapshot_ids": [],
        "as_of": isoformat(now),
        "valid_until": session_valid_until(sd, now),
        "status": b.status,
        "evidence": source_evidence(sd, "event-calendar", typed["sources"], now),
        "findings": [
            {
                "finding": (
                    f"{len(typed['market_events'])} market events ({n_high} HIGH), "
                    f"{len(typed['earnings'])} scan-symbol earnings reports."
                ),
            }
        ],
        "metrics": {
            "market_event_count": len(typed["market_events"]),
            "high_importance_count": n_high,
            "earnings_count": len(typed["earnings"]),
            "symbols_checked": len(typed["symbols_checked"]),
            "high_importance_in_session": typed["high_importance_in_session"],
            "is_early_close": typed["is_early_close"],
        },
        "typed_output": typed,
        "typed_output_type": "EventCalendar",
        "summary": (
            f"Event calendar {sd}: "
            + (", ".join(f"{e['event_type']}@{e['time_et']}" for e in typed["market_events"]) or "no market events")
            + f"; earnings for {len(typed['earnings'])} scan symbols."
        ),
        "limitations": b.limitations,
    }


def run_event_calendar(rt: DeterministicSkillRunner, refresh: bool = False, providers: Any = None) -> dict[str, Any]:
    """Publish the session's EventCalendar (macro events + scan-symbol earnings).

    Idempotent per session date. ``refresh=True`` (late-scan slot) supersedes the
    existing record only when the latest premarket scan has symbols it did not check.
    """
    from alt_agi.pipeline.event_risk import build_event_calendar  # noqa: PLC0415

    existing = rt._latest_public("EventCalendar")
    scan = rt._latest_public("PremktScanResult")
    symbols, done = _symbols_to_check(existing, scan, refresh)
    if done is not None:
        return done
    typed, limitations, macro_ok = build_event_calendar(rt._session_date, symbols, rt.now(), providers=providers)
    now = rt.now()
    status = "COMPLETE" if macro_ok else "INSUFFICIENT_DATA"
    if existing is not None and not macro_ok and existing.get("status") != "COMPLETE":
        # Sources still down: do not stack identical INSUFFICIENT_DATA records every poll.
        return {"created": False, "existing": existing, "status": existing.get("status")}
    record = build_event_calendar_record(rt, CalendarBuild(typed, limitations, status, now, existing))
    result = rt._post("/v1/intelligence", record)
    logger.info(
        "pipeline: event-calendar published session=%s events=%d earnings=%d status=%s",
        rt._session_date,
        len(typed["market_events"]),
        len(typed["earnings"]),
        status,
    )
    return {**result, "status": status}
