"""Validate an EQUITY_BOOK snapshot.

The book is stored through the ordinary snapshot path. It is an account observation
(paper or live), never a public record and never an order.
"""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from alt_agi.contracts.book import EquityBook
from alt_agi.contracts.core import SnapshotType

EQUITY_BOOK = SnapshotType.EQUITY_BOOK.value
_ACCOUNT_SOURCES = frozenset({"PAPER_ACTUAL", "LIVE_ACTUAL"})


def _model_errors(payload: dict[str, Any]) -> list[str]:
    try:
        EquityBook.model_validate(payload)
    except ValidationError as exc:
        out = []
        for err in exc.errors():
            loc = ".".join(str(part) for part in err["loc"])
            out.append(f"payload.{loc}: {err['msg']}" if loc else f"payload: {err['msg']}")
        return out
    return []


def equity_book_errors(body: dict[str, Any]) -> list[str]:
    """422 texts for an EQUITY_BOOK body. Empty for every other snapshot type."""
    if body.get("snapshot_type") != EQUITY_BOOK:
        return []
    errors: list[str] = []
    ctx_raw = body.get("context")
    ctx = ctx_raw if isinstance(ctx_raw, dict) else {}
    source = ctx.get("source_type")
    if source not in _ACCOUNT_SOURCES:
        errors.append("EQUITY_BOOK is an account observation: context.source_type must be PAPER_ACTUAL or LIVE_ACTUAL")
    payload = body.get("payload")
    if not isinstance(payload, dict):
        errors.append("EQUITY_BOOK payload must be an object with cash, positions and fills")
        return errors
    return errors + _model_errors(payload)
