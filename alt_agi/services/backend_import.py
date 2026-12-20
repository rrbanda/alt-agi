"""Backend import use cases — contacts only explicitly configured backend locations.

One implementation, three thin callers — every snapshot imported from alt-backend is
validated and stored by ``store_backend_snapshots``:

* ``import_from_backend`` — POST /v1/import/backend (admin): verifies the exporter is a
  production deployment (fail closed) first.
* ``import_session_candidates`` — the pipeline's CANDIDATES auto-import at the OR freeze
  (pipeline/runner.py), stamped with the pipeline principal.
* the post-close EXECUTIONS / PERFORMANCE / DECISION / SIGNALS import
  (services/post_close_import.py), which calls ``store_backend_snapshots`` directly.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from alt_agi.adapters.backend import BackendAdapter, BackendUnavailableError
from alt_agi.config import settings
from alt_agi.contracts.errors import DomainError, ServiceUnavailable, ValidationFailed
from alt_agi.services import provenance
from alt_agi.services.household import household_link_errors
from alt_agi.services.snapshots import pipeline_import_row, snapshot_repo, snapshot_row, validate_snapshot
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.duckdb_repositories import ConflictError

logger = logging.getLogger(__name__)

RowBuilder = Callable[[dict[str, Any], str], dict[str, Any]]


async def _verify_production_backend(adapter: BackendAdapter) -> None:
    """422 PROVENANCE_REJECTED for a test exporter; 503 PROVENANCE_UNVERIFIABLE when the
    capabilities cannot be read (FAIL CLOSED, not open)."""
    try:
        cap = await adapter.capabilities()
        if not cap.get("is_production_deployment", False):
            raise ValidationFailed(
                detail={
                    "error": "PROVENANCE_REJECTED",
                    "detail": "Backend exporter is a test deployment (installation_id in test set). "
                    "Data cannot be imported as PAPER_ACTUAL. Deploy the reader against the "
                    "authoritative production database.",
                    "provenance_warning": cap.get("provenance_warning"),
                    "installation_id": cap.get("installation_id"),
                },
            )
    except DomainError:
        raise
    except Exception as exc:
        raise ServiceUnavailable(
            detail={
                "error": "PROVENANCE_UNVERIFIABLE",
                "detail": f"Cannot verify backend provenance: {exc}. Refusing import to prevent mislabeled data.",
            },
        ) from exc


async def import_from_backend(body: dict[str, Any], principal: Any) -> dict[str, Any]:
    """Fetch snapshots from alt-backend's intelligence export API and store them."""
    if not settings.BACKEND_BASE_URL:
        raise ServiceUnavailable(
            detail="BACKEND_BASE_URL not configured — set ALT_AGI_BACKEND_BASE_URL to enable backend import",
        )
    adapter = BackendAdapter()
    if not await adapter.is_available():
        raise ServiceUnavailable(
            detail="Backend intelligence export interface unavailable — check BACKEND_BASE_URL and backend health",
        )
    # Verify backend is a production deployment before importing as PAPER_ACTUAL
    await _verify_production_backend(adapter)
    try:
        # Use import_snapshots() which fetches full payload via /snapshots/{id}
        # (listing returns only metadata; full detail requires individual retrieval)
        snapshots = await adapter.import_snapshots(
            snapshot_type=body.get("snapshot_type"), session_date=body.get("session_date")
        )
    except BackendUnavailableError as exc:
        raise ServiceUnavailable(detail=str(exc)) from exc
    if not snapshots:
        raise ServiceUnavailable(detail="Backend returned no snapshots — no data was imported")
    return await store_backend_snapshots(snapshots, produced_by=getattr(principal, "name", None))


def backend_row(snap: dict[str, Any], producer: str) -> dict[str, Any]:
    """Repository row for a validated backend snapshot (admin and post-close imports)."""
    row = snapshot_row(snap, default_source_ref="backend", default_quality="PARTIAL")
    row["produced_by"] = producer
    return row


async def _store_one(
    repo: Any, snap: dict[str, Any], producer: str, row_builder: RowBuilder
) -> tuple[str | None, list[str] | None]:
    """(insert result or None, rejection errors or None) for one valid snapshot."""
    row = row_builder(snap, producer)
    try:
        return await repo.insert(row), None
    except ConflictError:
        return None, ["Conflicting content for existing ID"]
    except Exception as exc:
        return None, [str(exc)]


async def store_backend_snapshots(
    snapshots: list[dict[str, Any]], *, produced_by: str | None = None, row_builder: RowBuilder | None = None
) -> dict[str, Any]:
    """Validate and store backend snapshots through the canonical snapshot path.

    ``produced_by`` is the authenticated principal (admin import); in-process callers
    leave it None and the rows are stamped with the pipeline principal's name.
    ``row_builder(snap, producer)`` builds the repository row (default ``backend_row``).
    Returns {"imported", "skipped", "rejected", "total", "snapshot_ids"}.
    """
    producer = produced_by or provenance.pipeline_principal_name()
    repo = snapshot_repo()
    imported = skipped = 0
    rejected: list[dict] = []
    stored_ids: list[str] = []
    for snap in snapshots:
        snap_id = snap.get("snapshot_id")
        if not snap_id:
            skipped += 1
            continue
        # Run the same validation as normal snapshot publication
        errors: list[str] | None = validate_snapshot(snap)
        if not errors:
            errors = await household_link_errors(snap)
        result = None
        if not errors:
            result, errors = await _store_one(repo, snap, producer, row_builder or backend_row)
        if errors:
            rejected.append({"snapshot_id": snap_id, "errors": errors})
        else:
            stored_ids.append(snap_id)
        imported += result == "created"
        skipped += result != "created"
    if imported > 0:
        await get_duck().checkpoint()
    return {
        "imported": imported,
        "skipped": skipped,
        "rejected": rejected,
        "total": len(snapshots),
        "snapshot_ids": stored_ids,
    }


async def import_session_candidates(session_date: str) -> int:
    """The pipeline's CANDIDATES auto-import for ``session_date``: fetch from alt-backend
    and store through ``store_backend_snapshots`` as the pipeline principal. Rows are built
    by ``pipeline_import_row`` (byte-for-byte the historical auto-import row, so canonical
    digests do not change). Returns the number of snapshots newly created; raises when the
    backend cannot be reached (the caller retries on its next poll)."""
    snapshots = await BackendAdapter().import_snapshots(snapshot_type="CANDIDATES", session_date=session_date)
    if not snapshots:
        logger.warning("pipeline: auto-import returned no CANDIDATES snapshots session=%s", session_date)
        return 0
    result = await store_backend_snapshots(snapshots, row_builder=pipeline_import_row)
    for rejected in result["rejected"]:
        logger.warning("pipeline: auto-import snapshot %s rejected: %s", rejected["snapshot_id"], rejected["errors"])
    return int(result["imported"])
