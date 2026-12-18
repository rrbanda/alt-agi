"""Kill switch and position sizing use cases.

Kill-switch state is persisted in DuckDB (``risk_halt_state`` + append-only
``risk_halt_events``, storage/ops_store.py) behind a read-through cache keyed by the
DuckDatabase instance, so a fresh database (restart, tests) always reloads from disk.
Writes go to DuckDB first. A halted system stays halted across restarts.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from alt_agi.analytics.risk import kelly_position_size
from alt_agi.contracts.errors import ServiceUnavailable, ValidationFailed
from alt_agi.storage.duckdb_database import DuckDatabase, get_duck
from alt_agi.storage.ops_store import OpsRepo
from alt_agi.runtime import get_runtime

logger = logging.getLogger("alt_agi.api.risk")


@dataclass
class HaltStateCache:
    """Read-through cache of the persisted kill-switch state (on ``AppRuntime``)."""

    db: Any = None
    state: dict[str, Any] | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


def _cache() -> HaltStateCache:
    return get_runtime().slot(HaltStateCache)


def cached_state() -> dict[str, Any] | None:
    """The last loaded kill-switch state (metrics collector; no I/O)."""
    return _cache().state


async def load_halt_state(db: DuckDatabase | None = None, *, force: bool = False) -> dict[str, Any]:
    db = db or get_duck()
    cache = _cache()
    async with cache.lock:
        if force or cache.db is not db or cache.state is None:
            state = await OpsRepo(db).get_halt_state()
            cache.db, cache.state = db, state
            if not state["trading_allowed"]:
                logger.warning(
                    "risk: trading HALTED (persisted) reason=%r set_by=%s halted_at=%s",
                    state["halt_reason"],
                    state["set_by"],
                    state["halted_at"],
                )
        return dict(cache.state)


async def risk_status() -> dict[str, Any]:
    """The persisted halt state; 503 when it cannot be read (consumers treat it as HALTED)."""
    try:
        return await load_halt_state()
    except Exception as exc:
        logger.error("risk: cannot read persisted halt state: %s", exc)
        raise ServiceUnavailable(detail="Halt state unavailable — treat as HALTED") from exc


@dataclass(frozen=True)
class HaltCommand:
    """Set (halt=True) or clear the kill switch; ``actor`` is the authenticated principal."""

    halt: bool
    reason: str | None
    actor: str
    request_id: str | None = None

    @classmethod
    def from_body(cls, body: dict[str, Any], actor: str, request_id: str | None) -> HaltCommand:
        """POST /v1/risk/halt body: halt defaults to true; any ``set_by`` is ignored."""
        halt = bool(body.get("halt", True))
        reason = body.get("reason") or ("Manual halt" if halt else None)
        return cls(halt, str(reason)[:500] if reason is not None else None, actor, request_id)


async def apply_halt(cmd: HaltCommand) -> dict[str, Any]:
    db = get_duck()
    cache = _cache()
    async with cache.lock:
        state = await OpsRepo(db).set_halt(halt=cmd.halt, reason=cmd.reason, actor=cmd.actor, request_id=cmd.request_id)
        cache.db, cache.state = db, state
    logger.warning("risk: trading %s by=%s reason=%r", "HALTED" if cmd.halt else "REINSTATED", cmd.actor, cmd.reason)
    return {"trading_allowed": state["trading_allowed"], "updated_at": state["updated_at"], "set_by": state["set_by"]}


async def halt_events(limit: int) -> dict[str, Any]:
    items = await OpsRepo(get_duck()).list_halt_events(limit)
    return {"items": items, "count": len(items)}


@dataclass(frozen=True)
class PositionSizeRequest:
    symbol: str
    account_equity: str
    entry_price: str
    stop_loss: str
    risk_pct: str = "0.01"
    max_fraction: str = "0.10"


def _decimals(req: PositionSizeRequest) -> tuple[Decimal, Decimal, Decimal, Decimal, Decimal]:
    try:
        return (
            Decimal(req.account_equity),
            Decimal(req.entry_price),
            Decimal(req.stop_loss),
            Decimal(req.risk_pct),
            Decimal(req.max_fraction),
        )
    except Exception as exc:
        raise ValidationFailed(detail=f"Invalid decimal parameter: {exc}") from exc


def position_size(req: PositionSizeRequest) -> dict[str, Any]:
    """ATR-based Kelly sizing capped at max_fraction of equity (422 on invalid inputs)."""
    eq, ep, sl, rp, mf = _decimals(req)
    if eq <= 0:
        raise ValidationFailed(detail="account_equity must be positive")
    if ep <= 0:
        raise ValidationFailed(detail="entry_price must be positive")
    if rp <= 0 or rp > Decimal("0.25"):
        raise ValidationFailed(detail="risk_pct must be between 0 and 0.25")
    if mf <= 0 or mf > Decimal("1"):
        raise ValidationFailed(detail="max_fraction must be between 0 and 1")
    result = kelly_position_size(
        account_equity=eq, risk_per_trade_pct=rp, entry_price=ep, stop_loss=sl, max_fraction_cap=mf
    )
    return {"symbol": req.symbol, **result}
