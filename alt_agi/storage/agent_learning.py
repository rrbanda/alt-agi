"""Agent learning storage (migration 19): the tool-failure ledger, governed lessons and
their delivery log. Rules (what may become a lesson, scope, caps, evaluation) live in
``agent_tier/learning.py``; this module only persists.

* ``agent_tool_failures`` — every MCP tool call of an active agent run that ended in an
  error, recorded server-side with a normalised ``error_class`` (the signature lessons
  target). Purged with the agent-audit retention window.
* ``agent_lessons`` — short procedural rules an agent proposed after a failure and the
  gate accepted. ``active`` lessons are delivered with later runs; ``retired`` ones are
  kept for audit and never purged (like findings).
* ``agent_lesson_deliveries`` — which run received which lesson (the effectiveness
  evaluation compares the failure signature's recurrence before and after).
"""

from __future__ import annotations

import builtins
import contextlib
import json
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
_LESSON_COLS = (
    "lesson_id",
    "text",
    "text_hash",
    "tool",
    "error_class",
    "data_scope",
    "environment",
    "status",
    "proposed_by_run",
    "proposed_by_skill",
    "cited_failures",
    "created_at",
    "deliveries",
    "last_delivered_at",
    "evaluation",
    "retired_at",
    "retired_by",
    "retire_reason",
)
_LESSON_JSON = ("cited_failures", "evaluation")
_TS = ("recorded_at", "created_at", "last_delivered_at", "retired_at")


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


class LessonConflict(Exception):
    """A lesson for the same text or failure signature is already active, or the cap is reached."""

    def __init__(self, code: str, detail: str, existing_id: str | None = None) -> None:
        super().__init__(detail)
        self.code = code
        self.existing_id = existing_id


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(row: dict[str, Any]) -> dict[str, Any]:
    for col in _TS:
        if isinstance(row.get(col), datetime):
            row[col] = row[col].astimezone(UTC).isoformat()
    return row


def _failure(row: tuple) -> dict[str, Any]:
    return _iso(dict(zip(_FAILURE_COLS, row, strict=True)))


def _lesson(row: tuple) -> dict[str, Any]:
    out = dict(zip(_LESSON_COLS, row, strict=True))
    for col in _LESSON_JSON:
        if isinstance(out.get(col), str):
            with contextlib.suppress(ValueError):
                out[col] = json.loads(out[col])
    return _iso(out)


_SELECT_LESSON = f"SELECT {', '.join(_LESSON_COLS)} FROM agent_lessons"  # noqa: S608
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

    # ── lessons ──────────────────────────────────────────────────────────────

    async def insert_lesson(
        self, lesson: dict[str, Any], *, max_active: int, max_per_tool: int, max_per_run: int
    ) -> dict[str, Any]:
        """Insert an ``active`` lesson after the uniqueness and capacity checks, in one
        transaction (single writer: no other statement interleaves). Raises LessonConflict."""

        def _do():
            conn = self._db._db

            def _tx(c):
                same = c.execute(
                    "SELECT lesson_id FROM agent_lessons WHERE status = 'active' AND "
                    "(text_hash = ? OR (tool = ? AND error_class = ?))",
                    [lesson["text_hash"], lesson["tool"], lesson["error_class"]],
                ).fetchone()
                if same:
                    raise LessonConflict(
                        "LESSON_DUPLICATE",
                        "an active lesson already covers this text or this failure signature",
                        existing_id=same[0],
                    )
                by_run = int(
                    cast(
                        tuple,
                        c.execute(
                            "SELECT COUNT(*) FROM agent_lessons WHERE proposed_by_run = ?", [lesson["proposed_by_run"]]
                        ).fetchone(),
                    )[0]
                )
                if by_run >= max_per_run:
                    raise LessonConflict("LESSON_RUN_LIMIT", f"at most {max_per_run} lessons per run")
                active = int(
                    cast(tuple, c.execute("SELECT COUNT(*) FROM agent_lessons WHERE status = 'active'").fetchone())[0]
                )
                if active >= max_active:
                    raise LessonConflict(
                        "LESSON_CAPACITY", f"{active} active lessons (max {max_active}) — no room for another"
                    )
                per_tool = int(
                    cast(
                        tuple,
                        c.execute(
                            "SELECT COUNT(*) FROM agent_lessons WHERE status = 'active' AND tool = ?", [lesson["tool"]]
                        ).fetchone(),
                    )[0]
                )
                if per_tool >= max_per_tool:
                    raise LessonConflict(
                        "LESSON_CAPACITY", f"{per_tool} active lessons for {lesson['tool']} (max {max_per_tool})"
                    )
                c.execute(
                    "INSERT INTO agent_lessons (lesson_id, text, text_hash, tool, error_class, data_scope, "
                    "environment, status, proposed_by_run, proposed_by_skill, cited_failures, created_at) "
                    "VALUES (?,?,?,?,?,?,?,'active',?,?,?,?)",
                    [
                        lesson["lesson_id"],
                        lesson["text"],
                        lesson["text_hash"],
                        lesson["tool"],
                        lesson["error_class"],
                        lesson["data_scope"],
                        lesson.get("environment"),
                        lesson["proposed_by_run"],
                        lesson["proposed_by_skill"],
                        json.dumps(lesson.get("cited_failures") or []),
                        _now(),
                    ],
                )
                return _lesson(
                    cast(tuple, c.execute(f"{_SELECT_LESSON} WHERE lesson_id = ?", [lesson["lesson_id"]]).fetchone())
                )

            return in_transaction(conn, lambda: _tx(conn))

        return await self._db.run_async(_do)

    async def get_lesson(self, lesson_id: str) -> dict[str, Any] | None:
        def _do():
            row = self._db._db.execute(f"{_SELECT_LESSON} WHERE lesson_id = ?", [lesson_id]).fetchone()
            return _lesson(row) if row else None

        return await self._db.run_async(_do)

    async def list_lessons(
        self, *, status: str | None = None, environments: frozenset[str] | None = None, limit: int = 100
    ) -> builtins.list[dict[str, Any]]:
        """Newest first. ``environments``: only lessons whose proposing run's environment is
        in the set (public-scope lessons are always visible)."""
        where, params = ["1=1"], []
        if status:
            where.append("status = ?")
            params.append(status)
        if environments is not None:
            marks = ",".join("?" for _ in environments) or "NULL"
            where.append(f"(data_scope = 'public' OR environment IN ({marks}))")
            params.extend(sorted(environments))

        def _do():
            rows = self._db._db.execute(
                f"{_SELECT_LESSON} WHERE {' AND '.join(where)} ORDER BY created_at DESC LIMIT ?",
                [*params, int(limit)],
            ).fetchall()
            return [_lesson(r) for r in rows]

        return await self._db.run_async(_do)

    async def active_lessons(self) -> builtins.list[dict[str, Any]]:
        """Every active lesson, oldest first (stable delivery order)."""

        def _do():
            rows = self._db._db.execute(
                f"{_SELECT_LESSON} WHERE status = 'active' ORDER BY created_at, lesson_id"
            ).fetchall()
            return [_lesson(r) for r in rows]

        return await self._db.run_async(_do)

    async def status_counts(self) -> dict[str, int]:
        def _do():
            rows = self._db._db.execute("SELECT status, COUNT(*) FROM agent_lessons GROUP BY status").fetchall()
            return {str(s): int(n) for s, n in rows}

        return await self._db.run_async(_do)

    async def record_deliveries(self, lesson_ids: builtins.list[str], run_id: str, skill: str) -> None:
        if not lesson_ids:
            return

        def _do():
            conn = self._db._db
            now = _now()

            def _tx(c):
                for lid in lesson_ids:
                    inserted = c.execute(
                        "INSERT INTO agent_lesson_deliveries (lesson_id, run_id, skill, delivered_at) "
                        "VALUES (?,?,?,?) ON CONFLICT DO NOTHING RETURNING lesson_id",
                        [lid, run_id, skill, now],
                    ).fetchall()
                    if inserted:
                        c.execute(
                            "UPDATE agent_lessons SET deliveries = deliveries + 1, last_delivered_at = ? "
                            "WHERE lesson_id = ?",
                            [now, lid],
                        )

            in_transaction(conn, lambda: _tx(conn))

        await self._db.run_async(_do)

    async def delete_deliveries(self, run_id: str) -> None:
        """Undo the delivery log of a run that never reached the gateway (counters included)."""

        def _do():
            conn = self._db._db

            def _tx(c):
                c.execute(
                    "UPDATE agent_lessons SET deliveries = deliveries - 1 WHERE lesson_id IN "
                    "(SELECT lesson_id FROM agent_lesson_deliveries WHERE run_id = ?)",
                    [run_id],
                )
                c.execute("DELETE FROM agent_lesson_deliveries WHERE run_id = ?", [run_id])

            in_transaction(conn, lambda: _tx(conn))

        await self._db.run_async(_do)

    async def received_account_lessons(self, run_id: str) -> bool:
        """Did ``run_id`` receive an account-scope lesson? (counts as non-public exposure)"""

        def _do():
            row = self._db._db.execute(
                "SELECT 1 FROM agent_lesson_deliveries d JOIN agent_lessons l ON l.lesson_id = d.lesson_id "
                "WHERE d.run_id = ? AND l.data_scope = 'account' LIMIT 1",
                [run_id],
            ).fetchone()
            return row is not None

        return await self._db.run_async(_do)

    async def retire(self, lesson_id: str, *, by: str, reason: str) -> dict[str, Any] | None:
        """active → retired (idempotent: a retired lesson is returned unchanged)."""

        def _do():
            conn = self._db._db
            conn.execute(
                "UPDATE agent_lessons SET status = 'retired', retired_at = ?, retired_by = ?, retire_reason = ? "
                "WHERE lesson_id = ? AND status = 'active'",
                [_now(), by, reason[:500], lesson_id],
            )
            row = conn.execute(f"{_SELECT_LESSON} WHERE lesson_id = ?", [lesson_id]).fetchone()
            return _lesson(row) if row else None

        return await self._db.run_async(_do)

    async def set_evaluation(self, lesson_id: str, evaluation: dict[str, Any]) -> None:
        def _do():
            self._db._db.execute(
                "UPDATE agent_lessons SET evaluation = ? WHERE lesson_id = ?",
                [json.dumps(evaluation, default=str), lesson_id],
            )

        await self._db.run_async(_do)

    async def signature_stats(self, lesson: dict[str, Any], *, before_days: int) -> dict[str, int]:
        """Recurrence of the lesson's failure signature among finished runs:

        * after: runs that received the lesson (finished) / of those, runs with the signature;
        * before: finished runs of the skills that ever hit the signature, started in the
          ``before_days`` before the lesson was created / of those, runs with it."""
        sig = [lesson["tool"], lesson["error_class"]]
        # Finished runs that reached the gateway (a never-submitted run received nothing).
        finished = "r.status NOT IN ('queued', 'running') AND r.harness_run_id IS NOT NULL"

        def _do():
            c = self._db._db
            after = cast(
                tuple,
                c.execute(
                    "SELECT COUNT(*), COUNT(*) FILTER (WHERE EXISTS (SELECT 1 FROM agent_tool_failures f "  # noqa: S608
                    "WHERE f.run_id = d.run_id AND f.tool = ? AND f.error_class = ?)) "
                    "FROM agent_lesson_deliveries d JOIN agent_runs r ON r.run_id = d.run_id "
                    f"WHERE d.lesson_id = ? AND {finished}",
                    [*sig, lesson["lesson_id"]],
                ).fetchone(),
            )
            before = cast(
                tuple,
                c.execute(
                    "SELECT COUNT(*), COUNT(*) FILTER (WHERE EXISTS (SELECT 1 FROM agent_tool_failures f "  # noqa: S608
                    "WHERE f.run_id = r.run_id AND f.tool = ? AND f.error_class = ?)) "
                    "FROM agent_runs r WHERE r.skill IN (SELECT DISTINCT skill FROM agent_tool_failures "
                    "WHERE tool = ? AND error_class = ?) "
                    f"AND r.started_at < CAST(? AS TIMESTAMPTZ) "
                    f"AND r.started_at >= CAST(? AS TIMESTAMPTZ) - (? * INTERVAL 1 DAY) AND {finished}",
                    [*sig, *sig, lesson["created_at"], lesson["created_at"], int(before_days)],
                ).fetchone(),
            )
            return {
                "after_runs": int(after[0]),
                "after_hits": int(after[1]),
                "before_runs": int(before[0]),
                "before_hits": int(before[1]),
            }

        return await self._db.run_async(_do)


def _env_filter(environments: frozenset[str] | None) -> tuple[str, list[Any]]:
    if environments is None:
        return "", []
    if not environments:
        return " AND FALSE", []
    marks = ",".join("?" for _ in environments)
    return f" AND environment IN ({marks})", sorted(environments)
