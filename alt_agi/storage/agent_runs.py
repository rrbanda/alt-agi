"""agent_runs repository (schema migration 7).

One row per agent-tier run. Rows are created before the run is submitted to the
gateway (status ``queued``) so every write the run makes can be checked against an
existing, active run, and updated once with the captured result.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from alt_agi.storage.duckdb_database import DuckDatabase


def run_tokens(usage: Any) -> int:
    """Total tokens of one run from the gateway's usage object (0 when unknown).

    Accepts ``total_tokens`` or the sum of input/output (``input_tokens``/``output_tokens``
    or ``prompt_tokens``/``completion_tokens``).
    """
    if not isinstance(usage, dict):
        return 0

    def _n(key: str) -> int:
        try:
            return max(0, int(usage.get(key) or 0))
        except (TypeError, ValueError):
            return 0
    total = _n("total_tokens")
    if total:
        return total
    return (_n("input_tokens") or _n("prompt_tokens")) + (_n("output_tokens") or _n("completion_tokens"))

ACTIVE_STATUSES = ("queued", "running")
TERMINAL_STATUSES = (
    "completed", "failed", "cancelled", "interrupted", "timeout",
    "approval_denied", "error",
    "skipped",   # never submitted (e.g. daily token budget exhausted); reason in ``error``
)

_JSON_COLS = ("args", "usage", "runtime", "tools_called", "produced_record_ids")
_COLS = (
    "run_id", "harness_run_id", "skill", "trigger", "args", "session_date", "status",
    "started_at", "finished_at", "usage", "runtime", "tools_called", "skill_loaded",
    "verified", "error", "produced_record_ids", "requested_by",
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _row_to_dict(row: tuple) -> dict[str, Any]:
    out = dict(zip(_COLS, row))
    for col in _JSON_COLS:
        val = out.get(col)
        if isinstance(val, str):
            try:
                out[col] = json.loads(val)
            except ValueError:
                pass
    for col in ("started_at", "finished_at"):
        if isinstance(out.get(col), datetime):
            out[col] = out[col].astimezone(timezone.utc).isoformat()
    return out


class AgentRunRepo:
    def __init__(self, db: DuckDatabase) -> None:
        self._db = db

    async def create(self, *, run_id: str, skill: str, trigger: str, args: dict[str, Any],
                     session_date: str | None, requested_by: str) -> None:
        def _do() -> None:
            self._db._db.execute(
                "INSERT INTO agent_runs (run_id, skill, trigger, args, session_date, status, "
                "started_at, tools_called, produced_record_ids, requested_by) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                [run_id, skill, trigger, json.dumps(args, default=str), session_date, "queued",
                 _now(), "[]", "[]", requested_by],
            )
        await self._db.run_async(_do)

    async def create_skipped(self, *, run_id: str, skill: str, trigger: str, args: dict[str, Any],
                             session_date: str | None, requested_by: str, reason: str) -> None:
        """Record a run that was never submitted (status ``skipped``, reason in ``error``)."""
        def _do() -> None:
            now = _now()
            self._db._db.execute(
                "INSERT INTO agent_runs (run_id, skill, trigger, args, session_date, status, "
                "started_at, finished_at, tools_called, produced_record_ids, requested_by, error) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                [run_id, skill, trigger, json.dumps(args, default=str), session_date, "skipped",
                 now, now, "[]", "[]", requested_by, reason],
            )
        await self._db.run_async(_do)

    async def update(self, run_id: str, **fields: Any) -> None:
        if not fields:
            return
        unknown = set(fields) - set(_COLS)
        if unknown:
            raise ValueError(f"unknown agent_runs columns: {sorted(unknown)}")
        sets, params = [], []
        for key, val in fields.items():
            if key in _JSON_COLS and val is not None and not isinstance(val, str):
                val = json.dumps(val, default=str)
            sets.append(f"{key}=?")
            params.append(val)
        params.append(run_id)

        def _do() -> None:
            self._db._db.execute(f"UPDATE agent_runs SET {', '.join(sets)} WHERE run_id=?", params)
        await self._db.run_async(_do)

    async def finish(self, run_id: str, **fields: Any) -> None:
        await self.update(run_id, finished_at=_now(), **fields)

    async def get(self, run_id: str) -> dict[str, Any] | None:
        def _do():
            return self._db._db.execute(
                f"SELECT {', '.join(_COLS)} FROM agent_runs WHERE run_id=?", [run_id]
            ).fetchone()
        row = await self._db.run_async(_do)
        return _row_to_dict(row) if row else None

    async def is_active(self, run_id: str) -> bool:
        row = await self.get(run_id)
        return bool(row and row["status"] in ACTIVE_STATUSES)

    async def list(self, *, skill: str | None = None, status: str | None = None,
                   session_date: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        where, params = [], []
        for col, val in (("skill", skill), ("status", status), ("session_date", session_date)):
            if val:
                where.append(f"{col}=?")
                params.append(val)
        clause = f"WHERE {' AND '.join(where)}" if where else ""
        params.append(limit)

        def _do():
            return self._db._db.execute(
                f"SELECT {', '.join(_COLS)} FROM agent_runs {clause} "
                "ORDER BY started_at DESC LIMIT ?", params
            ).fetchall()
        return [_row_to_dict(r) for r in await self._db.run_async(_do)]

    async def usage_since(self, since: datetime) -> list[dict[str, Any]]:
        """(run_id, status, usage) of runs started at/after ``since`` — for budget accounting."""
        def _do():
            return self._db._db.execute(
                "SELECT run_id, status, usage FROM agent_runs WHERE started_at >= ?", [since]
            ).fetchall()
        out = []
        for run_id, status, usage in await self._db.run_async(_do):
            if isinstance(usage, str):
                try:
                    usage = json.loads(usage)
                except ValueError:
                    usage = {}
            out.append({"run_id": run_id, "status": status, "usage": usage or {}})
        return out

    async def exists_for(self, *, skill: str, trigger: str, session_date: str) -> bool:
        """True if a run for (skill, trigger, session_date) was already started."""
        def _do():
            return self._db._db.execute(
                "SELECT 1 FROM agent_runs WHERE skill=? AND trigger=? AND session_date=? LIMIT 1",
                [skill, trigger, session_date],
            ).fetchone()
        return (await self._db.run_async(_do)) is not None

    async def mark_orphans(self) -> int:
        """At startup: runs left queued/running by a previous process can never finish."""
        def _do():
            rows = self._db._db.execute(
                "SELECT run_id FROM agent_runs WHERE status IN ('queued','running')"
            ).fetchall()
            for (rid,) in rows:
                self._db._db.execute(
                    "UPDATE agent_runs SET status='error', finished_at=?, "
                    "error='orphaned: alt-agi restarted while the run was active' WHERE run_id=?",
                    [_now(), rid],
                )
            return len(rows)
        return await self._db.run_async(_do)

    async def produced_records(self, run_id: str) -> list[str]:
        """IDs of intelligence records, experiments and experiment results stamped with run_id."""
        def _do():
            db = self._db._db
            ids = [r[0] for r in db.execute(
                "SELECT intelligence_id FROM intelligence WHERE producer_run_id=? ORDER BY recorded_at",
                [run_id]).fetchall()]
            ids += [f"experiment:{r[0]}" for r in db.execute(
                "SELECT experiment_id FROM experiments "
                "WHERE json_extract_string(spec, '$.producer_run_id')=? ORDER BY recorded_at",
                [run_id]).fetchall()]
            ids += [f"experiment_result:{r[0]}" for r in db.execute(
                "SELECT result_id FROM experiment_results "
                "WHERE json_extract_string(result, '$.producer_run_id')=? ORDER BY recorded_at",
                [run_id]).fetchall()]
            return ids
        return await self._db.run_async(_do)
