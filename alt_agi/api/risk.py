"""Risk endpoints — kill switch and position sizing.

GET  /v1/risk/status      — trading halt signal for strategy engines
POST /v1/risk/halt        — set/clear halt flag (admin)
GET  /v1/risk/position-size — ATR-based Kelly position sizing
"""
from __future__ import annotations

import threading
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query

from alt_agi.api.auth import require_token
from alt_agi.analytics.risk import kelly_position_size

router = APIRouter(prefix="/v1/risk", tags=["risk"])

# In-memory halt state — persists for process lifetime.
# A container restart clears the halt; that's intentional (safe-to-trade default).
_halt_lock = threading.Lock()
_halt_state: dict[str, Any] = {
    "trading_allowed": True,
    "halt_reason": None,
    "halted_at": None,
    "reinstated_at": None,
    "set_by": None,
}


@router.get("/status")
async def risk_status(_auth=Depends(require_token)) -> dict:
    """Trading halt signal — poll this before entering any position.

    Returns trading_allowed=true when no halt is active. Strategy engines
    should treat any non-200 response as a halt (fail-safe behavior).

    Example:
        GET /v1/risk/status
        → {"trading_allowed": true, "halt_reason": null, "halted_at": null}
    """
    with _halt_lock:
        return dict(_halt_state)


@router.post("/halt")
async def set_halt(body: dict[str, Any], _auth=Depends(require_token)) -> dict:
    """Set or clear the trading halt flag.

    Body:
        {"halt": true, "reason": "Circuit breaker — VIX spike", "set_by": "admin"}
        {"halt": false}  — reinstate trading
    """
    halt = bool(body.get("halt", True))
    reason = body.get("reason") or ("Manual halt" if halt else None)
    set_by = body.get("set_by", "api")
    now = datetime.now(timezone.utc).isoformat()

    with _halt_lock:
        _halt_state["trading_allowed"] = not halt
        if halt:
            _halt_state["halt_reason"] = reason
            _halt_state["halted_at"] = now
            _halt_state["reinstated_at"] = None
            _halt_state["set_by"] = set_by
        else:
            _halt_state["halt_reason"] = None
            _halt_state["halted_at"] = None
            _halt_state["reinstated_at"] = now
            _halt_state["set_by"] = set_by

    return {"trading_allowed": not halt, "updated_at": now}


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
    try:
        eq = Decimal(account_equity)
        ep = Decimal(entry_price)
        sl = Decimal(stop_loss)
        rp = Decimal(risk_pct)
        mf = Decimal(max_fraction)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"Invalid decimal parameter: {exc}") from exc

    if eq <= 0:
        raise HTTPException(status_code=422, detail="account_equity must be positive")
    if ep <= 0:
        raise HTTPException(status_code=422, detail="entry_price must be positive")
    if rp <= 0 or rp > Decimal("0.25"):
        raise HTTPException(status_code=422, detail="risk_pct must be between 0 and 0.25")
    if mf <= 0 or mf > Decimal("1"):
        raise HTTPException(status_code=422, detail="max_fraction must be between 0 and 1")

    result = kelly_position_size(
        account_equity=eq,
        risk_per_trade_pct=rp,
        entry_price=ep,
        stop_loss=sl,
        max_fraction_cap=mf,
    )
    return {"symbol": symbol, **result}
