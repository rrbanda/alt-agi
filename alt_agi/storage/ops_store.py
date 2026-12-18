"""Operational/security tables — kill-switch state and append-only audit trails.

Kept separate from the intelligence schema (duckdb_database._SCHEMA) so the
intelligence schema/migrations can evolve independently. ``init_ops_schema`` is
idempotent and is called from ``DuckDatabase.connect()``/``_reconnect()``.

Append-only guarantee: this module exposes INSERT and SELECT only for
``risk_halt_events`` and ``admin_audit_log``; no code path in alt-agi updates or
deletes their rows, and ``/v1/db/purge`` does not touch them. ``risk_halt_state``
is a single-row-per-scope cache of the latest event (UPSERT), rebuilt from the
same transaction that appends the event.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any

import duckdb

from alt_agi.storage.duckdb_database import DuckDatabase

OPS_TABLES = ("risk_halt_state", "risk_halt_events", "admin_audit_log")

_OPS_SCHEMA = [
    """
    CREATE TABLE IF NOT EXISTS risk_halt_state (
        scope            VARCHAR PRIMARY KEY,
        trading_allowed  BOOLEAN NOT NULL,
        halt_reason      VARCHAR,
        halted_at        TIMESTAMPTZ,
        reinstated_at    TIMESTAMPTZ,
        set_by           VARCHAR,
        updated_at       TIMESTAMPTZ NOT NULL,
        last_event_id    VARCHAR NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS risk_halt_events (
        event_id     VARCHAR PRIMARY KEY,
        scope        VARCHAR NOT NULL,
        action       VARCHAR NOT NULL,          -- HALT | REINSTATE
        reason       VARCHAR,
        actor        VARCHAR NOT NULL,          -- authenticated principal name
        request_id   VARCHAR,
        occurred_at  TIMESTAMPTZ NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_halt_events_at ON risk_halt_events (occurred_at)",
    """
    CREATE TABLE IF NOT EXISTS admin_audit_log (
        audit_id     VARCHAR PRIMARY KEY,
        occurred_at  TIMESTAMPTZ NOT NULL,
        actor        VARCHAR NOT NULL,
        authenticated BOOLEAN NOT NULL,
        method       VARCHAR NOT NULL,
        path         VARCHAR NOT NULL,
        params       JSON NOT NULL DEFAULT '{}',
        status_code  INTEGER,
        outcome      VARCHAR NOT NULL,          -- ALLOWED | DENIED | ERROR
        request_id   VARCHAR,
        client_ip    VARCHAR
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_admin_audit_at ON admin_audit_log (occurred_at)",
]

GLOBAL_SCOPE = "global"


def init_ops_schema(conn: duckdb.DuckDBPyConnection) -> None:
    for stmt in _OPS_SCHEMA:
        conn.execute(stmt)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(v: Any) -> Any:
    return v.astimezone(timezone.utc).isoformat() if isinstance(v, datetime) else v


class OpsRepo:
    """Async accessors for the ops tables; all work runs on the DuckDB writer thread."""

    def __init__(self, db: DuckDatabase) -> None:
        self._db = db

    # ── Kill switch ───────────────────────────────────────────────────────────

    async def get_halt_state(self, scope: str = GLOBAL_SCOPE) -> dict[str, Any]:
        def _do() -> dict[str, Any]:
            row = self._db._db.execute(
                "SELECT trading_allowed, halt_reason, halted_at, reinstated_at, set_by, updated_at "
                "FROM risk_halt_state WHERE scope = ?",
                [scope],
            ).fetchone()
            if row is None:
                return {
                    "trading_allowed": True,
                    "halt_reason": None,
                    "halted_at": None,
                    "reinstated_at": None,
                    "set_by": None,
                    "updated_at": None,
                }
            return {
                "trading_allowed": bool(row[0]),
                "halt_reason": row[1],
                "halted_at": _iso(row[2]),
                "reinstated_at": _iso(row[3]),
                "set_by": row[4],
                "updated_at": _iso(row[5]),
            }

        return await self._db.run_async(_do)

    async def set_halt(
        self,
        *,
        halt: bool,
        reason: str | None,
        actor: str,
        request_id: str | None = None,
        scope: str = GLOBAL_SCOPE,
    ) -> dict[str, Any]:
        """Append a HALT/REINSTATE event and update the current state atomically."""
        now = _now()
        event_id = str(uuid.uuid4())

        def _do() -> None:
            conn = self._db._db
            conn.execute("BEGIN TRANSACTION")
            try:
                conn.execute(
                    "INSERT INTO risk_halt_events VALUES (?, ?, ?, ?, ?, ?, ?)",
                    [event_id, scope, "HALT" if halt else "REINSTATE", reason, actor, request_id, now],
                )
                conn.execute(
                    "INSERT OR REPLACE INTO risk_halt_state VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    [
                        scope,
                        not halt,
                        reason if halt else None,
                        now if halt else None,
                        None if halt else now,
                        actor,
                        now,
                        event_id,
                    ],
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

        await self._db.run_async(_do)
        return await self.get_halt_state(scope)

    async def list_halt_events(self, limit: int = 100) -> list[dict[str, Any]]:
        def _do() -> list[dict[str, Any]]:
            rows = self._db._db.execute(
                "SELECT event_id, scope, action, reason, actor, request_id, occurred_at "
                "FROM risk_halt_events ORDER BY occurred_at DESC, event_id LIMIT ?",
                [limit],
            ).fetchall()
            cols = ["event_id", "scope", "action", "reason", "actor", "request_id", "occurred_at"]
            return [{c: _iso(v) for c, v in zip(cols, r)} for r in rows]

        return await self._db.run_async(_do)

    # ── Admin audit log ───────────────────────────────────────────────────────

    async def append_admin_audit(
        self,
        *,
        actor: str,
        authenticated: bool,
        method: str,
        path: str,
        params: dict[str, Any],
        status_code: int | None,
        outcome: str,
        request_id: str | None,
        client_ip: str | None,
    ) -> str:
        audit_id = str(uuid.uuid4())
        now = _now()
        payload = json.dumps(params, default=str)[:8192]

        def _do() -> None:
            self._db._db.execute(
                "INSERT INTO admin_audit_log VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    audit_id,
                    now,
                    actor,
                    authenticated,
                    method,
                    path,
                    payload,
                    status_code,
                    outcome,
                    request_id,
                    client_ip,
                ],
            )

        await self._db.run_async(_do)
        return audit_id

    async def list_admin_audit(self, limit: int = 100) -> list[dict[str, Any]]:
        def _do() -> list[dict[str, Any]]:
            rows = self._db._db.execute(
                "SELECT audit_id, occurred_at, actor, authenticated, method, path, params, "
                "status_code, outcome, request_id, client_ip FROM admin_audit_log "
                "ORDER BY occurred_at DESC LIMIT ?",
                [limit],
            ).fetchall()
            cols = [
                "audit_id",
                "occurred_at",
                "actor",
                "authenticated",
                "method",
                "path",
                "params",
                "status_code",
                "outcome",
                "request_id",
                "client_ip",
            ]
            out = []
            for r in rows:
                d = {c: _iso(v) for c, v in zip(cols, r)}
                try:
                    d["params"] = json.loads(d["params"]) if isinstance(d["params"], str) else d["params"]
                except ValueError:
                    pass
                out.append(d)
            return out

        return await self._db.run_async(_do)
