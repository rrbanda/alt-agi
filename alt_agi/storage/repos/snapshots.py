"""snapshots repository — idempotent inserts (server-computed canonical digest) and
isolated / point-in-time reads."""

from __future__ import annotations

import builtins
import json
from datetime import datetime
from typing import Any

from alt_agi.storage.digests import resolve_snapshot_digests
from alt_agi.storage.duckdb_database import DuckDatabase
from alt_agi.storage.repos import common
from alt_agi.storage.repos.common import (
    ConflictError,
    context_from,
    insert_once,
    insert_sql,
    parse_json_fields,
    row_to_dict,
    ts,
)
from alt_agi.storage.repos.isolation import isolation_clause, pit_relation

_SNAP_COLS = [
    "snapshot_id",
    "snapshot_type",
    "installation_id",
    "environment",
    "account_ref",
    "strategy_id",
    "strategy_version",
    "config_digest",
    "session_id",
    "session_date",
    "data_feed",
    "source_type",
    "quality",
    "content_digest",
    "observed_at",
    "available_at",
    "recorded_at",
    "payload",
    "limitations",
    "source_ref",
    "canonical_digest",
    "produced_by",
]


class SnapshotRepo:
    def __init__(self, db: DuckDatabase) -> None:
        self._db = db

    async def insert(self, row: dict[str, Any]) -> str:
        """Insert snapshot. Returns 'created', 'exists' (idempotent), or raises ConflictError.

        The canonical digest is computed server-side from the full payload and
        identity; any client ``content_digest`` is preserved as the producer digest.
        """
        snap_id = row["snapshot_id"]
        # A session_date inferred from the payload (api/snapshots.resolve_session_date)
        # is not client-supplied context: digest the row as the client sent it.
        digest_row = {**row, "session_date": None} if row.get("session_date_inferred") else row
        canonical, content = resolve_snapshot_digests(digest_row, row.get("content_digest"))
        # Equivalent identity: an explicit context.session_date equal to the payload's
        # own session_date matches a row first stored with that date inferred.
        alt_canonical = None
        payload = row.get("payload")
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except ValueError:
                payload = None
        if (
            not row.get("session_date_inferred")
            and row.get("session_date")
            and isinstance(payload, dict)
            and payload.get("session_date") == row.get("session_date")
        ):
            alt_canonical = resolve_snapshot_digests({**row, "session_date": None}, row.get("content_digest"))[0]

        def _do():
            db = self._db._db

            def _insert() -> None:
                values = {
                    "snapshot_id": snap_id,
                    "snapshot_type": row["snapshot_type"],
                    "installation_id": row["installation_id"],
                    "environment": row["environment"],
                    "account_ref": row["account_ref"],
                    "strategy_id": row["strategy_id"],
                    "strategy_version": row["strategy_version"],
                    "config_digest": row["config_digest"],
                    "session_id": row.get("session_id"),
                    "session_date": row.get("session_date"),
                    "data_feed": row["data_feed"],
                    "source_type": row["source_type"],
                    "quality": row["quality"],
                    "content_digest": content,
                    "observed_at": ts(row["observed_at"]),
                    "available_at": ts(row["available_at"]),
                    "recorded_at": common.now_utc(),
                    "payload": json.dumps(row["payload"], default=str)
                    if not isinstance(row["payload"], str)
                    else row["payload"],
                    "limitations": json.dumps(row.get("limitations", []), default=str),
                    "source_ref": row.get("source_ref", ""),
                    "canonical_digest": canonical,
                    # Server-assigned provenance; not part of the canonical digest, so a
                    # replay by another principal stays an idempotent "exists".
                    "produced_by": row.get("produced_by"),
                }
                db.execute(insert_sql("snapshots", _SNAP_COLS), [values[c] for c in _SNAP_COLS])

            return insert_once(
                db,
                lookup=("SELECT canonical_digest FROM snapshots WHERE snapshot_id=?", snap_id),
                is_same=lambda digest: digest in (canonical, alt_canonical),
                conflict=lambda: ConflictError(snap_id, f"Snapshot {snap_id!r} exists with different content"),
                insert=_insert,
            )

        return await self._db.run_async(_do)

    async def get_by_id(self, snapshot_id: str) -> dict[str, Any] | None:
        def _do():
            # S608: column names from internal constants; values bound.
            row = self._db._db.execute(
                f"SELECT {','.join(_SNAP_COLS)} FROM snapshots WHERE snapshot_id=?",  # noqa: S608
                [snapshot_id],
            ).fetchone()
            return row

        row = await self._db.run_async(_do)
        if row is None:
            return None
        return self._make_snap_response(row)

    def _make_snap_response(self, row: tuple) -> dict[str, Any]:
        return context_from(parse_json_fields(row_to_dict(row, _SNAP_COLS), ("payload", "limitations")))

    async def list(
        self,
        *,
        snapshot_type: str | None = None,
        source_type: str | None = None,
        strategy_id: str | None = None,
        session_date: str | None = None,
        environment: str | None = None,
        exclude_fixtures: bool = True,
        known_at: datetime | None = None,
        limit: int = 50,
        offset: int = 0,
        produced_by_in: set[str] | None = None,
        legacy_before: str | None = None,
    ) -> builtins.list[dict[str, Any]]:
        """List snapshots with environment isolation.

        produced_by_in: only snapshots whose produced_by is in the set, or (legacy) NULL
        and recorded before ``legacy_before`` — applied in SQL, before LIMIT.

        known_at: point-in-time read — only snapshots recorded at/before known_at,
        with the source_type in force then (see pit_relation).
        """
        cte, rel, pit_params = pit_relation("snapshots", known_at)
        iso_sql, iso_params = isolation_clause(environment, exclude_fixtures)
        clauses, params = [iso_sql], list(iso_params)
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
        if produced_by_in is not None:
            names = sorted(produced_by_in)
            trusted = f"produced_by IN ({','.join('?' * len(names))})" if names else "FALSE"
            if legacy_before:
                clauses.append(f"({trusted} OR (produced_by IS NULL AND recorded_at < ?::TIMESTAMPTZ))")
                params.extend([*names, legacy_before])
            else:
                clauses.append(trusted)
                params.extend(names)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params = pit_params + params + [limit, offset]

        def _do():
            # S608: column names from internal constants; values bound.
            return self._db._db.execute(
                f"{cte}SELECT {','.join(_SNAP_COLS)} FROM {rel} {where} ORDER BY recorded_at DESC LIMIT ? OFFSET ?",  # noqa: S608
                params,
            ).fetchall()

        rows = await self._db.run_async(_do)
        return [self._make_snap_response(r) for r in rows]

    async def verify_ids_exist(self, ids: builtins.list[str]) -> builtins.list[str]:
        if not ids:
            return []

        def _do():
            placeholders = ",".join("?" * len(ids))
            found = {
                r[0]
                # S608: only ? placeholders are interpolated.
                for r in self._db._db.execute(
                    f"SELECT snapshot_id FROM snapshots WHERE snapshot_id IN ({placeholders})",  # noqa: S608
                    ids,
                ).fetchall()
            }
            return [i for i in ids if i not in found]

        return await self._db.run_async(_do)

    async def get_source_types(self, ids: builtins.list[str]) -> dict[str, str]:
        if not ids:
            return {}

        def _do():
            placeholders = ",".join("?" * len(ids))
            return dict(
                # S608: only ? placeholders are interpolated.
                self._db._db.execute(
                    f"SELECT snapshot_id, source_type FROM snapshots WHERE snapshot_id IN ({placeholders})",  # noqa: S608
                    ids,
                ).fetchall()
            )

        return await self._db.run_async(_do)

    async def get_strategy_id(self, snapshot_id: str) -> str | None:
        def _do():
            row = self._db._db.execute(
                "SELECT strategy_id FROM snapshots WHERE snapshot_id=?", [snapshot_id]
            ).fetchone()
            return row[0] if row else None

        return await self._db.run_async(_do)
