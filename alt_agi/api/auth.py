"""Simple Bearer token authentication."""
from __future__ import annotations

from fastapi import HTTPException, Request, status

from alt_agi.config import settings


def require_token(request: Request) -> None:
    if not settings.require_auth:
        return
    if not settings.API_TOKEN:
        raise HTTPException(status_code=503, detail="API_TOKEN not configured")
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer ") or auth[7:] != settings.API_TOKEN:
        raise HTTPException(status_code=401, detail="Unauthorized")
