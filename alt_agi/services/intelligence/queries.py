"""Read use cases: list / history / export / by id / premarket scan (isolation, expiry,
supersession, point-in-time ``known_at`` and the COPILOT_ANSWER read rule applied)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, UTC
from typing import Any
from zoneinfo import ZoneInfo

from alt_agi.contracts.errors import Forbidden, NotFound, ValidationFailed
from alt_agi.services.copilot import copilot_answer_readable, filter_copilot_answers
from alt_agi.services.intelligence.validation import parse_ts
from alt_agi.services.principals import enforce_record_access
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.duckdb_repositories import IntelligenceFilter, IntelligenceRepo, isolation_description

_ET = ZoneInfo("America/New_York")


def parse_known_at(v: str | None) -> datetime | None:
    """Parse the known_at query parameter; 422 unless a timezone-aware ISO-8601 instant."""
    if v is None or v == "":
        return None
    try:
        dt = parse_ts(v)
    except (ValueError, TypeError, AttributeError):
        raise ValidationFailed(detail="known_at must be an ISO-8601 timestamp") from None
    if dt.tzinfo is None:
        raise ValidationFailed(detail="known_at must be timezone-aware")
    return dt.astimezone(UTC)


@dataclass(frozen=True)
class IntelligenceQuery:
    """GET /v1/intelligence filters (isolation, expiry and supersession applied)."""

    skill_name: str | None = None
    strategy_id: str | None = None
    environment: str | None = None
    account_ref: str | None = None
    session_date: str | None = None
    source_type: str | None = None
    typed_output_type: str | None = None
    as_of_before: str | None = None
    updated_since: str | None = None
    exclude_expired: bool = True
    exclude_fixtures: bool = True
    exclude_superseded: bool = True
    known_at: str | None = None
    limit: int = 50
    offset: int = 0


@dataclass(frozen=True)
class HistoryQuery:
    """GET /v1/intelligence/history filters (expiry and supersession ignored)."""

    strategy_id: str | None = None
    skill_name: str | None = None
    typed_output_type: str | None = None
    source_type: str | None = None
    recorded_after: str | None = None
    recorded_before: str | None = None
    environment: str | None = None
    exclude_fixtures: bool = True
    known_at: str | None = None
    limit: int = 100


def _repo() -> IntelligenceRepo:
    return IntelligenceRepo(get_duck())


async def list_intelligence(q: IntelligenceQuery, principal: Any) -> dict[str, Any]:
    known = parse_known_at(q.known_at)
    rows = await _repo().query(
        IntelligenceFilter(
            known_at=known,
            skill_name=q.skill_name,
            strategy_id=q.strategy_id,
            environment=q.environment,
            account_ref=q.account_ref,
            session_date=q.session_date,
            source_type=q.source_type,
            typed_output_type=q.typed_output_type,
            as_of_before=q.as_of_before,
            updated_since=q.updated_since,
            exclude_expired=q.exclude_expired,
            exclude_fixtures=q.exclude_fixtures,
            exclude_superseded=q.exclude_superseded,
            limit=q.limit,
            offset=q.offset,
        )
    )
    has_more = len(rows) == q.limit
    rows = await filter_copilot_answers(principal, rows)
    return {
        "items": rows,
        "count": len(rows),
        "offset": q.offset,
        "limit": q.limit,
        "has_more": has_more,
        "known_at": known.isoformat() if known else None,
        "isolation": isolation_description(q.environment, q.exclude_fixtures),
    }


async def intelligence_history(q: HistoryQuery, principal: Any) -> dict[str, Any]:
    known = parse_known_at(q.known_at)
    rows = await _repo().historical_query(
        known_at=known,
        strategy_id=q.strategy_id,
        skill_name=q.skill_name,
        typed_output_type=q.typed_output_type,
        source_type=q.source_type,
        recorded_after=q.recorded_after,
        recorded_before=q.recorded_before,
        environment=q.environment,
        exclude_fixtures=q.exclude_fixtures,
        limit=q.limit,
    )
    rows = await filter_copilot_answers(principal, rows)
    return {
        "items": rows,
        "count": len(rows),
        "known_at": known.isoformat() if known else None,
        "isolation": isolation_description(q.environment, q.exclude_fixtures),
    }


async def skill_coverage(strategy_id: str) -> dict[str, Any]:
    return await _repo().skill_coverage(strategy_id=strategy_id)


@dataclass(frozen=True)
class ExportQuery:
    """GET /v1/intelligence/export window (non-fixture records of one strategy)."""

    strategy_id: str
    skill_name: str | None = None
    days: int = 90
    environment: str | None = None
    known_at: str | None = None


async def export_rows(q: ExportQuery, principal: Any) -> list[dict[str, Any]]:
    """Records for the bulk export: non-fixture, recorded within ``days`` of known_at/now."""
    known = parse_known_at(q.known_at)
    anchor = known or datetime.now(UTC)
    cutoff = (anchor - timedelta(days=q.days)).isoformat()
    rows = await _repo().historical_query(
        known_at=known,
        strategy_id=q.strategy_id,
        skill_name=q.skill_name,
        recorded_after=cutoff,
        environment=q.environment,
        exclude_fixtures=True,
        limit=500,
    )
    return await filter_copilot_answers(principal, rows)


async def get_intelligence(intelligence_id: str, principal: Any) -> dict[str, Any]:
    """One record by id: 404, environment access (403), COPILOT_ANSWER readers (403)."""
    row = await _repo().get_by_id(intelligence_id)
    if row is None:
        raise NotFound(detail=f"Intelligence record {intelligence_id!r} not found")
    ctx = row.get("context") or {}
    enforce_record_access(principal, ctx.get("source_type"), ctx.get("environment"))
    if not await copilot_answer_readable(principal, row):
        raise Forbidden(
            detail={
                "error": "COPILOT_FORBIDDEN",
                "principal": getattr(principal, "name", None),
                "detail": "a COPILOT_ANSWER is readable only by its requester, ALT_AGI_COPILOT_PRINCIPALS or admin",
            },
        )
    return row


def _no_scan(today: str, limitations: list[str]) -> dict[str, Any]:
    return {"available": False, "session_date": today, "candidates": [], "limitations": limitations}


async def premarket_scan(session_date: str | None, strategy_id: str | None, known_at: str | None) -> dict[str, Any]:
    """Today's pre-market scan candidates as a flat list (alt-backend's ORB universe)."""
    from alt_agi.adapters.tradingview_screener import clean_scan_rows  # noqa: PLC0415

    known = parse_known_at(known_at)
    # Session dates are US/Eastern trading days, not UTC calendar days.
    today = session_date or (known or datetime.now(UTC)).astimezone(_ET).strftime("%Y-%m-%d")
    # PremktScanResult is PUBLIC_OBSERVATION, so the fail-closed default isolation
    # (no environment → PUBLIC_OBSERVATION only) is exactly the right scope.
    rows = await _repo().query(
        IntelligenceFilter(
            typed_output_type="PremktScanResult",
            session_date=today,
            strategy_id=strategy_id,
            environment=None,
            exclude_expired=True,
            exclude_fixtures=True,
            exclude_superseded=True,
            known_at=known,
            limit=1,
        )
    )
    if not rows:
        return _no_scan(
            today,
            ["No pre-market scan available for this session — alt-backend will use ADV-based universe fallback"],
        )
    record = rows[0]
    typed = record.get("typed_output") or {}
    # Read-time row cleaning: drop only rows that cannot be valid candidates
    # (price under the scan's own floor, missing gap) so a record written while
    # upstream filters were broken never reaches the worker as junk.
    min_price = float((record.get("metrics") or {}).get("min_price") or 5.0)
    candidates, dropped = clean_scan_rows(typed.get("candidates", []), min_price=min_price)
    limitations = list(record.get("limitations", []))
    if any(dropped.values()):
        limitations.append(f"SCAN_ROWS_DROPPED_AT_READ: {dropped}")
    if not candidates:
        return _no_scan(
            today,
            [*limitations, "No valid candidates in stored scan — alt-backend will use ADV-based universe fallback"],
        )
    return {
        "available": True,
        "session_date": today,
        "scan_time": typed.get("scan_time"),
        "total_scanned": typed.get("total_scanned", len(candidates)),
        "candidates": candidates,
        "limitations": limitations,
    }
