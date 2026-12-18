"""experiments / experiment_results repository — idempotent spec and result inserts."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from alt_agi.storage.digests import experiment_digest, experiment_result_digest
from alt_agi.storage.duckdb_database import DuckDatabase
from alt_agi.storage.repos import common
from alt_agi.storage.repos.common import ConflictError, insert_once, ts


def _result_dict(row: tuple) -> dict[str, Any]:
    """(result_id, experiment_id, source_type, result, recorded_at) → response dict."""
    d = {"result_id": row[0], "experiment_id": row[1], "source_type": row[2], "recorded_at": str(row[4])}
    try:
        d["result"] = json.loads(row[3]) if isinstance(row[3], str) else row[3]
    except Exception:
        d["result"] = {}
    return d


class ExperimentRepo:
    def __init__(self, db: DuckDatabase) -> None:
        self._db = db

    async def insert_spec(self, row: dict[str, Any]) -> str:
        """Insert an experiment spec. 'created' | 'exists' (same content) | ConflictError."""
        exp_id = row["experiment_id"]
        digest = experiment_digest(row["spec"])

        def _do():
            db = self._db._db

            def _insert() -> None:
                db.execute(
                    "INSERT INTO experiments (experiment_id, hypothesis, spec, created_at, "
                    "recorded_at, content_digest) VALUES (?,?,?,?,?,?)",
                    [
                        exp_id,
                        row["hypothesis"],
                        json.dumps(row["spec"], default=str) if not isinstance(row["spec"], str) else row["spec"],
                        ts(row["created_at"]),
                        common.now_utc(),
                        digest,
                    ],
                )

            return insert_once(
                db,
                lookup=("SELECT content_digest FROM experiments WHERE experiment_id=?", exp_id),
                is_same=lambda stored: stored == digest,
                conflict=lambda: ConflictError(exp_id, f"Experiment {exp_id!r} already exists with different content"),
                insert=_insert,
            )

        return await self._db.run_async(_do)

    async def get_spec(self, experiment_id: str) -> dict[str, Any] | None:
        def _do():
            return self._db._db.execute(
                "SELECT experiment_id, hypothesis, spec, created_at, recorded_at FROM experiments WHERE experiment_id=?",
                [experiment_id],
            ).fetchone()

        row = await self._db.run_async(_do)
        if row is None:
            return None
        d = {
            "experiment_id": row[0],
            "hypothesis": row[1],
            "recorded_at": row[4].isoformat() if isinstance(row[4], datetime) else str(row[4]),
        }
        try:
            d["spec"] = json.loads(row[2]) if isinstance(row[2], str) else row[2]
        except Exception:
            d["spec"] = {}
        d["created_at"] = row[3].isoformat() if isinstance(row[3], datetime) else str(row[3])
        return d

    async def insert_result(self, row: dict[str, Any]) -> str:
        """Insert an experiment result. 'created' | 'exists' (same content) | ConflictError."""
        result_id = row["result_id"]
        digest = experiment_result_digest(row["experiment_id"], row["result"])

        def _do():
            db = self._db._db

            def _insert() -> None:
                db.execute(
                    "INSERT INTO experiment_results (result_id, experiment_id, source_type, "
                    "result, recorded_at, content_digest) VALUES (?,?,?,?,?,?)",
                    [
                        result_id,
                        row["experiment_id"],
                        row["source_type"],
                        json.dumps(row["result"], default=str) if not isinstance(row["result"], str) else row["result"],
                        common.now_utc(),
                        digest,
                    ],
                )

            return insert_once(
                db,
                lookup=("SELECT content_digest FROM experiment_results WHERE result_id=?", result_id),
                is_same=lambda stored: stored == digest,
                conflict=lambda: ConflictError(
                    result_id,
                    f"Experiment result {result_id!r} already exists with different content",
                ),
                insert=_insert,
            )

        return await self._db.run_async(_do)

    async def get_result(self, result_id: str) -> dict[str, Any] | None:
        def _do():
            return self._db._db.execute(
                "SELECT result_id, experiment_id, source_type, result, recorded_at FROM experiment_results WHERE result_id=?",
                [result_id],
            ).fetchone()

        row = await self._db.run_async(_do)
        return None if row is None else _result_dict(row)

    async def list_results(self, experiment_id: str) -> list[dict[str, Any]]:
        def _do():
            return self._db._db.execute(
                "SELECT result_id, experiment_id, source_type, result, recorded_at FROM experiment_results WHERE experiment_id=? ORDER BY recorded_at",
                [experiment_id],
            ).fetchall()

        return [_result_dict(row) for row in await self._db.run_async(_do)]

    async def list_specs(self, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
        def _do():
            return self._db._db.execute(
                "SELECT experiment_id, hypothesis, spec, created_at, recorded_at FROM experiments ORDER BY recorded_at DESC LIMIT ? OFFSET ?",
                [limit, offset],
            ).fetchall()

        rows = await self._db.run_async(_do)
        result = []
        for row in rows:
            d = {"experiment_id": row[0], "hypothesis": row[1]}
            try:
                d["spec"] = json.loads(row[2]) if isinstance(row[2], str) else row[2]
            except Exception:
                d["spec"] = {}
            d["created_at"] = str(row[3])
            d["recorded_at"] = str(row[4])
            result.append(d)
        return result
