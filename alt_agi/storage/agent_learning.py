"""Tool-failure ledger storage (migration 19, ``agent_tool_failures``) for
``agent_tier/tool_failures.py``. The migration's lesson tables (``agent_lessons``,
``agent_lesson_deliveries``) belong to the retired alt-agi lesson loop — learning is the
agent harness's (Hermes memory / skills); nothing writes them now, the purge ages them out.
"""

from __future__ import annotations

import builtins
from dataclasses import dataclass
from datetime import datetime, UTC
from typing import Any, cast

from alt_agi.storage.duckdb_database import DuckDatabase
from alt_agi.storage.repos.common import in_transaction

_FAILURE_COLS = (
    "failure_id",
    "run_id",
    "skill",
    "environment",
    "seq",
    "tool",
    "error_class",
    "message",
    "args_sha256",
    "recorded_at",
)
_TS = ("recorded_at",)


@dataclass(frozen=True)
class NewFailure:
    """One failed tool call of an active run, as recorded (id and time are assigned here)."""

    run_id: str
    skill: str
    environment: str | None
    tool: str
    error_class: str
    message: str
    args_sha256: str | None


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(row: dict[str, Any]) -> dict[str, Any]:
    for col in _TS:
        if isinstance(row.get(col), datetime):
            row[col] = row[col].astimezone(UTC).isoformat()
    return row


def _failure(row: tuple) -> dict[str, Any]:
    return _iso(dict(zip(_FAILURE_COLS, row, strict=True)))


_SELECT_FAILURE = f"SELECT {', '.join(_FAILURE_COLS)} FROM agent_tool_failures"  # noqa: S608


class AgentLearningRepo:
    def __init__(self, db: DuckDatabase) -> None:
        self._db = db

    # ── tool failures ────────────────────────────────────────────────────────

    async def record_failure(self, failure: NewFailure) -> str:
        """Append one failure of ``run_id``; returns its id ``tf_<run hex>_<seq>``."""
        run_id = failure.run_id
        run_hex = run_id.removeprefix("agr_")[:12]

        def _do() -> str:
            conn = self._db._db

            def _tx(c) -> str:
                row = cast(
                    tuple, c.execute("SELECT COUNT(*) FROM agent_tool_failures WHERE run_id = ?", [run_id]).fetchone()
                )
                seq = int(row[0]) + 1
                failure_id = f"tf_{run_hex}_{seq}"
                c.execute(
                    "INSERT INTO agent_tool_failures (failure_id, run_id, skill, environment, seq, tool, "
                    "error_class, message, args_sha256, recorded_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    [
                        failure_id,
                        run_id,
                        failure.skill,
                        failure.environment,
                        seq,
                        failure.tool,
                        failure.error_class,
                        failure.message,
                        failure.args_sha256,
                        _now(),
                    ],
                )
                return failure_id

            return in_transaction(conn, lambda: _tx(conn))

        return await self._db.run_async(_do)

    async def failures(self, failure_ids: builtins.list[str]) -> builtins.list[dict[str, Any]]:
        if not failure_ids:
            return []
        marks = ",".join("?" for _ in failure_ids)

        def _do():
            rows = self._db._db.execute(
                f"{_SELECT_FAILURE} WHERE failure_id IN ({marks}) ORDER BY seq",
                list(failure_ids),
            ).fetchall()
            return [_failure(r) for r in rows]

        return await self._db.run_async(_do)

    async def failures_for_run(self, run_id: str) -> builtins.list[dict[str, Any]]:
        def _do():
            rows = self._db._db.execute(f"{_SELECT_FAILURE} WHERE run_id = ? ORDER BY seq", [run_id]).fetchall()
            return [_failure(r) for r in rows]

        return await self._db.run_async(_do)

    async def failure_counts(self, since: datetime, environments: frozenset[str] | None) -> dict[str, Any]:
        """Failures and distinct runs with a failure since ``since`` (env-filtered)."""
        env_sql, params = _env_filter(environments)

        def _do():
            row = cast(
                tuple,
                self._db._db.execute(
                    f"SELECT COUNT(*), COUNT(DISTINCT run_id) FROM agent_tool_failures WHERE recorded_at >= ?{env_sql}",  # noqa: S608
                    [since, *params],
                ).fetchone(),
            )
            return {"failures": int(row[0]), "runs_with_failures": int(row[1])}

        return await self._db.run_async(_do)


def _env_filter(environments: frozenset[str] | None) -> tuple[str, list[Any]]:
    if environments is None:
        return "", []
    if not environments:
        return " AND FALSE", []
    marks = ",".join("?" for _ in environments)
    return f" AND environment IN ({marks})", sorted(environments)
