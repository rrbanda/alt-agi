"""Persona-profile storage. SQL for ``persona_profiles`` lives here only.

The builtin rows are replaced from code on every connect. A builtin profile is
identity data for a ``strategy_id``. This repository does not submit an order
and does not read or write intelligence.
"""

from __future__ import annotations

import json
from datetime import datetime, UTC
from decimal import Decimal
from typing import Any

import duckdb

from alt_agi.contracts.profile import BUILTIN_PROFILES, PersonaProfile
from alt_agi.storage.duckdb_database import DuckDatabase
from alt_agi.storage.repos.common import in_transaction, now_utc

_COLUMNS = (
    "strategy_id",
    "persona",
    "category",
    "named_strategy",
    "setup",
    "style",
    "horizon",
    "universe",
    "side",
    "decision_right",
    "outcome_window",
    "implementation_id",
    "evidence_types",
    "skill_ids",
    "lever_ids",
    "loss_limit",
    "hard_stop_symbols",
    "always_flat",
    "macro_blackout_minutes",
    "builtin",
    "recorded_at",
)


def _loads(value: Any) -> Any:
    if isinstance(value, str):
        return json.loads(value)
    return value


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _row(profile: PersonaProfile, recorded_at: datetime) -> list[Any]:
    return [
        profile.strategy_id,
        profile.persona,
        profile.category,
        profile.strategy,
        profile.setup,
        profile.style,
        profile.horizon,
        json.dumps(profile.universe.model_dump()),
        profile.side,
        profile.decision_right,
        profile.outcome_window,
        profile.implementation_id,
        json.dumps(list(profile.evidence_types)),
        json.dumps(list(profile.skill_ids)),
        json.dumps(list(profile.lever_ids)),
        None if profile.loss_limit is None else str(profile.loss_limit),
        json.dumps(list(profile.hard_stop_symbols)),
        profile.always_flat,
        profile.macro_blackout_minutes,
        profile.builtin,
        recorded_at,
    ]


def profile_from_row(row: tuple[Any, ...]) -> PersonaProfile:
    data = dict(zip(_COLUMNS, row, strict=True))
    universe = _loads(data["universe"])
    return PersonaProfile(
        strategy_id=data["strategy_id"],
        persona=data["persona"],
        category=data["category"],
        strategy=data["named_strategy"],
        setup=data["setup"],
        style=data["style"],
        horizon=data["horizon"],
        universe=universe,
        side=data["side"],
        decision_right=data["decision_right"],
        outcome_window=data["outcome_window"],
        implementation_id=data["implementation_id"],
        evidence_types=tuple(_loads(data["evidence_types"])),
        skill_ids=tuple(_loads(data["skill_ids"])),
        lever_ids=tuple(_loads(data["lever_ids"])),
        loss_limit=None if data["loss_limit"] is None else Decimal(str(data["loss_limit"])),
        hard_stop_symbols=tuple(_loads(data["hard_stop_symbols"]) or []),
        always_flat=bool(data["always_flat"]),
        macro_blackout_minutes=None if data["macro_blackout_minutes"] is None else int(data["macro_blackout_minutes"]),
        builtin=bool(data["builtin"]),
        recorded_at=_aware(data["recorded_at"]),
    )


def seed_builtin_profiles(conn: duckdb.DuckDBPyConnection) -> None:
    """Replace builtin rows with the code definition. Other rows are left in place.

    A connection stopped before migration 20 has no table. Seeding is skipped so an
    older schema can still open.
    """
    exists = conn.execute(
        "SELECT 1 FROM duckdb_tables() WHERE schema_name='main' AND table_name='persona_profiles'"
    ).fetchone()
    if exists is None:
        return
    recorded_at = now_utc()
    keep = [profile.strategy_id for profile in BUILTIN_PROFILES]
    placeholders = ",".join("?" * len(keep))

    def _write() -> None:
        # S608: placeholder count is len(keep), values are the builtin strategy ids.
        conn.execute(
            f"DELETE FROM persona_profiles WHERE builtin AND strategy_id NOT IN ({placeholders})",  # noqa: S608
            keep,
        )
        for profile in BUILTIN_PROFILES:
            conn.execute("DELETE FROM persona_profiles WHERE strategy_id=?", [profile.strategy_id])
            conn.execute(
                f"INSERT INTO persona_profiles ({','.join(_COLUMNS)}) VALUES ({','.join('?' * len(_COLUMNS))})",  # noqa: S608
                _row(profile, recorded_at),
            )

    in_transaction(conn, _write)


class ProfileRepo:
    def __init__(self, db: DuckDatabase) -> None:
        self._db = db

    async def get(self, strategy_id: str) -> PersonaProfile | None:
        db = self._db

        def _do() -> tuple[Any, ...] | None:
            return db._db.execute(
                f"SELECT {','.join(_COLUMNS)} FROM persona_profiles WHERE strategy_id=?",  # noqa: S608
                [strategy_id],
            ).fetchone()

        row = await db.run_async(_do)
        return profile_from_row(row) if row is not None else None

    async def list_profiles(self) -> list[PersonaProfile]:
        db = self._db

        def _do() -> list[tuple[Any, ...]]:
            return db._db.execute(
                f"SELECT {','.join(_COLUMNS)} FROM persona_profiles ORDER BY strategy_id"  # noqa: S608
            ).fetchall()

        return [profile_from_row(row) for row in await db.run_async(_do)]

    async def insert_profile(self, profile: PersonaProfile) -> None:
        """Insert a non-builtin profile. A builtin strategy_id is refused."""
        if profile.builtin or profile.strategy_id in {item.strategy_id for item in BUILTIN_PROFILES}:
            msg = "builtin profiles are replaced from code on connect"
            raise ValueError(msg)
        db = self._db
        recorded_at = now_utc()

        def _do() -> None:
            def _write() -> None:
                row = db._db.execute(
                    "SELECT builtin FROM persona_profiles WHERE strategy_id=?",
                    [profile.strategy_id],
                ).fetchone()
                if row is not None and row[0]:
                    msg = "builtin profiles are replaced from code on connect"
                    raise ValueError(msg)
                db._db.execute("DELETE FROM persona_profiles WHERE strategy_id=?", [profile.strategy_id])
                db._db.execute(
                    f"INSERT INTO persona_profiles ({','.join(_COLUMNS)}) VALUES ({','.join('?' * len(_COLUMNS))})",  # noqa: S608
                    _row(profile, recorded_at),
                )

            in_transaction(db._db, _write)

        await db.run_async(_do)
