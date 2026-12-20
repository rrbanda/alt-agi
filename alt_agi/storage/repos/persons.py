"""Person storage (SQL lives here only)."""

from __future__ import annotations

import json
from typing import Any

from alt_agi.contracts.person import Person
from alt_agi.storage.duckdb_database import DuckDatabase
from alt_agi.storage.repos.common import now_utc


def _person(row: tuple[Any, ...]) -> Person:
    document = row[0] if isinstance(row[0], dict) else json.loads(row[0])
    return Person.model_validate({**document, "recorded_at": row[1]})


class PersonRepo:
    def __init__(self, db: DuckDatabase) -> None:
        self._db = db

    async def get(self, person_id: str) -> Person | None:
        db = self._db
        row = await db.run_async(
            lambda: db._db.execute(
                "SELECT document, recorded_at FROM persons WHERE person_id=?", [person_id]
            ).fetchone()
        )
        return _person(row) if row is not None else None

    async def list_persons(self) -> list[Person]:
        db = self._db
        rows = await db.run_async(
            lambda: db._db.execute("SELECT document, recorded_at FROM persons ORDER BY person_id").fetchall()
        )
        return [_person(r) for r in rows]

    async def upsert(self, person: Person) -> bool:
        db = self._db
        document = json.dumps(person.model_dump(mode="json", exclude={"recorded_at"}))

        def _do() -> bool:
            now = now_utc()
            exists = db._db.execute("SELECT 1 FROM persons WHERE person_id=?", [person.person_id]).fetchone()
            if exists:
                db._db.execute(
                    "UPDATE persons SET document=?, updated_at=? WHERE person_id=?", [document, now, person.person_id]
                )
                return False
            db._db.execute(
                "INSERT INTO persons (person_id, document, recorded_at, updated_at) VALUES (?, ?, ?, ?)",
                [person.person_id, document, now, now],
            )
            return True

        return await db.run_async(_do)
