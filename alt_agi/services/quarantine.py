"""Quarantine use cases — reclassify mislabeled observations without deleting them.

Quarantining a snapshot cascades to every intelligence record citing it in
``input_snapshot_ids`` (same transaction, own quarantine_log entry, original source_type
preserved). The clock is supplied by the caller (the router's ``_now_utc``) so
point-in-time tests can pin ``quarantined_at``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from alt_agi.contracts.core import SourceType
from alt_agi.contracts.errors import NotFound, ValidationFailed
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.repos.quarantine import QuarantineEntry, QuarantineRepo


@dataclass(frozen=True)
class QuarantineSnapshot:
    snapshot_id: str
    reason: str
    note: str
    clock: Callable[[], datetime]

    @classmethod
    def from_body(cls, snapshot_id: str, body: dict[str, Any], clock: Callable[[], datetime]) -> QuarantineSnapshot:
        """422 ``reason required`` when the body has no reason."""
        reason = body.get("reason", "")
        if not reason:
            raise ValidationFailed(detail="reason required")
        return cls(snapshot_id, reason, body.get("note", ""), clock)


async def quarantine_snapshot(cmd: QuarantineSnapshot) -> dict[str, Any]:
    repo = QuarantineRepo(get_duck())
    orig = await repo.snapshot_source_type(cmd.snapshot_id)
    if orig is None:
        raise NotFound(detail=f"Snapshot {cmd.snapshot_id!r} not found")
    entry = QuarantineEntry(cmd.snapshot_id, "snapshot", cmd.reason, orig, cmd.note, cmd.clock())
    outcome = await repo.quarantine(entry)
    return {
        "snapshot_id": cmd.snapshot_id,
        "result": outcome["result"],
        "original_source_type": orig,
        "new_source_type": SourceType.QUARANTINED_FIXTURE.value,
        "cascaded_intelligence_ids": outcome["cascaded_intelligence_ids"],
    }


async def quarantine_log() -> dict[str, Any]:
    rows = await QuarantineRepo(get_duck()).list_log()
    return {
        "items": [
            {
                "record_id": r[0],
                "record_type": r[1],
                "quarantine_reason": r[2],
                "quarantined_at": r[3].isoformat() if isinstance(r[3], datetime) else str(r[3]),
                "original_source_type": r[4],
                "quarantine_note": r[5],
            }
            for r in rows
        ],
        "count": len(rows),
    }
