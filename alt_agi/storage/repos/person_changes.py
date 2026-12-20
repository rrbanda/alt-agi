"""person_changes storage (SQL lives here only)."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from alt_agi.contracts.pot_change import ChangeCard
from alt_agi.storage.duckdb_database import DuckDatabase


def _card(row: tuple[Any, ...]) -> ChangeCard:
    document = row[0] if isinstance(row[0], dict) else json.loads(row[0])
    return ChangeCard.model_validate({**document, "status": row[1]})


class PersonChangeRepo:
    def __init__(self, db: DuckDatabase) -> None:
        self._db = db

    async def insert(self, card: ChangeCard) -> None:
        db = self._db
        document = json.dumps(card.model_dump(mode="json"))
        await db.run_async(
            lambda: db._db.execute(
                "INSERT INTO person_changes (change_id, person_id, strategy_id, kind, producer_run_id, card, status,"
                " recorded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    card.change_id,
                    card.person_id,
                    card.strategy_id,
                    card.kind,
                    card.producer_run_id,
                    document,
                    card.status,
                    card.recorded_at,
                ],
            )
        )

    async def get(self, change_id: str) -> ChangeCard | None:
        db = self._db
        row = await db.run_async(
            lambda: db._db.execute(
                "SELECT card, status, undone_at FROM person_changes WHERE change_id=?", [change_id]
            ).fetchone()
        )
        return _card(row) if row is not None else None

    async def for_person(self, person_id: str, limit: int = 50) -> list[ChangeCard]:
        db = self._db
        rows = await db.run_async(
            lambda: db._db.execute(
                "SELECT card, status, undone_at FROM person_changes WHERE person_id=?"
                " ORDER BY recorded_at DESC LIMIT ?",
                [person_id, limit],
            ).fetchall()
        )
        return [_card(r) for r in rows]

    async def ids_for_run(self, run_id: str) -> list[str]:
        db = self._db
        rows = await db.run_async(
            lambda: db._db.execute(
                "SELECT change_id FROM person_changes WHERE producer_run_id=? ORDER BY recorded_at", [run_id]
            ).fetchall()
        )
        return [r[0] for r in rows]

    async def mark_undone(self, change_id: str, at: datetime) -> bool:
        """applied → undone (False when it was not applied)."""
        db = self._db

        def _do() -> bool:
            row = db._db.execute("SELECT status FROM person_changes WHERE change_id=?", [change_id]).fetchone()
            if row is None or row[0] != "applied":
                return False
            db._db.execute("UPDATE person_changes SET status='undone', undone_at=? WHERE change_id=?", [at, change_id])
            return True

        return await db.run_async(_do)
