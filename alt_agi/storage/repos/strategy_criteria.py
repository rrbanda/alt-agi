"""Storage of the person's paper -> live criteria per strategy (SQL lives here only)."""

from __future__ import annotations

import json
from typing import Any

from alt_agi.storage.duckdb_database import DuckDatabase
from alt_agi.storage.repos.common import now_utc


class StrategyCriteriaRepo:
    def __init__(self, db: DuckDatabase) -> None:
        self._db = db

    async def get(self, strategy_id: str) -> dict[str, Any] | None:
        db = self._db

        def _do() -> tuple[Any, ...] | None:
            return db._db.execute(
                "SELECT criteria, set_by, updated_at FROM strategy_live_criteria WHERE strategy_id=?", [strategy_id]
            ).fetchone()

        row = await db.run_async(_do)
        if row is None:
            return None
        criteria = row[0] if isinstance(row[0], dict) else json.loads(row[0])
        return {"criteria": criteria, "set_by": row[1], "updated_at": str(row[2])}

    async def put(self, strategy_id: str, criteria: dict[str, Any], set_by: str) -> bool:
        """Store the criteria; True when created, False when replaced."""
        db = self._db

        def _do() -> bool:
            now = now_utc()
            exists = db._db.execute(
                "SELECT 1 FROM strategy_live_criteria WHERE strategy_id=?", [strategy_id]
            ).fetchone()
            if exists:
                db._db.execute(
                    "UPDATE strategy_live_criteria SET criteria=?, set_by=?, updated_at=? WHERE strategy_id=?",
                    [json.dumps(criteria), set_by, now, strategy_id],
                )
                return False
            db._db.execute(
                "INSERT INTO strategy_live_criteria (strategy_id, criteria, set_by, recorded_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?)",
                [strategy_id, json.dumps(criteria), set_by, now, now],
            )
            return True

        return await db.run_async(_do)
