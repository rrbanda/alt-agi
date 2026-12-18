"""agent_runs repository (schema migration 7).

One row per agent-tier run. Rows are created before the run is submitted to the
gateway (status ``queued``) so every write the run makes can be checked against an
existing, active run, and updated once with the captured result.
"""

from __future__ import annotations

import builtins

import json
from datetime import datetime, UTC
from typing import Any

from alt_agi.config import settings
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


def run_environment_sql() -> tuple[str, list[Any]]:
    """SQL expression for a run's account environment (args.environment, default)."""
    return ("COALESCE(json_extract_string(args, '$.environment'), ?)", [settings.AGENT_SCHEDULE_ENVIRONMENT or "paper"])


ACTIVE_STATUSES = ("queued", "running")
TERMINAL_STATUSES = (
    "completed",
    "failed",
    "cancelled",
    "interrupted",
    "timeout",
    "approval_denied",
    "error",
    "skipped",  # never submitted (e.g. daily token budget exhausted); reason in ``error``
)

_JSON_COLS = ("args", "usage", "runtime", "tools_called", "produced_record_ids", "outcome_detail")
_COLS = (
    "run_id",
    "harness_run_id",
    "skill",
    "trigger",
    "args",
    "session_date",
    "status",
    "started_at",
    "finished_at",
    "usage",
    "runtime",
    "tools_called",
    "skill_loaded",
    "verified",
    "error",
    "produced_record_ids",
    "requested_by",
    "outcome",
    "outcome_detail",  # migration 11: published | no_op (+ reason/evidence)
)

# Error prefixes of attempts that never reached the agent (retryable, M1).
SUBMIT_FAILED_PREFIX = "submit failed"
SUBMIT_HTTP_PREFIX = "submit returned HTTP"
ORPHANED_PREFIX = "orphaned:"
# alt-agi shut down gracefully while the run was active (the gateway run was stopped).
SHUTDOWN_PREFIX = "shutdown:"
# The gateway answered 404 for the run repeatedly while alt-agi polled its status.
GATEWAY_LOST_PREFIX = "gateway lost run:"


def is_retryable_attempt(row: dict[str, Any]) -> bool:
    """A finished scheduled attempt that may be retried: it failed before the gateway
    accepted it (connect error / HTTP error on submit — no harness run id), it was
    orphaned by an alt-agi restart or interrupted by a graceful shutdown, or the gateway
    forgot it before it produced any record. Everything else (a run the agent actually
    worked on, a skip) is final for the slot."""
    if row.get("status") != "error":
        return False
    err = str(row.get("error") or "")
    if err.startswith(ORPHANED_PREFIX) or err.startswith(SHUTDOWN_PREFIX):
        return True
    if err.startswith(GATEWAY_LOST_PREFIX):
        return not row.get("produced_record_ids")
    return not row.get("harness_run_id") and (
        err.startswith(SUBMIT_FAILED_PREFIX) or err.startswith(SUBMIT_HTTP_PREFIX)
    )


def _now() -> datetime:
    return datetime.now(UTC)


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
            out[col] = out[col].astimezone(UTC).isoformat()
    return out


class AgentRunRepo:
    def __init__(self, db: DuckDatabase) -> None:
        self._db = db

    async def create(
        self,
        *,
        run_id: str,
        skill: str,
        trigger: str,
        args: dict[str, Any],
        session_date: str | None,
        requested_by: str,
    ) -> None:
        def _do() -> None:
            self._db._db.execute(
                "INSERT INTO agent_runs (run_id, skill, trigger, args, session_date, status, "
                "started_at, tools_called, produced_record_ids, requested_by) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                [
                    run_id,
                    skill,
                    trigger,
                    json.dumps(args, default=str),
                    session_date,
                    "queued",
                    _now(),
                    "[]",
                    "[]",
                    requested_by,
                ],
            )

        await self._db.run_async(_do)

    async def create_skipped(
        self,
        *,
        run_id: str,
        skill: str,
        trigger: str,
        args: dict[str, Any],
        session_date: str | None,
        requested_by: str,
        reason: str,
    ) -> None:
        """Record a run that was never submitted (status ``skipped``, reason in ``error``)."""

        def _do() -> None:
            now = _now()
            self._db._db.execute(
                "INSERT INTO agent_runs (run_id, skill, trigger, args, session_date, status, "
                "started_at, finished_at, tools_called, produced_record_ids, requested_by, error) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                [
                    run_id,
                    skill,
                    trigger,
                    json.dumps(args, default=str),
                    session_date,
                    "skipped",
                    now,
                    now,
                    "[]",
                    "[]",
                    requested_by,
                    reason,
                ],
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
            # S608: column names from internal constants; values bound.
            self._db._db.execute(f"UPDATE agent_runs SET {', '.join(sets)} WHERE run_id=?", params)  # noqa: S608

        await self._db.run_async(_do)

    async def finish(self, run_id: str, **fields: Any) -> None:
        await self.update(run_id, finished_at=_now(), **fields)

    async def get(self, run_id: str) -> dict[str, Any] | None:
        def _do():
            # S608: column names from internal constants; values bound.
            return self._db._db.execute(
                f"SELECT {', '.join(_COLS)} FROM agent_runs WHERE run_id=?",  # noqa: S608
                [run_id],
            ).fetchone()

        row = await self._db.run_async(_do)
        return _row_to_dict(row) if row else None

    async def is_active(self, run_id: str) -> bool:
        row = await self.get(run_id)
        return bool(row and row["status"] in ACTIVE_STATUSES)

    async def list(
        self,
        *,
        skill: str | None = None,
        status: str | None = None,
        session_date: str | None = None,
        limit: int = 50,
        environments: frozenset[str] | set[str] | None = None,
        environment: str | None = None,
    ) -> builtins.list[dict[str, Any]]:
        """``environments`` (a token's allowed list) / ``environment`` filter on the run's
        account environment (args.environment, default AGENT_SCHEDULE_ENVIRONMENT)."""
        where: list[str] = []
        params: list[Any] = []
        for col, val in (("skill", skill), ("status", status), ("session_date", session_date)):
            if val:
                where.append(f"{col}=?")
                params.append(val)
        env_sql, env_params = run_environment_sql()
        if environments is not None:
            allowed = sorted(environments)
            where.append(f"{env_sql} IN ({', '.join('?' for _ in allowed) or 'NULL'})")
            params += env_params + allowed
        if environment:
            where.append(f"{env_sql} = ?")
            params += env_params + [environment]
        clause = f"WHERE {' AND '.join(where)}" if where else ""
        params.append(limit)

        def _do():
            # S608: column names from internal constants; values bound.
            return self._db._db.execute(
                f"SELECT {', '.join(_COLS)} FROM agent_runs {clause} ORDER BY started_at DESC LIMIT ?",  # noqa: S608
                params,
            ).fetchall()

        return [_row_to_dict(r) for r in await self._db.run_async(_do)]

    async def active_count(self, *, trigger: str, requested_by: str) -> int:
        """Queued / running runs of ``trigger`` requested by ``requested_by`` (copilot in-flight cap)."""

        def _do():
            return self._db._db.execute(
                "SELECT COUNT(*) FROM agent_runs WHERE trigger=? AND requested_by=? AND status IN ('queued','running')",
                [trigger, requested_by],
            ).fetchone()[0]

        return int(await self._db.run_async(_do))

    async def get_by_request(self, *, trigger: str, request_id: str) -> dict[str, Any] | None:
        """The run of ``trigger`` whose args.request_id is ``request_id`` (copilot requests)."""

        def _do():
            # S608: column names from internal constants; values bound.
            return self._db._db.execute(
                f"SELECT {', '.join(_COLS)} FROM agent_runs WHERE trigger=? "  # noqa: S608
                "AND json_extract_string(args, '$.request_id')=? ORDER BY started_at DESC LIMIT 1",
                [trigger, request_id],
            ).fetchone()

        row = await self._db.run_async(_do)
        return _row_to_dict(row) if row else None

    async def usage_since(self, since: datetime) -> builtins.list[dict[str, Any]]:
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

    async def attempts_for(self, *, skill: str, trigger: str, session_date: str) -> builtins.list[dict[str, Any]]:
        """Every attempt for (skill, trigger, session_date), oldest first."""

        def _do():
            # S608: column names from internal constants; values bound.
            return self._db._db.execute(
                f"SELECT {', '.join(_COLS)} FROM agent_runs WHERE skill=? AND trigger=? AND session_date=? "  # noqa: S608
                "ORDER BY started_at",
                [skill, trigger, session_date],
            ).fetchall()

        return [_row_to_dict(r) for r in await self._db.run_async(_do)]

    async def exists_for(self, *, skill: str, trigger: str, session_date: str) -> bool:
        """True if the slot (skill, trigger, session_date) is taken: an attempt is active,
        or one finished in a way that is final for the slot (anything but a retryable
        pre-gateway failure / orphan — see ``is_retryable_attempt``)."""
        rows = await self.attempts_for(skill=skill, trigger=trigger, session_date=session_date)
        return any(r["status"] in ACTIVE_STATUSES or not is_retryable_attempt(r) for r in rows)

    async def mark_orphans(self) -> builtins.list[dict[str, Any]]:
        """At startup: runs left queued/running by a previous process can never finish.

        Returns [{run_id, harness_run_id}] so the caller can ask the gateway to stop the
        harness runs that may still be going (best-effort)."""

        def _do():
            rows = self._db._db.execute(
                "SELECT run_id, harness_run_id FROM agent_runs WHERE status IN ('queued','running')"
            ).fetchall()
            for rid, _hid in rows:
                self._db._db.execute(
                    "UPDATE agent_runs SET status='error', finished_at=?, error=? WHERE run_id=?",
                    [_now(), f"{ORPHANED_PREFIX} alt-agi restarted while the run was active", rid],
                )
            return [{"run_id": rid, "harness_run_id": hid} for rid, hid in rows]

        return await self._db.run_async(_do)

    async def recent_unconfirmed(self, since: datetime, limit: int = 5) -> builtins.list[dict[str, Any]]:
        """Recent finished runs with a harness run id that did not complete normally — the
        gateway may still be running them (stop failed, crash). Newest first."""

        def _do():
            # S608: column names from internal constants; values bound.
            return self._db._db.execute(
                f"SELECT {', '.join(_COLS)} FROM agent_runs WHERE harness_run_id IS NOT NULL "  # noqa: S608
                "AND status NOT IN ('queued','running','completed','skipped') AND started_at >= ? "
                "ORDER BY started_at DESC LIMIT ?",
                [since, limit],
            ).fetchall()

        return [_row_to_dict(r) for r in await self._db.run_async(_do)]

    async def produced_records(self, run_id: str) -> builtins.list[str]:
        """IDs of intelligence records, experiments and experiment results stamped with run_id."""

        def _do():
            db = self._db._db
            ids = [
                r[0]
                for r in db.execute(
                    "SELECT intelligence_id FROM intelligence WHERE producer_run_id=? ORDER BY recorded_at", [run_id]
                ).fetchall()
            ]
            ids += [
                f"experiment:{r[0]}"
                for r in db.execute(
                    "SELECT experiment_id FROM experiments "
                    "WHERE json_extract_string(spec, '$.producer_run_id')=? ORDER BY recorded_at",
                    [run_id],
                ).fetchall()
            ]
            ids += [
                f"experiment_result:{r[0]}"
                for r in db.execute(
                    "SELECT result_id FROM experiment_results "
                    "WHERE json_extract_string(result, '$.producer_run_id')=? ORDER BY recorded_at",
                    [run_id],
                ).fetchall()
            ]
            return ids

        return await self._db.run_async(_do)
