"""Attention lists from records alt-agi already stores: the deterministic premarket gap scan
(PremktScanResult, PUBLIC_OBSERVATION) of each session — unusual-volume gappers, the textbook
attention stocks. Read-only; None when no scan was stored for the session."""

from __future__ import annotations

from datetime import date

from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.repos.intelligence import IntelligenceFilter, IntelligenceRepo

SOURCE = "alt-agi premarket gap scan (PremktScanResult)"


async def scan_symbols(day: date) -> set[str] | None:
    """Every symbol on that session's premarket scans (a late re-scan included), or None."""
    rows = await IntelligenceRepo(get_duck()).query(
        IntelligenceFilter(
            typed_output_type="PremktScanResult",
            session_date=day.isoformat(),
            environment=None,
            exclude_expired=False,
            exclude_fixtures=True,
            exclude_superseded=False,
            limit=10,
        )
    )
    if not rows:
        return None
    return {str(c.get("symbol")) for r in rows for c in (r.get("typed_output") or {}).get("candidates") or []}
