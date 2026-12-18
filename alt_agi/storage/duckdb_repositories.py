"""DuckDB repository layer with canonical contract enforcement.

Key behaviors:
- Idempotent creation: same id + same server-computed content digest → 'exists'
- Conflicting creation: same id but different content → raises ConflictError (HTTP 409)
- Server-assigned recorded_at timestamps (UTC, native TIMESTAMPTZ)
- Environment isolation on every operational read (see ``isolation_clause``)
- Historical audit queries ignore expiry but still honour environment isolation
"""

from __future__ import annotations

import builtins

import json
from datetime import datetime, UTC
from typing import Any, cast

import duckdb

from alt_agi.contracts.core import MARKET_WIDE_TYPED_OUTPUT_TYPES, NON_OPERATIONAL_SOURCE_TYPES, SourceType
from alt_agi.contracts.errors import Conflict
from alt_agi.storage.digests import (
    experiment_digest,
    experiment_result_digest,
    intelligence_digest,
    resolve_snapshot_digests,
)
from alt_agi.storage.duckdb_database import DuckDatabase
from alt_agi.storage.repos.account_evidence import AccountEvidenceQueries, EvidenceWindow  # noqa: F401 — re-exported facade


class ConflictError(Conflict):
    """Raised when a record with the same ID but different content already exists.

    A domain ``Conflict``: an uncaught one becomes HTTP 409 ``{"detail": str(exc)}``
    (alt_agi.api.errors)."""

    def __init__(self, record_id: str, message: str | None = None):
        self.record_id = record_id
        super().__init__(detail=message or f"Conflicting record identity: {record_id}")


# ── Environment isolation ─────────────────────────────────────────────────────

# OPERATIONAL_SOURCE_TYPES / NON_OPERATIONAL_SOURCE_TYPES: contracts.core.
# Source types bound to a specific trading environment.
ENVIRONMENT_BOUND_SOURCE_TYPES = {SourceType.LIVE_ACTUAL.value: "live", SourceType.PAPER_ACTUAL.value: "paper"}
# Real account observations — never deleted by the scheduled (automatic) purge.
ACTUAL_SOURCE_TYPES = tuple(sorted(ENVIRONMENT_BOUND_SOURCE_TYPES))

# ── Market-wide (strategy-neutral) public records ─────────────────────────────
# MARKET_WIDE_STRATEGY_ID / MARKET_WIDE_TYPED_OUTPUT_TYPES (contracts.core): one
# market regime / premarket scan per session, shared by every strategy. Reads
# filtered by any strategy_id also return them (strategy_clause).


def is_market_wide(source_type: str | None, typed_output_type: str | None) -> bool:
    """True for PUBLIC_OBSERVATION records of a market-wide typed output type."""
    return source_type == SourceType.PUBLIC_OBSERVATION.value and typed_output_type in MARKET_WIDE_TYPED_OUTPUT_TYPES


def strategy_clause(strategy_id: str, alias: str = "") -> tuple[str, list[Any]]:
    """Strategy filter that also matches market-wide public records.

    A record matches when it belongs to ``strategy_id`` or it is a PUBLIC_OBSERVATION
    record of a market-wide typed output type (stamped ``__market__``, or a
    pre-migration row stamped with a concrete strategy). A ``__market__`` row of any
    other type (rejected on write since v8) is NOT shared with other strategies.
    """
    a = f"{alias}." if alias else ""
    types = sorted(MARKET_WIDE_TYPED_OUTPUT_TYPES)
    sql = (
        f"({a}strategy_id=? OR ({a}source_type='PUBLIC_OBSERVATION' AND "
        f"{a}typed_output_type IN ({','.join('?' * len(types))})))"
    )
    return sql, [strategy_id, *types]


# ── Point-in-time (bitemporal) reads ──────────────────────────────────────────


def pit_relation(table: str, known_at: datetime | None) -> tuple[str, str, list[Any]]:
    """``WITH`` prefix and relation name for reading ``table`` as known at ``known_at``.

    known_at is transaction time (server ``recorded_at``), not producer time:
    - only rows with recorded_at <= known_at exist;
    - source_type is the one in force at known_at: a quarantine logged after
      known_at is undone (original_source_type from quarantine_log), so a record
      quarantined later is still visible as it was then.
    Returns (cte_prefix, relation_name, params); ("", table, []) when known_at is
    None (current-state read, unchanged).
    """
    if known_at is None:
        return "", table, []
    id_col, rtype = {"intelligence": ("intelligence_id", "intelligence"), "snapshots": ("snapshot_id", "snapshot")}[
        table
    ]
    name = f"pit_{table}"
    cte = (
        f"WITH {name} AS ("
        f"SELECT t.* REPLACE (CASE WHEN q.first_at IS NOT NULL AND q.first_at > ? "
        f"AND q.orig IS NOT NULL THEN q.orig ELSE t.source_type END AS source_type) "
        f"FROM {table} t LEFT JOIN ("
        f"SELECT record_id, MIN(quarantined_at) AS first_at, "
        f"arg_min(original_source_type, quarantined_at) AS orig "
        f"FROM quarantine_log WHERE record_type='{rtype}' GROUP BY record_id"
        f") q ON q.record_id = t.{id_col} "
        f"WHERE t.recorded_at <= ?) "
    )
    return cte, name, [known_at, known_at]


def isolation_clause(environment: str | None, exclude_fixtures: bool = True, alias: str = "") -> tuple[str, list[Any]]:
    """SQL predicate implementing source-type / environment isolation.

    - PUBLIC_OBSERVATION: always visible (no account scope).
    - LIVE_ACTUAL: only when environment == "live" (and the row was written for live).
    - PAPER_ACTUAL: only when environment == "paper" (and the row was written for paper).
    - Research / fixture types: only when exclude_fixtures is False (scoped to the
      requested environment's rows when one is given).
    - environment omitted: account-scoped types are never returned (fail closed).
    """
    a = f"{alias}." if alias else ""
    parts = [f"{a}source_type='PUBLIC_OBSERVATION'"]
    params: list[Any] = []
    for st, env in ENVIRONMENT_BOUND_SOURCE_TYPES.items():
        if environment == env:
            parts.append(f"({a}source_type=? AND {a}environment=?)")
            params += [st, env]
    if not exclude_fixtures:
        excluded = sorted(NON_OPERATIONAL_SOURCE_TYPES)
        clause = f"{a}source_type IN ({','.join('?' * len(excluded))})"
        params += excluded
        if environment:
            clause = f"({clause} AND {a}environment=?)"
            params.append(environment)
        parts.append(clause)
    return "(" + " OR ".join(parts) + ")", params


def isolation_description(environment: str | None, exclude_fixtures: bool = True) -> dict[str, Any]:
    """Human/machine-readable description of the isolation applied to a read."""
    allowed = [SourceType.PUBLIC_OBSERVATION.value]
    for st, env in ENVIRONMENT_BOUND_SOURCE_TYPES.items():
        if environment == env:
            allowed.append(st)
    if not exclude_fixtures:
        allowed += sorted(NON_OPERATIONAL_SOURCE_TYPES)
    desc: dict[str, Any] = {
        "environment": environment,
        "source_types": allowed,
        "public_only": environment not in ENVIRONMENT_BOUND_SOURCE_TYPES.values(),
    }
    if not environment:
        desc["note"] = (
            "environment not specified: only PUBLIC_OBSERVATION records returned (fail closed). "
            "Pass environment=paper or environment=live for account-scoped records."
        )
    elif environment not in ENVIRONMENT_BOUND_SOURCE_TYPES.values():
        desc["note"] = (
            f"environment={environment!r} is not a trading environment (paper|live): "
            "only PUBLIC_OBSERVATION records returned."
        )
    return desc


def _now_utc() -> datetime:
    return datetime.now(UTC)


def _ts(dt_or_str: Any) -> datetime:
    """Parse timestamp to UTC datetime. Accepts datetime or ISO string."""
    if isinstance(dt_or_str, datetime):
        return dt_or_str.astimezone(UTC)
    if isinstance(dt_or_str, str):
        s = dt_or_str.replace("Z", "+00:00")
        return datetime.fromisoformat(s).astimezone(UTC)
    raise ValueError(f"Cannot parse timestamp: {dt_or_str!r}")


def _row_to_dict(row: Any, columns: list[str]) -> dict[str, Any]:
    """Convert DuckDB row tuple to dict, serializing datetime to ISO."""
    result = {}
    for col, val in zip(columns, row):
        if isinstance(val, datetime):
            result[col] = val.isoformat()
        elif isinstance(val, str):
            # Try to parse JSON strings back to objects for JSON columns
            result[col] = val
        else:
            result[col] = val
    return result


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

_INTEL_COLS = [
    "intelligence_id",
    "producer_run_id",
    "skill_name",
    "skill_version",
    "model_id",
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
    "input_snapshot_ids",
    "as_of",
    "valid_until",
    "status",
    "evidence",
    "findings",
    "metrics",
    "typed_output",
    "typed_output_type",
    "summary",
    "limitations",
    "supersedes_id",
    "recorded_at",
    "content_digest",
    "produced_by",
]


def _insert_sql(table: str, cols: list[str]) -> str:
    return f"INSERT INTO {table} ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})"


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
            db.execute("BEGIN")
            try:
                existing = db.execute(
                    "SELECT canonical_digest FROM snapshots WHERE snapshot_id=?", [snap_id]
                ).fetchone()
                if existing:
                    db.execute("ROLLBACK")
                    if existing[0] in (canonical, alt_canonical):
                        return "exists"
                    raise ConflictError(snap_id, f"Snapshot {snap_id!r} exists with different content")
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
                    "observed_at": _ts(row["observed_at"]),
                    "available_at": _ts(row["available_at"]),
                    "recorded_at": _now_utc(),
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
                db.execute(_insert_sql("snapshots", _SNAP_COLS), [values[c] for c in _SNAP_COLS])
                db.execute("COMMIT")
                return "created"
            except ConflictError:
                raise
            except Exception:
                try:
                    db.execute("ROLLBACK")
                except Exception:
                    pass
                raise

        return await self._db.run_async(_do)

    async def get_by_id(self, snapshot_id: str) -> dict[str, Any] | None:
        def _do():
            row = self._db._db.execute(
                f"SELECT {','.join(_SNAP_COLS)} FROM snapshots WHERE snapshot_id=?",
                [snapshot_id],
            ).fetchone()
            return row

        row = await self._db.run_async(_do)
        if row is None:
            return None
        return self._make_snap_response(row)

    def _make_snap_response(self, row: tuple) -> dict[str, Any]:
        d = _row_to_dict(row, _SNAP_COLS)
        # Parse JSON fields
        for f in ("payload", "limitations"):
            if isinstance(d.get(f), str):
                try:
                    d[f] = json.loads(d[f])
                except Exception:
                    pass
        # Build canonical context
        d["context"] = {
            "installation_id": d.pop("installation_id"),
            "environment": d.pop("environment"),
            "account_ref": d.pop("account_ref"),
            "strategy_id": d.pop("strategy_id"),
            "strategy_version": d.pop("strategy_version"),
            "config_digest": d.pop("config_digest"),
            "session_id": d.pop("session_id"),
            "session_date": d.pop("session_date"),
            "data_feed": d.pop("data_feed"),
            "source_type": d.pop("source_type"),
        }
        return d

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
            return self._db._db.execute(
                f"{cte}SELECT {','.join(_SNAP_COLS)} FROM {rel} {where} ORDER BY recorded_at DESC LIMIT ? OFFSET ?",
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
                for r in self._db._db.execute(
                    f"SELECT snapshot_id FROM snapshots WHERE snapshot_id IN ({placeholders})",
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
                self._db._db.execute(
                    f"SELECT snapshot_id, source_type FROM snapshots WHERE snapshot_id IN ({placeholders})",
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


class IntelligenceRepo:
    def __init__(self, db: DuckDatabase) -> None:
        self._db = db

    async def insert(self, row: dict[str, Any]) -> str:
        """Insert intelligence. Returns 'created', 'exists', or raises ConflictError.

        The digest covers every client-supplied field (see storage.digests), so a
        replay with any change — typed_output, evidence, environment, ... — is a
        conflict rather than a silently dropped update.
        """
        intel_id = row["intelligence_id"]
        content_digest = intelligence_digest(row)

        def _j(v):
            if v is None:
                return None
            return json.dumps(v, default=str) if not isinstance(v, str) else v

        def _do():
            db = self._db._db
            db.execute("BEGIN")
            try:
                existing = db.execute(
                    "SELECT content_digest FROM intelligence WHERE intelligence_id=?",
                    [intel_id],
                ).fetchone()
                if existing:
                    db.execute("ROLLBACK")
                    if existing[0] == content_digest:
                        return "exists"
                    raise ConflictError(
                        intel_id,
                        f"Intelligence record {intel_id!r} already exists with different content "
                        "(intelligence records are immutable; publish a new intelligence_id "
                        "with supersedes_id to revise it)",
                    )
                values = {
                    "intelligence_id": intel_id,
                    "producer_run_id": row.get("producer_run_id", ""),
                    "skill_name": row["skill_name"],
                    "skill_version": row.get("skill_version", ""),
                    "model_id": row.get("model_id", "deterministic"),
                    "installation_id": row["installation_id"],
                    "environment": row["environment"],
                    "account_ref": row["account_ref"],
                    "strategy_id": row["strategy_id"],
                    "strategy_version": row.get("strategy_version", ""),
                    "config_digest": row.get("config_digest", ""),
                    "session_id": row.get("session_id"),
                    "session_date": row.get("session_date"),
                    "data_feed": row["data_feed"],
                    "source_type": row["source_type"],
                    "input_snapshot_ids": _j(row.get("input_snapshot_ids", [])),
                    "as_of": _ts(row["as_of"]),
                    "valid_until": _ts(row["valid_until"]),
                    "status": row["status"],
                    "evidence": _j(row.get("evidence", [])),
                    "findings": _j(row.get("findings", [])),
                    "metrics": _j(row.get("metrics", {})),
                    "typed_output": _j(row.get("typed_output")),
                    "typed_output_type": row.get("typed_output_type", ""),
                    "summary": row.get("summary", ""),
                    "limitations": _j(row.get("limitations", [])),
                    "supersedes_id": row.get("supersedes_id"),
                    "recorded_at": _now_utc(),
                    "content_digest": content_digest,
                    "produced_by": row.get("produced_by"),  # server-assigned; not in the digest
                }
                db.execute(_insert_sql("intelligence", _INTEL_COLS), [values[c] for c in _INTEL_COLS])
                db.execute("COMMIT")
                return "created"
            except ConflictError:
                raise
            except Exception:
                try:
                    db.execute("ROLLBACK")
                except Exception:
                    pass
                raise

        return await self._db.run_async(_do)

    async def get_content_digest(self, intelligence_id: str) -> str | None:
        """Stored server-computed content digest for an id (None when absent)."""

        def _do():
            return self._db._db.execute(
                "SELECT content_digest FROM intelligence WHERE intelligence_id=?",
                [intelligence_id],
            ).fetchone()

        r = await self._db.run_async(_do)
        return r[0] if r else None

    async def get_scope(self, intelligence_id: str) -> dict[str, Any] | None:
        """Return the scope columns used to validate supersession, or None."""

        def _do():
            return self._db._db.execute(
                "SELECT strategy_id, environment, skill_name, source_type, produced_by "
                "FROM intelligence WHERE intelligence_id=?",
                [intelligence_id],
            ).fetchone()

        r = await self._db.run_async(_do)
        if r is None:
            return None
        return {"strategy_id": r[0], "environment": r[1], "skill_name": r[2], "source_type": r[3], "produced_by": r[4]}

    def _make_intel_response(self, row: tuple) -> dict[str, Any]:
        d = _row_to_dict(row, _INTEL_COLS)
        for f in ("input_snapshot_ids", "evidence", "findings", "metrics", "typed_output", "limitations"):
            if isinstance(d.get(f), str):
                try:
                    d[f] = json.loads(d[f])
                except Exception:
                    pass
        d["context"] = {
            "installation_id": d.pop("installation_id"),
            "environment": d.pop("environment"),
            "account_ref": d.pop("account_ref"),
            "strategy_id": d.pop("strategy_id"),
            "strategy_version": d.pop("strategy_version"),
            "config_digest": d.pop("config_digest"),
            "session_id": d.pop("session_id"),
            "session_date": d.pop("session_date"),
            "data_feed": d.pop("data_feed"),
            "source_type": d.pop("source_type"),
        }
        return d

    async def get_by_id(self, intelligence_id: str) -> dict[str, Any] | None:
        def _do():
            return self._db._db.execute(
                f"SELECT {','.join(_INTEL_COLS)} FROM intelligence WHERE intelligence_id=?",
                [intelligence_id],
            ).fetchone()

        row = await self._db.run_async(_do)
        return self._make_intel_response(row) if row else None

    _NON_OPERATIONAL_SOURCE_TYPES = NON_OPERATIONAL_SOURCE_TYPES

    @staticmethod
    def _not_superseded_clause(
        environment: str | None,
        exclude_fixtures: bool,
        relation: str = "intelligence",
    ) -> tuple[str, list[Any]]:
        """Predicate (outer table alias ``i``) excluding superseded records.

        A superseder only counts when it is visible under the same isolation as
        the read, and a non-operational superseder (fixture/research/quarantined)
        can never hide an operational record — even in audit reads. With a
        point-in-time ``relation`` (pit_relation) only superseders already
        recorded at known_at count.
        """
        iso_sql, iso_params = isolation_clause(environment, exclude_fixtures, alias="s")
        op = "('LIVE_ACTUAL','PAPER_ACTUAL','PUBLIC_OBSERVATION')"
        return (
            f"NOT EXISTS (SELECT 1 FROM {relation} s "
            "WHERE s.supersedes_id = i.intelligence_id "
            f"AND {iso_sql} "
            f"AND (s.source_type IN {op} OR i.source_type NOT IN {op}))",
            iso_params,
        )

    async def list(
        self,
        *,
        skill_name: str | None = None,
        strategy_id: str | None = None,
        environment: str | None = None,
        account_ref: str | None = None,
        session_date: str | None = None,
        source_type: str | None = None,
        typed_output_type: str | None = None,
        as_of_before: str | None = None,
        updated_since: str | None = None,
        exclude_expired: bool = True,
        exclude_fixtures: bool = True,
        exclude_superseded: bool = True,
        known_at: datetime | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> builtins.list[dict[str, Any]]:
        """List intelligence records with environment isolation (see isolation_clause).

        strategy_id also matches market-wide public records (strategy_clause).

        known_at (transaction time) replays what a reader would have seen then:
        rows recorded_at <= known_at; expiry evaluated as valid_until > known_at;
        a record is superseded only by a superseder recorded at/before known_at;
        quarantine applies only if logged at/before known_at. as_of_before is a
        different, producer-time filter (as_of <= value).
        """
        cte, rel, pit_params = pit_relation("intelligence", known_at)
        iso_sql, iso_params = isolation_clause(environment, exclude_fixtures)
        clauses, params = [iso_sql], list(iso_params)
        if skill_name:
            clauses.append("skill_name=?")
            params.append(skill_name)
        if strategy_id:
            st_sql, st_params = strategy_clause(strategy_id)
            clauses.append(st_sql)
            params.extend(st_params)
        if account_ref:
            clauses.append("account_ref=?")
            params.append(account_ref)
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
            clauses.append("as_of <= ?")
            params.append(_ts(as_of_before))
        if updated_since:
            clauses.append("recorded_at >= ?")
            params.append(_ts(updated_since))
        if exclude_expired:
            if known_at is None:
                clauses.append("valid_until > CURRENT_TIMESTAMP")
            else:
                clauses.append("valid_until > ?")
                params.append(known_at)
        if exclude_superseded:
            sup_sql, sup_params = self._not_superseded_clause(environment, exclude_fixtures, rel)
            clauses.append(sup_sql)
            params.extend(sup_params)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params = pit_params + params + [limit, offset]

        def _do():
            return self._db._db.execute(
                f"{cte}SELECT {','.join(_INTEL_COLS)} FROM {rel} i {where} ORDER BY recorded_at DESC LIMIT ? OFFSET ?",
                params,
            ).fetchall()

        rows = await self._db.run_async(_do)
        return [self._make_intel_response(r) for r in rows]

    async def historical_query(
        self,
        *,
        strategy_id: str | None = None,
        skill_name: str | None = None,
        typed_output_type: str | None = None,
        source_type: str | None = None,
        recorded_after: str | None = None,
        recorded_before: str | None = None,
        environment: str | None = None,
        exclude_fixtures: bool = True,
        known_at: datetime | None = None,
        limit: int = 100,
    ) -> builtins.list[dict[str, Any]]:
        """Historical query — ignores expiry and supersession, honours environment isolation.

        known_at: only rows recorded at/before known_at, isolated by the source_type
        in force then (a later quarantine does not hide them).
        """
        limit = min(limit, 500)
        cte, rel, pit_params = pit_relation("intelligence", known_at)
        iso_sql, iso_params = isolation_clause(environment, exclude_fixtures)
        clauses, params = [iso_sql], list(iso_params)
        if strategy_id:
            st_sql, st_params = strategy_clause(strategy_id)
            clauses.append(st_sql)
            params.extend(st_params)
        if skill_name:
            clauses.append("skill_name=?")
            params.append(skill_name)
        if typed_output_type:
            clauses.append("typed_output_type=?")
            params.append(typed_output_type)
        if source_type:
            clauses.append("source_type=?")
            params.append(source_type)
        if recorded_after:
            clauses.append("recorded_at >= ?")
            params.append(_ts(recorded_after))
        if recorded_before:
            clauses.append("recorded_at <= ?")
            params.append(_ts(recorded_before))
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params = pit_params + params + [limit]

        def _do():
            return self._db._db.execute(
                f"{cte}SELECT {','.join(_INTEL_COLS)} FROM {rel} {where} ORDER BY recorded_at DESC LIMIT ?",
                params,
            ).fetchall()

        rows = await self._db.run_async(_do)
        return [self._make_intel_response(r) for r in rows]

    async def performance_summary(
        self,
        *,
        strategy_id: str,
        session_date_from: str | None = None,
        session_date_to: str | None = None,
    ) -> dict[str, Any]:
        """DuckDB analytical query: performance statistics across sessions."""
        clauses = ["strategy_id=?", "typed_output_type='PerformanceEvaluation'", "status='COMPLETE'"]
        params: list[Any] = [strategy_id]
        if session_date_from:
            clauses.append("session_date >= ?")
            params.append(session_date_from)
        if session_date_to:
            clauses.append("session_date <= ?")
            params.append(session_date_to)
        where = "WHERE " + " AND ".join(clauses)

        def _do():
            rows = self._db._db.execute(
                f"SELECT session_date, skill_name, metrics, recorded_at FROM intelligence {where} ORDER BY session_date LIMIT 100",
                params,
            ).fetchall()
            return rows

        rows = await self._db.run_async(_do)
        sessions = []
        for r in rows:
            try:
                metrics = json.loads(r[2]) if isinstance(r[2], str) else (r[2] or {})
            except Exception:
                metrics = {}
            sessions.append(
                {
                    "session_date": r[0],
                    "skill_name": r[1],
                    "metrics": metrics,
                    "recorded_at": r[3].isoformat() if isinstance(r[3], datetime) else str(r[3]),
                }
            )
        return {"sessions": sessions, "count": len(sessions), "strategy_id": strategy_id}

    async def timeseries_query(
        self,
        *,
        strategy_id: str,
        skill_name: str,
        days: int = 90,
        environment: str | None = None,
    ) -> builtins.list[dict[str, Any]]:
        """Return one typed_output row per session_date for dashboard charting.

        Picks the latest non-superseded COMPLETE record per session_date.
        """
        import datetime as _dt  # noqa: PLC0415

        cutoff = _dt.datetime.now(_dt.UTC) - _dt.timedelta(days=days)
        iso_sql, iso_params = isolation_clause(environment, True)
        sup_sql, sup_params = self._not_superseded_clause(environment, True)
        st_sql, st_params = strategy_clause(strategy_id)

        def _do():
            return self._db._db.execute(
                f"""SELECT session_date, typed_output, typed_output_type, model_id, recorded_at
                   FROM intelligence i
                   WHERE {st_sql}
                     AND skill_name=?
                     AND status='COMPLETE'
                     AND recorded_at >= ?
                     AND {iso_sql}
                     AND {sup_sql}
                   ORDER BY session_date ASC, recorded_at DESC""",
                [*st_params, skill_name, cutoff, *iso_params, *sup_params],
            ).fetchall()

        rows = await self._db.run_async(_do)
        # Deduplicate: keep latest per session_date
        seen: set[str] = set()
        result = []
        for r in rows:
            sd = r[0]
            if sd in seen:
                continue
            seen.add(sd)
            try:
                typed_out = json.loads(r[1]) if isinstance(r[1], str) else (r[1] or {})
            except Exception:
                typed_out = {}
            result.append(
                {
                    "session_date": sd,
                    "typed_output": typed_out,
                    "typed_output_type": r[2],
                    "model_id": r[3],
                    "recorded_at": r[4].isoformat() if isinstance(r[4], datetime) else str(r[4]),
                }
            )
        return result

    async def complete_session_dates(
        self,
        *,
        strategy_id: str,
        environment: str | None,
        limit: int = 30,
    ) -> builtins.list[str]:
        """Distinct session dates (desc) with >=1 COMPLETE operational record.

        Computed in SQL so the answer does not depend on how many records a
        single session produced. Falls back to the as_of date when session_date
        was not supplied.
        """
        iso_sql, iso_params = isolation_clause(environment, True)
        st_sql, st_params = strategy_clause(strategy_id)

        def _do():
            return self._db._db.execute(
                f"""SELECT DISTINCT COALESCE(NULLIF(session_date, ''),
                                    strftime(as_of AT TIME ZONE 'UTC', '%Y-%m-%d')) AS sd
                    FROM intelligence
                    WHERE {st_sql} AND status='COMPLETE' AND {iso_sql}
                    ORDER BY sd DESC
                    LIMIT ?""",
                [*st_params, *iso_params, limit],
            ).fetchall()

        return [r[0] for r in await self._db.run_async(_do) if r[0]]

    async def skill_coverage(self, *, strategy_id: str) -> dict[str, Any]:
        """DuckDB analytical query: which skills have records and when."""
        st_sql, st_params = strategy_clause(strategy_id)

        def _do():
            return self._db._db.execute(
                f"""SELECT skill_name, COUNT(*) as cnt,
                          MIN(recorded_at) as first_run,
                          MAX(recorded_at) as last_run
                   FROM intelligence
                   WHERE {st_sql}
                   GROUP BY skill_name
                   ORDER BY last_run DESC
                   LIMIT 50""",
                st_params,
            ).fetchall()

        rows = await self._db.run_async(_do)
        return {
            "skills": [
                {
                    "skill_name": r[0],
                    "record_count": r[1],
                    "first_run": r[2].isoformat() if isinstance(r[2], datetime) else str(r[2]),
                    "last_run": r[3].isoformat() if isinstance(r[3], datetime) else str(r[3]),
                }
                for r in rows
            ],
            "strategy_id": strategy_id,
        }


class ExperimentRepo:
    def __init__(self, db: DuckDatabase) -> None:
        self._db = db

    async def insert_spec(self, row: dict[str, Any]) -> str:
        """Insert an experiment spec. 'created' | 'exists' (same content) | ConflictError."""
        exp_id = row["experiment_id"]
        digest = experiment_digest(row["spec"])

        def _do():
            db = self._db._db
            db.execute("BEGIN")
            try:
                existing = db.execute(
                    "SELECT content_digest FROM experiments WHERE experiment_id=?", [exp_id]
                ).fetchone()
                if existing:
                    db.execute("ROLLBACK")
                    if existing[0] == digest:
                        return "exists"
                    raise ConflictError(exp_id, f"Experiment {exp_id!r} already exists with different content")
                db.execute(
                    "INSERT INTO experiments (experiment_id, hypothesis, spec, created_at, "
                    "recorded_at, content_digest) VALUES (?,?,?,?,?,?)",
                    [
                        exp_id,
                        row["hypothesis"],
                        json.dumps(row["spec"], default=str) if not isinstance(row["spec"], str) else row["spec"],
                        _ts(row["created_at"]),
                        _now_utc(),
                        digest,
                    ],
                )
                db.execute("COMMIT")
                return "created"
            except ConflictError:
                raise
            except Exception:
                try:
                    db.execute("ROLLBACK")
                except Exception:
                    pass
                raise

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
            db.execute("BEGIN")
            try:
                existing = db.execute(
                    "SELECT content_digest FROM experiment_results WHERE result_id=?", [result_id]
                ).fetchone()
                if existing:
                    db.execute("ROLLBACK")
                    if existing[0] == digest:
                        return "exists"
                    raise ConflictError(
                        result_id,
                        f"Experiment result {result_id!r} already exists with different content",
                    )
                db.execute(
                    "INSERT INTO experiment_results (result_id, experiment_id, source_type, "
                    "result, recorded_at, content_digest) VALUES (?,?,?,?,?,?)",
                    [
                        result_id,
                        row["experiment_id"],
                        row["source_type"],
                        json.dumps(row["result"], default=str) if not isinstance(row["result"], str) else row["result"],
                        _now_utc(),
                        digest,
                    ],
                )
                db.execute("COMMIT")
                return "created"
            except ConflictError:
                raise
            except Exception:
                try:
                    db.execute("ROLLBACK")
                except Exception:
                    pass
                raise

        return await self._db.run_async(_do)

    async def get_result(self, result_id: str) -> dict[str, Any] | None:
        def _do():
            return self._db._db.execute(
                "SELECT result_id, experiment_id, source_type, result, recorded_at FROM experiment_results WHERE result_id=?",
                [result_id],
            ).fetchone()

        row = await self._db.run_async(_do)
        if row is None:
            return None
        d = {"result_id": row[0], "experiment_id": row[1], "source_type": row[2], "recorded_at": str(row[4])}
        try:
            d["result"] = json.loads(row[3]) if isinstance(row[3], str) else row[3]
        except Exception:
            d["result"] = {}
        return d

    async def list_results(self, experiment_id: str) -> list[dict[str, Any]]:
        def _do():
            return self._db._db.execute(
                "SELECT result_id, experiment_id, source_type, result, recorded_at FROM experiment_results WHERE experiment_id=? ORDER BY recorded_at",
                [experiment_id],
            ).fetchall()

        rows = await self._db.run_async(_do)
        results = []
        for row in rows:
            d = {"result_id": row[0], "experiment_id": row[1], "source_type": row[2], "recorded_at": str(row[4])}
            try:
                d["result"] = json.loads(row[3]) if isinstance(row[3], str) else row[3]
            except Exception:
                d["result"] = {}
            results.append(d)
        return results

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


class PurgeRepo:
    """Data lifecycle management — purge stale operational and fixture records.

    Never purged (permanent audit trail): experiments, experiment_results,
    quarantine_log, and QUARANTINED_FIXTURE rows (the quarantined records the
    log refers to). A retention window of 0 (or None) disables that category.
    All destructive operations require explicit dry_run=False.
    """

    # Eligibility predicates. {cut} is bound to the category's cutoff timestamp.
    _INTEL_CATEGORIES = {
        "fixture": "source_type = 'SYNTHETIC_FIXTURE' AND recorded_at < ?",
        "stale": "source_type NOT IN ('SYNTHETIC_FIXTURE', 'QUARANTINED_FIXTURE') AND valid_until < ?",
    }
    _SNAP_CATEGORIES = {
        "fixture": "source_type = 'SYNTHETIC_FIXTURE' AND recorded_at < ?",
        "old": "source_type NOT IN ('SYNTHETIC_FIXTURE', 'QUARANTINED_FIXTURE') AND recorded_at < ?",
    }

    def __init__(self, db: DuckDatabase) -> None:
        self._db = db

    @staticmethod
    def _cutoff(days: int | None) -> datetime | None:
        from datetime import timedelta

        if not days:
            return None  # 0 / None → category disabled
        if days < 0:
            raise ValueError("retention days must be >= 0 (0 disables the category)")
        return _now_utc() - timedelta(days=days)

    @staticmethod
    def _eligible_predicate(
        categories: dict[str, str], cutoffs: dict[str, datetime | None], alias: str = ""
    ) -> tuple[str, list[Any]]:
        parts, params = [], []
        for name, pred in categories.items():
            cut = cutoffs.get(name)
            if cut is None:
                continue
            if alias:
                pred = (
                    pred.replace("source_type", f"{alias}.source_type")
                    .replace("recorded_at", f"{alias}.recorded_at")
                    .replace("valid_until", f"{alias}.valid_until")
                )
            parts.append(f"({pred})")
            params.append(cut)
        if not parts:
            return "FALSE", []
        return "(" + " OR ".join(parts) + ")", params

    async def purge_expired_intelligence(
        self,
        *,
        intel_retention_days: int | None = 90,
        fixture_retention_days: int | None = 7,
        dry_run: bool = True,
        protect_actual: bool = False,
    ) -> dict[str, Any]:
        """Purge intelligence records past their retention window.

        ``protect_actual`` (the scheduled purge) keeps every PAPER_ACTUAL / LIVE_ACTUAL record.

        Eligibility:
        - SYNTHETIC_FIXTURE with recorded_at older than fixture_retention_days
        - Operational/research records whose valid_until is older than
          intel_retention_days (expired AND stale, not merely expired)
        QUARANTINED_FIXTURE is never eligible.
        """
        cutoffs = {
            "fixture": self._cutoff(fixture_retention_days),
            "stale": self._cutoff(intel_retention_days),
        }
        cats = self._INTEL_CATEGORIES
        if protect_actual:
            keep = f" AND source_type NOT IN ({', '.join(repr(t) for t in ACTUAL_SOURCE_TYPES)})"
            cats = {name: pred + keep for name, pred in cats.items()}

        def _count(pred: str, params: list[Any]) -> int:
            return cast(
                tuple, self._db._db.execute(f"SELECT COUNT(*) FROM intelligence WHERE {pred}", params).fetchone()
            )[0]

        def _do():
            counts = {name: (_count(cats[name], [cut]) if cut is not None else 0) for name, cut in cutoffs.items()}
            elig_e, p_e = self._eligible_predicate(cats, cutoffs, "eligible")
            elig_r, p_r = self._eligible_predicate(cats, cutoffs, "ref")
            # Eligible records still referenced as supersedes_id by a surviving record.
            superseded_ref_count = self._db._db.execute(
                f"""SELECT COUNT(*) FROM intelligence eligible
                    WHERE {elig_e}
                    AND EXISTS (
                      SELECT 1 FROM intelligence ref
                      WHERE ref.supersedes_id = eligible.intelligence_id AND NOT {elig_r}
                    )""",
                p_e + p_r,
            ).fetchone()[0]
            total = counts["fixture"] + counts["stale"]

            if dry_run:
                return {
                    "dry_run": True,
                    "fixture_records_eligible": counts["fixture"],
                    "stale_operational_records_eligible": counts["stale"],
                    "total_eligible": total,
                    "superseded_reference_break_count": superseded_ref_count,
                    "deleted": 0,
                    "disabled_categories": [n for n, c in cutoffs.items() if c is None],
                }

            pred, params = self._eligible_predicate(cats, cutoffs)
            self._db._db.execute("BEGIN")
            try:
                self._db._db.execute(f"DELETE FROM intelligence WHERE {pred}", params)
                self._db._db.execute("COMMIT")
            except Exception:
                try:
                    self._db._db.execute("ROLLBACK")
                except Exception:
                    pass
                raise

            return {
                "dry_run": False,
                "fixture_records_deleted": counts["fixture"],
                "stale_operational_records_deleted": counts["stale"],
                "total_deleted": total,
                "disabled_categories": [n for n, c in cutoffs.items() if c is None],
            }

        return await self._db.run_async(_do)

    async def purge_old_snapshots(
        self,
        *,
        snapshot_retention_days: int | None = 90,
        fixture_retention_days: int | None = 7,
        dry_run: bool = True,
        protect_actual: bool = False,
    ) -> dict[str, Any]:
        """Purge snapshot records past their retention window.

        Eligibility:
        - SYNTHETIC_FIXTURE with recorded_at older than fixture_retention_days
        - Operational/research snapshots with recorded_at older than snapshot_retention_days
        QUARANTINED_FIXTURE is never eligible. A snapshot cited by any intelligence record's
        ``input_snapshot_ids`` is never deleted (reported as ``cited_snapshots_retained``).
        ``protect_actual`` (the scheduled purge) also keeps every PAPER_ACTUAL / LIVE_ACTUAL
        snapshot (``actual_snapshots_retained``).
        """
        cutoffs = {
            "fixture": self._cutoff(fixture_retention_days),
            "old": self._cutoff(snapshot_retention_days),
        }
        cats = self._SNAP_CATEGORIES
        cited = (
            "EXISTS (SELECT 1 FROM intelligence i WHERE "
            "list_contains(from_json(i.input_snapshot_ids, '[\"VARCHAR\"]'), snapshots.snapshot_id))"
        )
        actual = f"source_type IN ({', '.join(repr(t) for t in ACTUAL_SOURCE_TYPES)})"
        guard = f"NOT {cited}" + (f" AND NOT ({actual})" if protect_actual else "")

        def _count(sql: str, params: list[Any]) -> int:
            return int(cast(tuple, self._db._db.execute(sql, params).fetchone())[0])

        def _do():
            elig, p = self._eligible_predicate(cats, cutoffs)
            counts = {
                name: (
                    _count(f"SELECT COUNT(*) FROM snapshots WHERE ({cats[name]}) AND {guard}", [cut])
                    if cut is not None
                    else 0
                )
                for name, cut in cutoffs.items()
            }
            cited_kept = _count(f"SELECT COUNT(*) FROM snapshots WHERE {elig} AND {cited}", p)
            actual_kept = (
                _count(f"SELECT COUNT(*) FROM snapshots WHERE {elig} AND NOT {cited} AND ({actual})", p)
                if protect_actual
                else 0
            )
            total = counts["fixture"] + counts["old"]
            retained = {
                "cited_snapshots_retained": cited_kept,
                "actual_snapshots_retained": actual_kept,
                "snapshot_reference_break_count": 0,
            }

            if dry_run:
                return {
                    "dry_run": True,
                    "fixture_snapshots_eligible": counts["fixture"],
                    "old_operational_snapshots_eligible": counts["old"],
                    "total_eligible": total,
                    **retained,
                    "deleted": 0,
                    "disabled_categories": [n for n, c in cutoffs.items() if c is None],
                }

            self._db._db.execute("BEGIN")
            try:
                self._db._db.execute(f"DELETE FROM snapshots WHERE {elig} AND {guard}", p)
                self._db._db.execute("COMMIT")
            except Exception:
                try:
                    self._db._db.execute("ROLLBACK")
                except Exception:
                    pass
                raise

            return {
                "dry_run": False,
                "fixture_snapshots_deleted": counts["fixture"],
                "old_operational_snapshots_deleted": counts["old"],
                "total_deleted": total,
                **retained,
                "disabled_categories": [n for n, c in cutoffs.items() if c is None],
            }

        return await self._db.run_async(_do)

    async def purge_agent_audit(self, *, retention_days: int | None = 90, dry_run: bool = True) -> dict[str, Any]:
        """Purge agent-tier / extractor audit rows older than the retention window.

        Eligibility:
        - agent_runs that are finished (not queued/running), started before the cutoff
          and finished (if at all) before it; their agent_evidence rows go with them.
          Evidence of a run younger than the window is never purged.
        - agent_evidence rows whose run row no longer exists, recorded before the cutoff.
        - extractor_runs created before the cutoff.
        ``retention_days=None`` disables the category. Records that cite a purged run
        keep their rendered evidence[] (source, reference, digest); the counts of such
        references are reported like the snapshot/intelligence purge does.
        """
        cutoff = self._cutoff(retention_days)
        disabled = cutoff is None
        # Runs cited by an open or escalated finding keep their row and evidence (the finding
        # is still being reviewed / tracked as an issue and must stay verifiable).
        cited_runs = (
            "SELECT run_id FROM agent_findings WHERE status IN ('open', 'escalated') "
            "UNION SELECT last_run_id FROM agent_findings "
            "WHERE status IN ('open', 'escalated') AND last_run_id IS NOT NULL"
        )
        runs_pred = (
            "status NOT IN ('queued', 'running') AND started_at < ? "
            f"AND COALESCE(finished_at, started_at) < ? AND run_id NOT IN ({cited_runs})"
        )
        runs_sub = f"SELECT run_id FROM agent_runs WHERE {runs_pred}"
        orphan_pred = (
            f"recorded_at < ? AND run_id NOT IN (SELECT run_id FROM agent_runs) AND run_id NOT IN ({cited_runs})"
        )

        def _count(sql: str, params: list[Any]) -> int:
            return int(cast(tuple, self._db._db.execute(sql, params).fetchone())[0])

        def _do():
            if disabled:
                counts = {"agent_runs": 0, "agent_evidence": 0, "extractor_runs": 0}
                breaks = {"producer_run_reference_break_count": 0, "extractor_intelligence_reference_break_count": 0}
            else:
                c2 = [cutoff, cutoff]
                counts = {
                    "agent_runs": _count(f"SELECT COUNT(*) FROM agent_runs WHERE {runs_pred}", c2),
                    "agent_evidence": _count(
                        f"SELECT COUNT(*) FROM agent_evidence WHERE run_id IN ({runs_sub}) OR ({orphan_pred})",
                        [*c2, cutoff],
                    ),
                    "extractor_runs": _count("SELECT COUNT(*) FROM extractor_runs WHERE created_at < ?", [cutoff]),
                }
                breaks = {
                    "producer_run_reference_break_count": _count(
                        f"SELECT COUNT(*) FROM intelligence WHERE producer_run_id IN ({runs_sub})", c2
                    ),
                    "extractor_intelligence_reference_break_count": _count(
                        "SELECT COUNT(*) FROM extractor_runs x WHERE x.created_at < ? AND EXISTS "
                        "(SELECT 1 FROM intelligence i WHERE i.intelligence_id = x.intelligence_id)",
                        [cutoff],
                    ),
                }
            total = sum(counts.values())
            disabled_categories = ["agent_audit"] if disabled else []
            if dry_run:
                return {
                    "dry_run": True,
                    **{f"{t}_eligible": n for t, n in counts.items()},
                    "total_eligible": total,
                    **breaks,
                    "deleted": 0,
                    "disabled_categories": disabled_categories,
                }
            if disabled:
                return {
                    "dry_run": False,
                    **{f"{t}_deleted": 0 for t in counts},
                    "total_deleted": 0,
                    "disabled_categories": disabled_categories,
                }
            c2 = [cutoff, cutoff]
            self._db._db.execute("BEGIN")
            try:
                # Evidence first (it is selected through its run), then the runs.
                self._db._db.execute(
                    f"DELETE FROM agent_evidence WHERE run_id IN ({runs_sub}) OR ({orphan_pred})", [*c2, cutoff]
                )
                self._db._db.execute(f"DELETE FROM agent_runs WHERE {runs_pred}", c2)
                self._db._db.execute("DELETE FROM extractor_runs WHERE created_at < ?", [cutoff])
                self._db._db.execute("COMMIT")
            except Exception:
                try:
                    self._db._db.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            return {
                "dry_run": False,
                **{f"{t}_deleted": n for t, n in counts.items()},
                "total_deleted": total,
                "disabled_categories": [],
            }

        return await self._db.run_async(_do)

    async def row_count_alert_check(self, threshold: int = 100000) -> dict[str, Any]:
        """Check if any table exceeds the alert threshold. Log WARNING if so."""
        import logging as _logging

        _logger = _logging.getLogger(__name__)

        from alt_agi.storage.duckdb_database import MONITORED_TABLES  # noqa: PLC0415

        def _do():
            counts: dict[str, int] = {}
            for t in MONITORED_TABLES:
                try:
                    row = self._db._db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()
                except duckdb.CatalogException:
                    continue  # table not created on this schema version
                counts[t] = row[0] if row else 0
            return counts

        counts = await self._db.run_async(_do)
        alerts = {t: c for t, c in counts.items() if c > threshold}
        if alerts:
            for t, c in alerts.items():
                _logger.warning(
                    "duckdb table %s has %d rows (threshold %d) — consider running POST /v1/db/purge",
                    t,
                    c,
                    threshold,
                )
        return {
            "counts": counts,
            "alerts": alerts,
            "threshold": threshold,
            "has_alerts": bool(alerts),
        }
