"""Repository layer — thin persistence over SQLite for snapshots, intelligence, experiments."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from alt_agi.storage.database import Database


def _now_utc() -> str:
    return datetime.now(timezone.utc).isoformat()


class SnapshotRepo:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def insert(self, row: dict[str, Any]) -> str:
        """Insert snapshot; returns 'created' or 'exists' (idempotent by content_digest)."""
        existing = await self.get_by_id(row["snapshot_id"])
        if existing:
            return "exists"
        recorded_at = _now_utc()
        await self._db.conn.execute(
            """INSERT INTO snapshots (
                snapshot_id, snapshot_type,
                installation_id, environment, account_ref,
                strategy_id, strategy_version, config_digest,
                session_id, session_date, data_feed, source_type,
                quality, content_digest,
                observed_at, available_at, recorded_at,
                payload_json, limitations_json, source_ref
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                row["snapshot_id"], row["snapshot_type"],
                row["installation_id"], row["environment"], row["account_ref"],
                row["strategy_id"], row["strategy_version"], row["config_digest"],
                row.get("session_id"), row.get("session_date"),
                row["data_feed"], row["source_type"],
                row["quality"], row["content_digest"],
                row["observed_at"], row["available_at"], recorded_at,
                row["payload_json"], row.get("limitations_json", "[]"),
                row.get("source_ref", ""),
            ),
        )
        await self._db.conn.commit()
        return "created"

    async def get_by_id(self, snapshot_id: str) -> dict[str, Any] | None:
        async with self._db.conn.execute(
            "SELECT * FROM snapshots WHERE snapshot_id=?", (snapshot_id,)
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            return None
        return dict(row)

    async def get_by_digest(self, content_digest: str) -> dict[str, Any] | None:
        async with self._db.conn.execute(
            "SELECT * FROM snapshots WHERE content_digest=? LIMIT 1", (content_digest,)
        ) as cur:
            row = await cur.fetchone()
        return dict(row) if row else None

    async def list(
        self,
        *,
        snapshot_type: str | None = None,
        source_type: str | None = None,
        strategy_id: str | None = None,
        session_date: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        clauses = []
        params: list[Any] = []
        if snapshot_type:
            clauses.append("snapshot_type=?")
            params.append(snapshot_type)
        if source_type:
            clauses.append("source_type=?")
            params.append(source_type)
        if strategy_id:
            clauses.append("strategy_id=?")
            params.append(strategy_id)
        if session_date:
            clauses.append("session_date=?")
            params.append(session_date)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params += [limit, offset]
        async with self._db.conn.execute(
            f"SELECT * FROM snapshots {where} ORDER BY recorded_at DESC LIMIT ? OFFSET ?",
            params,
        ) as cur:
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def verify_ids_exist(self, ids: list[str]) -> list[str]:
        """Return subset of ids that do NOT exist in the database."""
        if not ids:
            return []
        placeholders = ",".join("?" * len(ids))
        async with self._db.conn.execute(
            f"SELECT snapshot_id FROM snapshots WHERE snapshot_id IN ({placeholders})",
            ids,
        ) as cur:
            found = {r["snapshot_id"] for r in await cur.fetchall()}
        return [i for i in ids if i not in found]


class IntelligenceRepo:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def insert(self, row: dict[str, Any]) -> str:
        """Insert intelligence; returns 'created' or 'exists'."""
        existing = await self.get_by_id(row["intelligence_id"])
        if existing:
            return "exists"
        recorded_at = _now_utc()
        await self._db.conn.execute(
            """INSERT INTO intelligence (
                intelligence_id, producer_run_id,
                skill_name, skill_version, model_id,
                installation_id, environment, account_ref,
                strategy_id, strategy_version, config_digest,
                session_id, session_date, data_feed, source_type,
                input_snapshot_ids_json,
                as_of, valid_until, status,
                evidence_json, findings_json, metrics_json,
                typed_output_json, typed_output_type,
                summary, limitations_json, supersedes_id, recorded_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                row["intelligence_id"], row["producer_run_id"],
                row["skill_name"], row["skill_version"], row["model_id"],
                row["installation_id"], row["environment"], row["account_ref"],
                row["strategy_id"], row["strategy_version"], row["config_digest"],
                row.get("session_id"), row.get("session_date"),
                row["data_feed"], row["source_type"],
                row.get("input_snapshot_ids_json", "[]"),
                row["as_of"], row["valid_until"], row["status"],
                row.get("evidence_json", "[]"),
                row.get("findings_json", "[]"),
                row.get("metrics_json", "{}"),
                row.get("typed_output_json", "null"),
                row.get("typed_output_type", ""),
                row.get("summary", ""),
                row.get("limitations_json", "[]"),
                row.get("supersedes_id"),
                recorded_at,
            ),
        )
        await self._db.conn.commit()
        return "created"

    async def get_by_id(self, intelligence_id: str) -> dict[str, Any] | None:
        async with self._db.conn.execute(
            "SELECT * FROM intelligence WHERE intelligence_id=?", (intelligence_id,)
        ) as cur:
            row = await cur.fetchone()
        return dict(row) if row else None

    async def list(
        self,
        *,
        skill_name: str | None = None,
        strategy_id: str | None = None,
        session_date: str | None = None,
        source_type: str | None = None,
        typed_output_type: str | None = None,
        as_of_before: str | None = None,
        exclude_expired: bool = True,
        exclude_fixtures: bool = True,
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        clauses = []
        params: list[Any] = []
        if skill_name:
            clauses.append("skill_name=?")
            params.append(skill_name)
        if strategy_id:
            clauses.append("strategy_id=?")
            params.append(strategy_id)
        if session_date:
            clauses.append("session_date=?")
            params.append(session_date)
        if source_type:
            clauses.append("source_type=?")
            params.append(source_type)
        if typed_output_type:
            clauses.append("typed_output_type=?")
            params.append(typed_output_type)
        if as_of_before:
            clauses.append("as_of<=?")
            params.append(as_of_before)
        if exclude_expired:
            clauses.append("valid_until > datetime('now')")
        if exclude_fixtures:
            clauses.append("source_type != 'SYNTHETIC_FIXTURE'")
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params += [limit, offset]
        async with self._db.conn.execute(
            f"SELECT * FROM intelligence {where} ORDER BY recorded_at DESC LIMIT ? OFFSET ?",
            params,
        ) as cur:
            rows = await cur.fetchall()
        return [dict(r) for r in rows]


class ExperimentRepo:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def insert_spec(self, row: dict[str, Any]) -> str:
        existing = await self.get_spec(row["experiment_id"])
        if existing:
            return "exists"
        recorded_at = _now_utc()
        await self._db.conn.execute(
            "INSERT INTO experiments (experiment_id, hypothesis, spec_json, created_at, recorded_at) VALUES (?,?,?,?,?)",
            (row["experiment_id"], row["hypothesis"], row["spec_json"], row["created_at"], recorded_at),
        )
        await self._db.conn.commit()
        return "created"

    async def get_spec(self, experiment_id: str) -> dict[str, Any] | None:
        async with self._db.conn.execute(
            "SELECT * FROM experiments WHERE experiment_id=?", (experiment_id,)
        ) as cur:
            row = await cur.fetchone()
        return dict(row) if row else None

    async def insert_result(self, row: dict[str, Any]) -> str:
        async with self._db.conn.execute(
            "SELECT result_id FROM experiment_results WHERE result_id=?", (row["result_id"],)
        ) as cur:
            if await cur.fetchone():
                return "exists"
        recorded_at = _now_utc()
        await self._db.conn.execute(
            "INSERT INTO experiment_results (result_id, experiment_id, source_type, result_json, recorded_at) VALUES (?,?,?,?,?)",
            (row["result_id"], row["experiment_id"], row["source_type"], row["result_json"], recorded_at),
        )
        await self._db.conn.commit()
        return "created"

    async def get_result(self, result_id: str) -> dict[str, Any] | None:
        async with self._db.conn.execute(
            "SELECT * FROM experiment_results WHERE result_id=?", (result_id,)
        ) as cur:
            row = await cur.fetchone()
        return dict(row) if row else None

    async def list_results(self, experiment_id: str) -> list[dict[str, Any]]:
        async with self._db.conn.execute(
            "SELECT * FROM experiment_results WHERE experiment_id=? ORDER BY recorded_at",
            (experiment_id,),
        ) as cur:
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def list_specs(self, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
        async with self._db.conn.execute(
            "SELECT * FROM experiments ORDER BY recorded_at DESC LIMIT ? OFFSET ?",
            (limit, offset),
        ) as cur:
            rows = await cur.fetchall()
        return [dict(r) for r in rows]
