"""Snapshot (observation) use cases: validate, build the repository row, publish, read.

Shared by ``POST /v1/snapshots``, the backend import (``services.backend_import``) and the
pipeline's in-process auto-import (``pipeline_import_row``) — one validation path for
every observation that enters the store. Errors are domain errors with exactly the bodies
the router used to build.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from pydantic import ValidationError

from alt_agi.contracts.core import SnapshotType, SourceSnapshot, SourceType
from alt_agi.contracts.errors import NotFound, ValidationFailed
from alt_agi.services.book import equity_book_errors
from alt_agi.services.journal import attach_outcome, profile_record_errors, reference_errors
from alt_agi.services.allocation import allocation_policy_errors
from alt_agi.services.fundamental import fundamental_thesis_errors
from alt_agi.services.household import household_errors, household_link_errors
from alt_agi.services.income import income_policy_errors
from alt_agi.services.retirement import retirement_plan_errors
from alt_agi.services.tactical import tactical_rule_errors
from alt_agi.services.trader_research import (
    event_card_errors,
    futures_plan_errors,
    option_calendar_errors,
    session_sheet_errors,
)
from alt_agi.services.short_thesis import short_thesis_errors
from alt_agi.services.swing import swing_idea_errors
from alt_agi.services.principals import enforce_record_access
from alt_agi.services.provenance import (
    candidate_snapshot_producers,
    evidence_source_error,
    forbid_agent_principal,
    forbid_untrusted_evidence_producer,
)
from alt_agi.storage.duckdb_database import SESSION_DATE_INFERRED_TYPES, SNAPSHOT_PRODUCED_BY_SINCE_KEY, get_duck
from alt_agi.storage.duckdb_repositories import (
    ENVIRONMENT_BOUND_SOURCE_TYPES,
    SnapshotRepo,
    isolation_description,
)

VALID_SNAPSHOT_TYPES = {t.value for t in SnapshotType}
VALID_QUALITY = {"COMPLETE", "PARTIAL", "UNAVAILABLE"}
VALID_SOURCE_TYPES = {st.value for st in SourceType}
_REQUIRED_CONTEXT_FIELDS = (
    "installation_id",
    "environment",
    "account_ref",
    "strategy_id",
    "strategy_version",
    "config_digest",
    "data_feed",
    "source_type",
)
_ACCOUNT_REF_HINT = (
    " (the broker account reference scopes environment isolation and "
    "provenance; it is required on every snapshot type, incl. TRADE_OUTCOME)"
)


def snapshot_repo() -> SnapshotRepo:
    return SnapshotRepo(get_duck())


def parse_ts(v: str) -> datetime:
    """Parse ISO 8601 timestamp, handling both +00:00 and Z suffix."""
    return datetime.fromisoformat(v.replace("Z", "+00:00"))


# ── validation ──────────────────────────────────────────────────────────────


def _timestamp_errors(body: dict[str, Any]) -> list[str]:
    errors = []
    for ts_field in ("observed_at", "available_at"):
        v = body.get(ts_field)
        if not v:
            errors.append(f"{ts_field} required")
            continue
        try:
            ts = parse_ts(v)
        except (ValueError, TypeError):
            errors.append(f"{ts_field} must be ISO 8601 timestamp")
            continue
        if ts.tzinfo is None:
            errors.append(f"{ts_field} must be timezone-aware")
    obs, avail = body.get("observed_at"), body.get("available_at")
    if obs and avail:
        try:
            if parse_ts(avail) < parse_ts(obs):
                errors.append("available_at cannot be before observed_at")
        except (ValueError, TypeError):
            pass
    return errors


def _context_field_errors(ctx: dict[str, Any]) -> list[str]:
    errors = []
    for ctx_field in _REQUIRED_CONTEXT_FIELDS:
        if not ctx.get(ctx_field):
            got = "missing" if ctx_field not in ctx else f"got {ctx.get(ctx_field)!r}"
            hint = _ACCOUNT_REF_HINT if ctx_field == "account_ref" else ""
            errors.append(f"context.{ctx_field} required: must be a non-empty string, {got}{hint}")
    return errors


def _source_type_errors(body: dict[str, Any], ctx: dict[str, Any]) -> list[str]:
    errors = []
    source_type = ctx.get("source_type")
    if source_type not in VALID_SOURCE_TYPES and source_type:
        errors.append(f"context.source_type must be one of {sorted(VALID_SOURCE_TYPES)}")
    required_env = ENVIRONMENT_BOUND_SOURCE_TYPES.get(source_type or "")
    if required_env and ctx.get("environment") != required_env:
        errors.append(
            f"context.source_type {source_type} requires context.environment="
            f"{required_env!r}, got {ctx.get('environment')!r}"
        )
    source_error = evidence_source_error(body.get("snapshot_type"), source_type)
    if source_error and source_type:
        errors.append(source_error)
    return errors


def _contract_model_errors(body: dict[str, Any]) -> list[str]:
    """Contract-model validation (enum values, tz-aware timestamps, ordering).
    content_digest is server-computed, so a placeholder satisfies the model."""
    candidate = {**body, "source_ref": body.get("source_ref") or "", "content_digest": body.get("content_digest") or ""}
    try:
        SourceSnapshot.model_validate(candidate)
    except ValidationError as exc:
        out = []
        for e in exc.errors():
            loc = ".".join(str(part) for part in e["loc"])
            out.append(f"{loc}: {e['msg']}" if loc else e["msg"])
        return out
    return []


def validate_snapshot(body: dict[str, Any]) -> list[str]:
    """Every 422 error for a snapshot body (empty list = valid)."""
    errors: list[str] = []
    if not body.get("snapshot_id"):
        errors.append("snapshot_id required")
    if body.get("snapshot_type") not in VALID_SNAPSHOT_TYPES:
        errors.append(f"snapshot_type must be one of {sorted(VALID_SNAPSHOT_TYPES)}")
    if body.get("quality") not in VALID_QUALITY:
        errors.append(f"quality must be one of {sorted(VALID_QUALITY)}")
    errors += _timestamp_errors(body)
    ctx = body.get("context") or {}
    errors += _context_field_errors(ctx)
    errors += _source_type_errors(body, ctx)
    if "payload" not in body:
        errors.append("payload required")
    errors += equity_book_errors(body)
    errors += profile_record_errors(body)
    errors += swing_idea_errors(body)
    errors += short_thesis_errors(body)
    errors += fundamental_thesis_errors(body)
    errors += income_policy_errors(body)
    errors += allocation_policy_errors(body)
    errors += tactical_rule_errors(body)
    errors += retirement_plan_errors(body)
    errors += household_errors(body)
    errors += session_sheet_errors(body)
    errors += event_card_errors(body)
    errors += futures_plan_errors(body)
    errors += option_calendar_errors(body)
    if not errors:
        errors += _contract_model_errors(body)
    return errors


# ── rows ────────────────────────────────────────────────────────────────────

_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def payload_session_date(payload: Any) -> str | None:
    """``payload.session_date`` when it is a valid ISO date (YYYY-MM-DD), else None."""
    value = payload.get("session_date") if isinstance(payload, dict) else None
    if not isinstance(value, str) or not _ISO_DATE.match(value):
        return None
    try:
        date.fromisoformat(value)
    except ValueError:
        return None
    return value


def resolve_session_date(body: dict[str, Any]) -> tuple[str | None, bool]:
    """(session_date, inferred) for a snapshot body.

    ``context.session_date`` wins. When it is absent and the snapshot is a
    post-session type (``SESSION_DATE_INFERRED_TYPES``), the payload's own ISO
    ``session_date`` is used (alt-backend's orb_eod published TRADE_OUTCOME without
    context.session_date, which hid every outcome from session-scoped reads). An
    inferred date is stored in the ``session_date`` column but is not client-supplied
    context, so it is excluded from the canonical digest (replays stay idempotent).
    """
    ctx = ctx_raw if isinstance(ctx_raw := body.get("context"), dict) else {}
    if ctx.get("session_date"):
        return ctx.get("session_date"), False
    if body.get("snapshot_type") not in SESSION_DATE_INFERRED_TYPES:
        return None, False
    inferred = payload_session_date(body.get("payload"))
    return inferred, inferred is not None


_ROW_CONTEXT_FIELDS = ("installation_id", "environment", "account_ref", "strategy_id", "strategy_version")


def _context_columns(context: dict[str, Any]) -> dict[str, Any]:
    cols: dict[str, Any] = {f: context.get(f, "") for f in _ROW_CONTEXT_FIELDS}
    cols["config_digest"] = context.get("config_digest", "")
    cols["session_id"] = context.get("session_id")
    return cols


def snapshot_row(
    body: dict[str, Any], *, default_source_ref: str = "", default_quality: str | None = None
) -> dict[str, Any]:
    """Flat repository row for a validated snapshot body (shared by POST and import)."""
    context = body.get("context") or {}
    session_date, inferred = resolve_session_date(body)
    return {
        "snapshot_id": body["snapshot_id"],
        "snapshot_type": body.get("snapshot_type", ""),
        **_context_columns(context),
        "session_date": session_date,
        "session_date_inferred": inferred,
        "data_feed": context.get("data_feed", ""),
        "source_type": context.get("source_type", ""),
        "quality": body.get("quality") or default_quality,
        # Producer digest (opaque, optional). The canonical digest used for
        # idempotency is always computed server-side by the repository.
        "content_digest": body.get("content_digest") or "",
        "observed_at": body.get("observed_at", ""),
        "available_at": body.get("available_at", ""),
        "payload": body.get("payload", {}),
        "limitations": body.get("limitations", []),
        "source_ref": body.get("source_ref") or default_source_ref,
    }


def pipeline_import_row(snap: dict[str, Any], producer: str) -> dict[str, Any]:
    """Row for a CANDIDATES snapshot the pipeline auto-imports from alt-backend.

    Kept byte-for-byte as the pipeline always built it (context.session_date only — no
    payload inference — and ``get`` defaults for quality / source_ref), so the canonical
    digests of auto-imported rows do not change."""
    context = snap.get("context", {})
    return {
        "snapshot_id": snap.get("snapshot_id"),
        "snapshot_type": snap.get("snapshot_type", ""),
        **_context_columns(context),
        "session_date": context.get("session_date"),
        "data_feed": context.get("data_feed", ""),
        "source_type": context.get("source_type", ""),
        "quality": snap.get("quality", "PARTIAL"),
        "content_digest": snap.get("content_digest", ""),
        "observed_at": snap.get("observed_at", ""),
        "available_at": snap.get("available_at", ""),
        "payload": snap.get("payload", {}),
        "limitations": snap.get("limitations", []),
        "source_ref": snap.get("source_ref", "backend"),
        "produced_by": producer,
    }


# ── use cases ───────────────────────────────────────────────────────────────


async def create_snapshot(body: dict[str, Any], principal: Any) -> dict[str, Any]:
    """POST /v1/snapshots: agent principals 403, environment access 403, validation 422,
    trusted producers for account-evidence types 403, ConflictError 409."""
    forbid_agent_principal(principal, "snapshots (observations)")
    errors = validate_snapshot(body)
    errors += await household_link_errors(body)
    ctx = ctx_raw if isinstance(ctx_raw := body.get("context"), dict) else {}
    enforce_record_access(principal, ctx.get("source_type"), ctx.get("environment"))
    if errors:
        raise ValidationFailed(detail={"errors": errors})
    missing = await reference_errors(body)
    if missing:
        raise ValidationFailed(detail={"errors": missing})
    # TRADE_OUTCOME / DECISION / SIGNALS / SKIP_REPLAY feed the lever / gate value verdicts:
    # trusted producers only (a leaked write token must not forge a HURTS verdict).
    forbid_untrusted_evidence_producer(principal, body.get("snapshot_type"))

    snapshot_id = body["snapshot_id"]
    row = snapshot_row(body)
    row["produced_by"] = getattr(principal, "name", None)
    repo = snapshot_repo()
    result = await repo.insert(row)  # ConflictError -> 409 (alt_agi.api.errors)
    stored = await repo.get_by_id(snapshot_id)
    canonical = stored.get("canonical_digest") if stored else None
    if result == "exists":
        return {"created": False, "snapshot_id": snapshot_id, "snapshot": stored, "canonical_digest": canonical}
    return {
        "created": True,
        "snapshot_id": snapshot_id,
        "canonical_digest": canonical,
        "content_digest": stored.get("content_digest") if stored else None,
    }


@dataclass(frozen=True)
class SnapshotQuery:
    snapshot_type: str | None = None
    source_type: str | None = None
    strategy_id: str | None = None
    session_date: str | None = None
    environment: str | None = None
    exclude_fixtures: bool = True
    known_at: datetime | None = None
    limit: int = 50
    offset: int = 0
    trusted_candidate_producers: bool = False


async def list_snapshots(q: SnapshotQuery) -> dict[str, Any]:
    """Snapshots newest-recorded first with environment isolation (``known_at`` replays)."""
    producer_filter: dict[str, Any] = {}
    if q.trusted_candidate_producers:
        producer_filter = {
            "produced_by_in": candidate_snapshot_producers(),
            "legacy_before": await get_duck().get_metadata(SNAPSHOT_PRODUCED_BY_SINCE_KEY),
        }
    rows = await snapshot_repo().list(
        **producer_filter,
        known_at=q.known_at,
        snapshot_type=q.snapshot_type,
        source_type=q.source_type,
        strategy_id=q.strategy_id,
        session_date=q.session_date,
        environment=q.environment,
        exclude_fixtures=q.exclude_fixtures,
        limit=q.limit,
        offset=q.offset,
    )
    rows = [await attach_outcome(row) for row in rows]
    return {
        "items": rows,
        "count": len(rows),
        "offset": q.offset,
        "limit": q.limit,
        "has_more": len(rows) == q.limit,
        "known_at": q.known_at.isoformat() if q.known_at else None,
        "isolation": isolation_description(q.environment, q.exclude_fixtures),
    }


async def get_snapshot(snapshot_id: str, principal: Any) -> dict[str, Any]:
    row = await snapshot_repo().get_by_id(snapshot_id)
    if row is None:
        raise NotFound(detail=f"Snapshot {snapshot_id!r} not found")
    ctx = row.get("context") or {}
    enforce_record_access(principal, ctx.get("source_type"), ctx.get("environment"))
    return await attach_outcome(row)
