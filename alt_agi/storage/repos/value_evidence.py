"""value_evidence storage (spec 0021; SQL lives here only): stored lever / gate reports per evidence state."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from alt_agi.storage.duckdb_database import DuckDatabase

_EVIDENCE_TYPES = ["TRADE_OUTCOME", "DECISION", "SKIP_REPLAY", "SIGNALS"]


class ValueEvidenceRepo:
    def __init__(self, db: DuckDatabase) -> None:
        self._db = db

    async def get(self, key: str) -> dict[str, Any] | None:
        db = self._db
        row = await db.run_async(
            lambda: db._db.execute("SELECT report FROM value_evidence WHERE evidence_key=?", [key]).fetchone()
        )
        if row is None:
            return None
        return row[0] if isinstance(row[0], dict) else json.loads(row[0])

    async def put(self, key: str, kind: str, params_key: str, report: dict[str, Any]) -> None:
        """Store this evidence state's report and drop the query's older ones (only the latest is kept)."""
        db = self._db

        def tx() -> None:
            db._db.execute("DELETE FROM value_evidence WHERE params_key = ? AND evidence_key <> ?", [params_key, key])
            db._db.execute(
                "INSERT INTO value_evidence (evidence_key, kind, params_key, report, computed_at) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT (evidence_key) DO NOTHING",
                [key, kind, params_key, json.dumps(report, default=str), datetime.now(UTC)],
            )

        await db.run_async(tx)

    async def fingerprint(self, environment: str, strategy_id: str | None) -> list[Any]:
        """The evidence state the reports read: count and latest recorded time of the account's trade /
        decision / replay / signal snapshots, and of the strategy's CandidateRanking records (the gate's tiers)."""
        db = self._db

        def q() -> list[Any]:
            snaps = db._db.execute(
                "SELECT count(*), max(recorded_at) FROM snapshots WHERE list_contains(?::VARCHAR[], snapshot_type) "
                "AND environment = ? AND (? IS NULL OR strategy_id = ?)",
                [_EVIDENCE_TYPES, environment, strategy_id, strategy_id],
            ).fetchone()
            ranks = db._db.execute(
                "SELECT count(*), max(recorded_at) FROM intelligence WHERE typed_output_type = 'CandidateRanking' "
                "AND environment = ? AND (? IS NULL OR strategy_id = ?)",
                [environment, strategy_id, strategy_id],
            ).fetchone()
            return [[int(r[0]), str(r[1])] if r else [0, None] for r in (snaps, ranks)]

        return await db.run_async(q)
