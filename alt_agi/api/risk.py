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

import asyncio
import logging
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from alt_agi.api.auth import Principal, require_scope, require_token
from alt_agi.analytics.risk import kelly_position_size
from alt_agi.storage.duckdb_database import DuckDatabase, get_duck
from alt_agi.storage.ops_store import OpsRepo

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/risk", tags=["risk"])

# Read-through cache of the persisted state, keyed by the DuckDatabase instance so a
# fresh database (restart, tests) always reloads from disk. Writes go to DuckDB first.
_cache_lock = asyncio.Lock()
_cache: dict[str, Any] = {"db": None, "state": None}


async def load_halt_state(db: DuckDatabase | None = None, *, force: bool = False) -> dict[str, Any]:
    db = db or get_duck()
    async with _cache_lock:
        if force or _cache["db"] is not db or _cache["state"] is None:
            state = await OpsRepo(db).get_halt_state()
            _cache.update(db=db, state=state)
            if not state["trading_allowed"]:
                logger.warning(
                    "risk: trading HALTED (persisted) reason=%r set_by=%s halted_at=%s",
                    state["halt_reason"],
                    state["set_by"],
                    state["halted_at"],
                )
        return dict(_cache["state"])


async def _apply(halt: bool, reason: str | None, principal: Principal, request: Request) -> dict:
    db = get_duck()
    async with _cache_lock:
        state = await OpsRepo(db).set_halt(
            halt=halt,
            reason=reason,
            actor=principal.name,
            request_id=getattr(request.state, "request_id", None),
        )
        _cache.update(db=db, state=state)
    logger.warning(
        "risk: trading %s by=%s reason=%r",
        "HALTED" if halt else "REINSTATED",
        principal.name,
        reason,
    )
    return state


@router.get("/status")
async def risk_status(_auth=Depends(require_token)) -> dict:
    """Trading halt signal — poll this before entering any position.

    Returns trading_allowed=true when no halt is active. Strategy engines
    should treat any non-200 response as a halt (fail-safe behavior).

    Example:
        GET /v1/risk/status
        → {"trading_allowed": true, "halt_reason": null, "halted_at": null, ...}
    """
    try:
        return await load_halt_state()
    except Exception as exc:
        logger.error("risk: cannot read persisted halt state: %s", exc)
        raise HTTPException(status_code=503, detail="Halt state unavailable — treat as HALTED") from exc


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
    halt = bool(body.get("halt", True))
    reason = body.get("reason") or ("Manual halt" if halt else None)
    if reason is not None:
        reason = str(reason)[:500]
    state = await _apply(halt, reason, principal, request)
    return {"trading_allowed": state["trading_allowed"], "updated_at": state["updated_at"], "set_by": state["set_by"]}


@router.post("/reinstate")
async def reinstate(
    request: Request,
    principal: Principal = Depends(require_scope("admin")),
) -> dict:
    """Clear the trading halt (admin scope; persisted; audited)."""
    state = await _apply(False, None, principal, request)
    return {"trading_allowed": state["trading_allowed"], "updated_at": state["updated_at"], "set_by": state["set_by"]}


@router.get("/halt-events")
async def halt_events(
    limit: int = Query(100, ge=1, le=1000),
    _auth=Depends(require_token),
) -> dict:
    """Append-only history of HALT / REINSTATE actions (newest first)."""
    items = await OpsRepo(get_duck()).list_halt_events(limit)
    return {"items": items, "count": len(items)}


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
