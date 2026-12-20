"""Store one advise profile's book from a read-only paper account.

Runs at 16:02 ET, before the 16:05 profile checks. Disabled until a strategy id
and paper credentials are set. The opening-range gate is never this import.
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import date, datetime, UTC
from typing import Any

from alt_agi.adapters.alpaca_paper import (
    BookUnreadable,
    PaperReadError,
    book_from_paper,
    fetch_paper_account,
    is_paper_host,
)
from alt_agi.config import secret_value, settings
from alt_agi.market_calendar import session_date_et
from alt_agi.services.principals import Principal
from alt_agi.services.profiles import get_profile, is_orb_gate
from alt_agi.services.provenance import is_deterministic_producer, pipeline_principal_name
from alt_agi.services.snapshots import create_snapshot
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.repos.common import ConflictError

logger = logging.getLogger(__name__)


async def _blocked(strategy_id: str, key: str, secret: str, expected: str) -> str | None:
    """Why the import must not run (checked before any request), or None."""
    if not strategy_id or not key or not secret or not expected or _principal() is None:
        return "not_configured"
    if not is_paper_host(settings.ALPACA_BASE_URL):
        return "paper_only"
    if await is_orb_gate(get_duck(), strategy_id):
        return "opening_range_gate"
    profile = await get_profile(strategy_id)
    if profile is None or profile.decision_right != "advise":
        return "not_an_advise_profile"
    return None


def _principal() -> Principal | None:
    name = pipeline_principal_name()
    if not is_deterministic_producer(name):
        return None
    return Principal(name=name, scopes=frozenset({"write"}))


async def import_paper_book(on: date | None = None, *, fetch: Any = None) -> dict[str, Any]:
    """Read the configured paper account into an EQUITY_BOOK for that profile. Paper only."""
    strategy_id = settings.PAPER_ACCOUNT_STRATEGY_ID.strip()
    key = secret_value(settings.ALPACA_API_KEY)
    secret = secret_value(settings.ALPACA_API_SECRET)
    expected = settings.ALPACA_EXPECTED_ACCOUNT_NUMBER.strip()
    blocked = await _blocked(strategy_id, key, secret, expected)
    if blocked:
        return {"status": blocked}
    reader = fetch or fetch_paper_account
    try:
        account, positions, fills = await reader(settings.ALPACA_BASE_URL, key, secret)
        book = book_from_paper(account, positions, fills)
        if str(account.get("account_number") or "") != expected:
            return {"status": "account_mismatch"}
    except (PaperReadError, BookUnreadable) as exc:
        logger.warning("paper book for %s was not stored: %s", strategy_id, exc)
        return {"status": "not_stored", "reason": str(exc)}
    day = on or date.fromisoformat(session_date_et())
    return await _store(strategy_id, day, account, book)


async def _store(strategy_id: str, day: date, account: dict[str, Any], book: Any) -> dict[str, Any]:
    payload = book.model_dump(mode="json")
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]
    snapshot_id = f"equity-book-{strategy_id}-{day.isoformat()}-{digest}"
    now = datetime.now(UTC).isoformat()
    body = {
        "snapshot_id": snapshot_id,
        "snapshot_type": "EQUITY_BOOK",
        "context": {
            "installation_id": "paper-account",
            "environment": "paper",
            "account_ref": str(account.get("account_number") or "paper")[:80],
            "strategy_id": strategy_id,
            "strategy_version": "1",
            "config_digest": "paper-account",
            "data_feed": "alpaca-paper",
            "source_type": "PAPER_ACTUAL",
        },
        "source_ref": "alpaca-paper",
        "observed_at": now,
        "available_at": now,
        "quality": "COMPLETE",
        "payload": payload,
    }
    principal = _principal()
    if principal is None:
        return {"status": "not_configured"}
    try:
        stored = await create_snapshot(body, principal)
    except ConflictError:
        return {"status": "not_stored", "reason": "conflict"}
    return {"status": "stored", "snapshot_id": stored["snapshot_id"], "created": stored["created"]}
