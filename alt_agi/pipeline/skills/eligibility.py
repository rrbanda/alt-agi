"""eligibility: the session's EligibilityAssessment for the premarket scan symbols.

fetch (latest + earlier COMPLETE scans, existing record, halts / corporate actions /
liquidity via ``build_eligibility``) → compute (record, pure) → publish (``<id>-r<ts>``).
The regular-session halt re-check lives in ``halts.py``.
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

NO_SCAN = {"created": False, "skipped": "no COMPLETE premarket scan for session"}


def _all_session_scans(rt: DeterministicSkillRunner) -> list[dict[str, Any]]:
    try:
        return (
            rt._get(
                "/v1/intelligence",
                params={
                    "typed_output_type": "PremktScanResult",
                    "strategy_id": rt._ctx.get("strategy_id", ""),
                    "session_date": rt._session_date,
                    "exclude_expired": "false",
                    "exclude_superseded": "false",
                    "limit": "50",
                },
            ).get("items")
            or []
        )
    except Exception as exc:
        logger.warning("pipeline: eligibility could not list earlier scans (latest only): %s", exc)
        return []


def union_scan_rows(scan: dict[str, Any], all_scans: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Rows of ``scan`` then of every other COMPLETE scan (newest first), one per symbol (pure)."""
    others = sorted(
        (
            s
            for s in all_scans
            if s.get("status") == "COMPLETE" and s.get("intelligence_id") != scan.get("intelligence_id")
        ),
        key=lambda s: str(s.get("as_of") or ""),
        reverse=True,
    )
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for rec in [scan, *others]:
        for row in (rec.get("typed_output") or {}).get("candidates", []):
            sym = str(row.get("symbol") or "").strip().upper()
            if sym and sym not in seen:
                seen.add(sym)
                rows.append(row)
    return rows


def eligibility_scan_rows(rt: DeterministicSkillRunner) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """(latest COMPLETE scan, rows to assess) for the session.

    Rows are the union of every COMPLETE same-session scan record's candidates
    (early + late, including superseded ones): if the late re-scan lands after the
    worker's ~09:25 freeze, the worker trades the early scan's universe, so its
    symbols must be assessed too. The latest scan's row wins for a symbol in both
    (fresher close / volume) and its symbols come first (corporate-action lookups
    are capped per run).
    """
    scan = rt._latest_public("PremktScanResult")
    if scan is None or scan.get("status") != "COMPLETE":
        return None, []
    return scan, union_scan_rows(scan, _all_session_scans(rt))


@dataclass(frozen=True)
class EligibilityBuild:
    typed: dict[str, Any]
    limitations: list[str]
    halts_ok: bool
    existing: dict[str, Any] | None


def _record_id(base_id: str, existing: dict[str, Any] | None, now: datetime) -> str:
    new_id = base_id if existing is None else f"{base_id}-r{int(now.timestamp())}"
    if existing is not None and existing.get("intelligence_id", "").startswith(new_id):
        # Two revisions within the same second: keep the id unique (no self-supersession).
        new_id = f"{new_id}-{len(existing['intelligence_id'])}"
    return new_id


def build_eligibility_record(rt: DeterministicSkillRunner, b: EligibilityBuild, now: datetime) -> dict[str, Any]:
    """The EligibilityAssessment record (pure given the runner's scope)."""
    sd, typed, existing = rt._session_date, b.typed, b.existing
    supersedes = existing.get("intelligence_id") if existing and rt._supersedable(existing, "eligibility") else None
    blocked = [s["symbol"] for s in typed["symbols"] if not s["eligible"]]
    return {
        "intelligence_id": _record_id(intel_id("eligibility", sd), existing, now),
        "supersedes_id": supersedes,
        "producer_run_id": producer_run_id(sd),
        "skill_name": "eligibility",
        "skill_version": "1.0.0",
        "model_id": "deterministic",
        "context": rt._ctx,
        "input_snapshot_ids": [],
        "as_of": isoformat(now),
        "valid_until": session_valid_until(sd, now),
        "status": "COMPLETE" if b.halts_ok else "INSUFFICIENT_DATA",
        "evidence": source_evidence(sd, "eligibility", typed["sources"], now),
        "findings": [
            {
                "finding": f"{typed['eligible_count']} eligible, {typed['ineligible_count']} ineligible "
                f"of {len(typed['symbols'])} scan symbols.",
                "ineligible": blocked[:50],
            }
        ],
        "metrics": {
            "symbol_count": len(typed["symbols"]),
            "eligible_count": typed["eligible_count"],
            "ineligible_count": typed["ineligible_count"],
            "halted_count": sum(1 for s in typed["symbols"] if s["halt_status"] == "HALTED"),
            "split_flag_count": sum(1 for s in typed["symbols"] if s["split_within_2_sessions"]),
        },
        "typed_output": typed,
        "typed_output_type": "EligibilityAssessment",
        "summary": (
            f"Eligibility {sd}: {typed['eligible_count']}/{len(typed['symbols'])} "
            f"eligible; blocked: {', '.join(blocked[:10]) or 'none'}."
        ),
        "limitations": b.limitations,
    }


def publish_eligibility(
    rt: DeterministicSkillRunner,
    typed: dict[str, Any],
    limitations: list[str],
    halts_ok: bool,
    existing: dict[str, Any] | None,
) -> dict[str, Any]:
    now = rt.now()
    status = "COMPLETE" if halts_ok else "INSUFFICIENT_DATA"
    record = build_eligibility_record(rt, EligibilityBuild(typed, limitations, halts_ok, existing), now)
    result = rt._post("/v1/intelligence", record)
    logger.info(
        "pipeline: eligibility published session=%s eligible=%d/%d status=%s",
        rt._session_date,
        typed["eligible_count"],
        len(typed["symbols"]),
        status,
    )
    return {**result, "status": status}


def run_eligibility(rt: DeterministicSkillRunner, providers: Any = None) -> dict[str, Any]:
    """Publish EligibilityAssessment for the session's premarket scans (log-only for the worker).

    Assesses the union of all same-session scan symbols (see ``eligibility_scan_rows``).
    Re-runs (superseding) whenever the latest scan record it assessed has been superseded.
    Returns {"skipped": ...} without publishing when no scan exists yet.
    """
    from alt_agi.pipeline.event_risk import build_eligibility  # noqa: PLC0415

    scan, rows = rt._eligibility_scan_rows()
    if scan is None:
        return dict(NO_SCAN)
    existing = rt._latest_public("EligibilityAssessment")
    same_scan = existing is not None and (
        (existing.get("typed_output") or {}).get("scan_intelligence_id") == scan.get("intelligence_id")
    )
    if same_scan and existing is not None and existing.get("status") == "COMPLETE":
        return {"created": False, "existing": existing}
    typed, limitations, halts_ok = build_eligibility(
        rt._session_date, rows, rt.now(), providers=providers, scan_intelligence_id=scan.get("intelligence_id")
    )
    if same_scan and existing is not None and not halts_ok:
        # Halts feed still down for the same scan: keep the existing record.
        return {"created": False, "existing": existing, "status": existing.get("status")}
    return rt._publish_eligibility(typed, limitations, halts_ok, existing)
