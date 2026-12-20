"""Persona-profile storage. SQL for ``persona_profiles`` lives here only.

Custom profiles only: builtin profiles (ALT-ORB-01) are code (``contracts.profile``) and are
never written here.
"""

from __future__ import annotations

import json
from typing import Any

from alt_agi.contracts.profile import PersonaProfile
from alt_agi.storage.duckdb_database import DuckDatabase
from alt_agi.storage.repos.common import now_utc

_COLUMNS = "strategy_id, template, document, recorded_at, updated_at"


def _profile(row: tuple[Any, ...]) -> PersonaProfile:
    document = row[2] if isinstance(row[2], dict) else json.loads(row[2])
    return PersonaProfile.model_validate({**document, "recorded_at": row[3]})


class ProfileRepo:
    def __init__(self, db: DuckDatabase) -> None:
        self._db = db

    async def get(self, strategy_id: str) -> PersonaProfile | None:
        db = self._db

        def _do() -> tuple[Any, ...] | None:
            return db._db.execute(
                f"SELECT {_COLUMNS} FROM persona_profiles WHERE strategy_id=?",  # noqa: S608
                [strategy_id],
            ).fetchone()

        row = await db.run_async(_do)
        return _profile(row) if row is not None else None

    async def list_profiles(self) -> list[PersonaProfile]:
        db = self._db

        def _do() -> list[tuple[Any, ...]]:
            return db._db.execute(
                f"SELECT {_COLUMNS} FROM persona_profiles ORDER BY strategy_id"  # noqa: S608
            ).fetchall()

        return [_profile(row) for row in await db.run_async(_do)]

    async def upsert(self, profile: PersonaProfile) -> bool:
        """Store ``profile``; True when it was created, False when an existing one was replaced."""
        db = self._db
        document = profile.model_dump(mode="json", exclude={"recorded_at"})

        def _do() -> bool:
            now = now_utc()
            existed = db._db.execute(
                "SELECT 1 FROM persona_profiles WHERE strategy_id=?", [profile.strategy_id]
            ).fetchone()
            if existed:
                db._db.execute(
                    "UPDATE persona_profiles SET template=?, document=?, updated_at=? WHERE strategy_id=?",
                    [profile.template, json.dumps(document), now, profile.strategy_id],
                )
                return False
            db._db.execute(
                f"INSERT INTO persona_profiles ({_COLUMNS}) VALUES (?, ?, ?, ?, ?)",  # noqa: S608
                [profile.strategy_id, profile.template, json.dumps(document), now, now],
            )
            return True

        return await db.run_async(_do)
