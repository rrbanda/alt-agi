"""Backend import endpoint — thin HTTP adapter over ``alt_agi.services.backend_import``.

Uses the same canonical validation path as normal snapshot publication.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from alt_agi.api.auth import require_token
from alt_agi.services import backend_import
from alt_agi.services.backend_import import store_backend_snapshots  # re-exported: back-compat

__all__ = ["router", "store_backend_snapshots"]

router = APIRouter(prefix="/v1/import", tags=["import"])


@router.post("/backend")
async def import_from_backend(body: dict[str, Any], _auth=Depends(require_token)) -> dict:
    """Import snapshots from the configured backend intelligence export interface.

    Fetches CANDIDATES (and other snapshot types) from alt-backend's intelligence
    export API and stores them in alt-agi's local DuckDB for pipeline processing.
    Uses the same validation path as normal snapshot publication.
    Requires ALT_AGI_BACKEND_BASE_URL and ALT_AGI_BACKEND_READ_TOKEN to be set.
    """
    return await backend_import.import_from_backend(body, _auth)
