"""Backend import use cases — contacts only explicitly configured backend locations.

``import_from_backend`` (POST /v1/import/backend) verifies the exporter is a production
deployment (fail closed) and stores what it returns through ``store_backend_snapshots``,
the canonical snapshot validation path shared with the post-close import
(agent_tier/post_close_import.py).
"""

from __future__ import annotations

from typing import Any

from alt_agi.adapters.backend import BackendAdapter, BackendUnavailableError
from alt_agi.config import settings
from alt_agi.contracts.errors import DomainError, ServiceUnavailable, ValidationFailed
from alt_agi.services import provenance
from alt_agi.services.snapshots import snapshot_repo, snapshot_row, validate_snapshot
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.duckdb_repositories import ConflictError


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


async def _store_one(repo: Any, snap: dict[str, Any], producer: str) -> tuple[str | None, list[str] | None]:
    """(insert result or None, rejection errors or None) for one valid snapshot."""
    row = snapshot_row(snap, default_source_ref="backend", default_quality="PARTIAL")
    row["produced_by"] = producer
    try:
        return await repo.insert(row), None
    except ConflictError:
        return None, ["Conflicting content for existing ID"]
    except Exception as exc:
        return None, [str(exc)]


async def store_backend_snapshots(snapshots: list[dict[str, Any]], *, produced_by: str | None = None) -> dict[str, Any]:
    """Validate and store backend snapshots through the canonical snapshot path.

    ``produced_by`` is the authenticated principal (admin import); in-process callers
    leave it None and the rows are stamped with the pipeline principal's name.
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
        result = None
        if not errors:
            result, errors = await _store_one(repo, snap, producer)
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
