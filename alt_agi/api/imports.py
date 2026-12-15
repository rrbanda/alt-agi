"""Backend import endpoint — contacts only explicitly configured backend locations.

Uses the same canonical validation path as normal snapshot publication.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from alt_agi.api.auth import require_token
from alt_agi.api.snapshots import _validate_snapshot, _repo as _snap_repo
from alt_agi.adapters.backend import BackendAdapter, BackendUnavailableError
from alt_agi.config import settings
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.duckdb_repositories import ConflictError

router = APIRouter(prefix="/v1/import", tags=["import"])


@router.post("/backend")
async def import_from_backend(body: dict[str, Any], _auth=Depends(require_token)) -> dict:
    """Import snapshots from the configured backend intelligence export interface.

    Fetches CANDIDATES (and other snapshot types) from alt-backend's intelligence
    export API and stores them in alt-agi's local DuckDB for pipeline processing.
    Uses the same validation path as normal snapshot publication.
    Requires ALT_AGI_BACKEND_BASE_URL and ALT_AGI_BACKEND_READ_TOKEN to be set.
    """
    if not settings.BACKEND_BASE_URL:
        raise HTTPException(
            status_code=503,
            detail="BACKEND_BASE_URL not configured — set ALT_AGI_BACKEND_BASE_URL to enable backend import",
        )

    adapter = BackendAdapter()
    available = await adapter.is_available()
    if not available:
        raise HTTPException(
            status_code=503,
            detail="Backend intelligence export interface unavailable — check BACKEND_BASE_URL and backend health",
        )

    # Verify backend is a production deployment before importing as PAPER_ACTUAL
    try:
        cap = await adapter.capabilities()
        if not cap.get("is_production_deployment", False):
            raise HTTPException(
                status_code=422,
                detail={
                    "error": "PROVENANCE_REJECTED",
                    "detail": "Backend exporter is a test deployment (installation_id in test set). "
                              "Data cannot be imported as PAPER_ACTUAL. Deploy the reader against the "
                              "authoritative production database.",
                    "provenance_warning": cap.get("provenance_warning"),
                    "installation_id": cap.get("installation_id"),
                },
            )
    except HTTPException:
        raise
    except Exception as exc:
        # Cannot verify provenance — FAIL CLOSED (not open)
        raise HTTPException(
            status_code=503,
            detail={
                "error": "PROVENANCE_UNVERIFIABLE",
                "detail": f"Cannot verify backend provenance: {exc}. Refusing import to prevent mislabeled data.",
            },
        )

    snapshot_type = body.get("snapshot_type")
    session_date = body.get("session_date")

    try:
        # Use import_snapshots() which fetches full payload via /snapshots/{id}
        # (listing returns only metadata; full detail requires individual retrieval)
        snapshots = await adapter.import_snapshots(
            snapshot_type=snapshot_type, session_date=session_date
        )
    except BackendUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc))

    if not snapshots:
        raise HTTPException(
            status_code=503,
            detail="Backend returned no snapshots — no data was imported",
        )

    repo = _snap_repo()
    imported = 0
    skipped = 0
    rejected: list[dict] = []

    for snap in snapshots:
        snap_id = snap.get("snapshot_id")
        if not snap_id:
            skipped += 1
            continue

        # Run the same validation as normal snapshot publication
        errors = _validate_snapshot(snap)
        if errors:
            rejected.append({"snapshot_id": snap_id, "errors": errors})
            skipped += 1
            continue

        context = snap.get("context", {})
        row = {
            "snapshot_id": snap_id,
            "snapshot_type": snap.get("snapshot_type", ""),
            "installation_id": context.get("installation_id", ""),
            "environment": context.get("environment", ""),
            "account_ref": context.get("account_ref", ""),
            "strategy_id": context.get("strategy_id", ""),
            "strategy_version": context.get("strategy_version", ""),
            "config_digest": context.get("config_digest", ""),
            "session_id": context.get("session_id"),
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
        }
        try:
            result = await repo.insert(row)
            if result == "created":
                imported += 1
            else:
                skipped += 1
        except ConflictError:
            rejected.append({"snapshot_id": snap_id, "errors": ["Conflicting content for existing ID"]})
            skipped += 1
        except Exception as exc:
            rejected.append({"snapshot_id": snap_id, "errors": [str(exc)]})
            skipped += 1

    if imported > 0:
        await get_duck().checkpoint()

    return {
        "imported": imported,
        "skipped": skipped,
        "rejected": rejected,
        "total": len(snapshots),
    }
