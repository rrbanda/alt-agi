"""Admin audit trail — middleware that persists every admin-scope request.

``require_token`` flags admin-scope requests on ``request.state.admin_audit``
(with actor + query/body params). After the response is produced this
middleware appends one row to ``admin_audit_log`` with the status code and an
outcome of ALLOWED (2xx/3xx), DENIED (401/403) or ERROR (anything else).
Audit-write failures are logged and never change the response.

GET /v1/audit/admin — read the audit log (admin scope).
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Query
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

from alt_agi.api.auth import require_scope
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.ops_store import OpsRepo

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/audit", tags=["audit"])


def _outcome(status: int) -> str:
    if status in (401, 403):
        return "DENIED"
    if status < 400:
        return "ALLOWED"
    return "ERROR"


class AdminAuditMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        info = getattr(request.state, "admin_audit", None)
        if info:
            try:
                await OpsRepo(get_duck()).append_admin_audit(
                    actor=info.get("actor", "unknown"),
                    authenticated=bool(info.get("authenticated")),
                    method=request.method,
                    path=request.url.path,
                    params=info.get("params", {}),
                    status_code=response.status_code,
                    outcome=_outcome(response.status_code),
                    request_id=getattr(request.state, "request_id", None),
                    client_ip=request.client.host if request.client else None,
                )
            except Exception as exc:  # never let auditing break the response
                logger.error("admin audit write failed path=%s: %s", request.url.path, exc)
        return response


@router.get("/admin")
async def admin_audit_log(
    limit: int = Query(100, ge=1, le=1000),
    _principal=Depends(require_scope("admin")),
) -> dict:
    """Append-only audit trail of admin actions (newest first)."""
    items = await OpsRepo(get_duck()).list_admin_audit(limit)
    return {"items": items, "count": len(items)}
