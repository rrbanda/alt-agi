"""Whether a short is still open, from positions already on the book.

No locate, no borrow fee, and no catalyst-veto call.
"""

from __future__ import annotations

from typing import Any

from alt_agi.contracts.book import EquityBook
from alt_agi.contracts.short_thesis import CoverNote


def build_cover_note(*, symbol: str, book: EquityBook | None) -> dict[str, Any]:
    """Return the stored typed output. Clean means that symbol has no short position."""
    held = book.positions if book is not None else []
    open_short = any(position.symbol == symbol and position.side == "short" for position in held)
    return CoverNote(symbol=symbol, position_open=open_short, clean=not open_short).model_dump(mode="json")
