"""Risk endpoints — kill switch and position sizing.

GET  /v1/risk/status        — trading halt signal for strategy engines (read)
POST /v1/risk/halt          — set/clear halt flag (admin)
POST /v1/risk/reinstate     — clear halt flag (admin)
GET  /v1/risk/halt-events   — append-only halt/reinstate history (read)
GET  /v1/risk/position-size — ATR-based Kelly position sizing

Kill-switch state is persisted in DuckDB (``risk_halt_state`` + append-only
``risk_halt_events``, see storage/ops_store.py). A halted system stays halted
across restarts. The actor is always the authenticated principal — any
``set_by`` in the request body is ignored. If the persisted state cannot be read,
``/status`` returns 503, which strategy engines must treat as a halt.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request

from alt_agi.api.auth import Principal, require_scope, require_token
from alt_agi.services import risk as risk_svc
from alt_agi.services.risk import HaltCommand, load_halt_state  # re-exported: back-compat

__all__ = ["load_halt_state", "router"]

router = APIRouter(prefix="/v1/risk", tags=["risk"])


@router.get("/status")
async def risk_status(_auth=Depends(require_token)) -> dict:
    """Trading halt signal — poll this before entering any position.

    Returns trading_allowed=true when no halt is active. Strategy engines
    should treat any non-200 response as a halt (fail-safe behavior).

    Example:
        GET /v1/risk/status
        → {"trading_allowed": true, "halt_reason": null, "halted_at": null, ...}
    """
    return await risk_svc.risk_status()


@router.post("/halt")
async def set_halt(
    body: dict[str, Any],
    request: Request,
    principal: Principal = Depends(require_scope("admin")),
) -> dict:
    """Set or clear the trading halt flag (admin scope; persisted; audited).

    Body:
        {"halt": true, "reason": "Circuit breaker — VIX spike"}
        {"halt": false}  — reinstate trading
    """
    cmd = HaltCommand.from_body(body, principal.name, getattr(request.state, "request_id", None))
    return await risk_svc.apply_halt(cmd)


@router.post("/reinstate")
async def reinstate(
    request: Request,
    principal: Principal = Depends(require_scope("admin")),
) -> dict:
    """Clear the trading halt (admin scope; persisted; audited)."""
    cmd = HaltCommand(False, None, principal.name, getattr(request.state, "request_id", None))
    return await risk_svc.apply_halt(cmd)


@router.get("/halt-events")
async def halt_events(
    limit: int = Query(100, ge=1, le=1000),
    _auth=Depends(require_token),
) -> dict:
    """Append-only history of HALT / REINSTATE actions (newest first)."""
    return await risk_svc.halt_events(limit)


@router.get("/position-size")
async def position_size(
    symbol: str = Query(..., description="Ticker symbol"),
    account_equity: str = Query(..., description="Account equity in dollars, e.g. 50000"),
    entry_price: str = Query(..., description="Intended entry price"),
    stop_loss: str = Query(..., description="Hard stop price"),
    risk_pct: str = Query("0.01", description="Max risk per trade as decimal fraction (default 0.01 = 1%)"),
    max_fraction: str = Query("0.10", description="Max position as fraction of equity (default 0.10 = 10%)"),
    _auth=Depends(require_token),
) -> dict:
    """ATR-based Kelly position sizing capped at max_fraction of equity.

    Computes how many shares can be bought given the entry/stop spread and
    account risk budget. Never allocates more than max_fraction of equity to
    a single position regardless of Kelly output.

    Example:
        GET /v1/risk/position-size?symbol=NVDA&account_equity=50000&entry_price=510&stop_loss=497.50&risk_pct=0.01
        → {"symbol":"NVDA","max_shares":40,"max_notional":"20400.00","stop_distance":"12.50",
           "risk_dollars":"500.00","kelly_fraction":"0.0408","capped":false}
    """
    req = risk_svc.PositionSizeRequest(symbol, account_equity, entry_price, stop_loss, risk_pct, max_fraction)
    return risk_svc.position_size(req)
