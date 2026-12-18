"""intelligence repository — immutable records (idempotent insert keyed by a
server-computed content digest), isolated / point-in-time / historical reads and the
dashboard aggregates."""

from __future__ import annotations

import builtins
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from alt_agi.contracts.core import NON_OPERATIONAL_SOURCE_TYPES
from alt_agi.storage.digests import intelligence_digest
from alt_agi.storage.duckdb_database import DuckDatabase
from alt_agi.storage.repos import common
from alt_agi.storage.repos.common import (
    ConflictError,
    context_from,
    insert_once,
    insert_sql,
    iso_or_str,
    parse_json_fields,
    row_to_dict,
    ts,
)
from alt_agi.storage.repos.isolation import isolation_clause, pit_relation, strategy_clause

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

_INTEL_JSON_FIELDS = ("input_snapshot_ids", "evidence", "findings", "metrics", "typed_output", "limitations")


def intelligence_conflict(intel_id: str) -> ConflictError:
    """The 409 for an existing intelligence id with different content."""
    return ConflictError(
        intel_id,
        f"Intelligence record {intel_id!r} already exists with different content "
        "(intelligence records are immutable; publish a new intelligence_id "
        "with supersedes_id to revise it)",
    )


@dataclass(frozen=True)
class IntelligenceFilter:
    """Filters of ``IntelligenceRepo.query`` (see its docstring for the semantics)."""

    skill_name: str | None = None
    strategy_id: str | None = None
    environment: str | None = None
    account_ref: str | None = None
    session_date: str | None = None
    source_type: str | None = None
    typed_output_type: str | None = None
    as_of_before: str | None = None
    updated_since: str | None = None
    exclude_expired: bool = True
    exclude_fixtures: bool = True
    exclude_superseded: bool = True
    known_at: datetime | None = None
    limit: int = 50
    offset: int = 0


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

            def _insert() -> None:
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
                    "as_of": ts(row["as_of"]),
                    "valid_until": ts(row["valid_until"]),
                    "status": row["status"],
                    "evidence": _j(row.get("evidence", [])),
                    "findings": _j(row.get("findings", [])),
                    "metrics": _j(row.get("metrics", {})),
                    "typed_output": _j(row.get("typed_output")),
                    "typed_output_type": row.get("typed_output_type", ""),
                    "summary": row.get("summary", ""),
                    "limitations": _j(row.get("limitations", [])),
                    "supersedes_id": row.get("supersedes_id"),
                    "recorded_at": common.now_utc(),
                    "content_digest": content_digest,
                    "produced_by": row.get("produced_by"),  # server-assigned; not in the digest
                }
                db.execute(insert_sql("intelligence", _INTEL_COLS), [values[c] for c in _INTEL_COLS])

            return insert_once(
                db,
                lookup=("SELECT content_digest FROM intelligence WHERE intelligence_id=?", intel_id),
                is_same=lambda digest: digest == content_digest,
                conflict=lambda: intelligence_conflict(intel_id),
                insert=_insert,
            )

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
        d = parse_json_fields(row_to_dict(row, _INTEL_COLS), _INTEL_JSON_FIELDS)
        return context_from(d)

    async def get_by_id(self, intelligence_id: str) -> dict[str, Any] | None:
        def _do():
            # S608: column names from internal constants; values bound.
            return self._db._db.execute(
                f"SELECT {','.join(_INTEL_COLS)} FROM intelligence WHERE intelligence_id=?",  # noqa: S608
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
        # S608: composed from fixed internal SQL fragments; every value is bound.
        return (
            f"NOT EXISTS (SELECT 1 FROM {relation} s "  # noqa: S608
            "WHERE s.supersedes_id = i.intelligence_id "
            f"AND {iso_sql} "
            f"AND (s.source_type IN {op} OR i.source_type NOT IN {op}))",
            iso_params,
        )

    async def list(self, query: IntelligenceFilter | None = None, /, **filters: Any) -> builtins.list[dict[str, Any]]:
        """List intelligence records (``IntelligenceFilter``, or its fields as keywords)."""
        return await self.query(query if query is not None else IntelligenceFilter(**filters))

    def _where(self, q: IntelligenceFilter, rel: str) -> tuple[str, builtins.list[Any]]:
        iso_sql, iso_params = isolation_clause(q.environment, q.exclude_fixtures)
        clauses, params = [iso_sql], list(iso_params)

        def add(sql: str, *values: Any) -> None:
            clauses.append(sql)
            params.extend(values)

        if q.skill_name:
            add("skill_name=?", q.skill_name)
        if q.strategy_id:
            st_sql, st_params = strategy_clause(q.strategy_id)
            add(st_sql, *st_params)
        for col, value in (
            ("account_ref", q.account_ref),
            ("session_date", q.session_date),
            ("source_type", q.source_type),
            ("typed_output_type", q.typed_output_type),
        ):
            if value:
                add(f"{col}=?", value)
        if q.as_of_before:
            add("as_of <= ?", ts(q.as_of_before))
        if q.updated_since:
            add("recorded_at >= ?", ts(q.updated_since))
        if q.exclude_expired and q.known_at is None:
            add("valid_until > CURRENT_TIMESTAMP")
        elif q.exclude_expired:
            add("valid_until > ?", q.known_at)
        if q.exclude_superseded:
            sup_sql, sup_params = self._not_superseded_clause(q.environment, q.exclude_fixtures, rel)
            add(sup_sql, *sup_params)
        return ("WHERE " + " AND ".join(clauses)) if clauses else "", params

    async def query(self, q: IntelligenceFilter) -> builtins.list[dict[str, Any]]:
        """List intelligence records with environment isolation (see isolation_clause).

        strategy_id also matches market-wide public records (strategy_clause).

        known_at (transaction time) replays what a reader would have seen then:
        rows recorded_at <= known_at; expiry evaluated as valid_until > known_at;
        a record is superseded only by a superseder recorded at/before known_at;
        quarantine applies only if logged at/before known_at. as_of_before is a
        different, producer-time filter (as_of <= value).
        """
        cte, rel, pit_params = pit_relation("intelligence", q.known_at)
        where, params = self._where(q, rel)
        params = pit_params + params + [q.limit, q.offset]

        def _do():
            # S608: column names from internal constants; values bound.
            return self._db._db.execute(
                f"{cte}SELECT {','.join(_INTEL_COLS)} FROM {rel} i {where} ORDER BY recorded_at DESC LIMIT ? OFFSET ?",  # noqa: S608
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
            params.append(ts(recorded_after))
        if recorded_before:
            clauses.append("recorded_at <= ?")
            params.append(ts(recorded_before))
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params = pit_params + params + [limit]

        def _do():
            # S608: column names from internal constants; values bound.
            return self._db._db.execute(
                f"{cte}SELECT {','.join(_INTEL_COLS)} FROM {rel} {where} ORDER BY recorded_at DESC LIMIT ?",  # noqa: S608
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
            # S608: composed from fixed internal SQL fragments; every value is bound.
            rows = self._db._db.execute(
                f"SELECT session_date, skill_name, metrics, recorded_at FROM intelligence {where} ORDER BY session_date LIMIT 100",  # noqa: S608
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
                    "recorded_at": iso_or_str(r[3]),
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
            # S608: composed from fixed internal SQL fragments; every value is bound.
            return self._db._db.execute(
                f"""SELECT session_date, typed_output, typed_output_type, model_id, recorded_at
                   FROM intelligence i
                   WHERE {st_sql}
                     AND skill_name=?
                     AND status='COMPLETE'
                     AND recorded_at >= ?
                     AND {iso_sql}
                     AND {sup_sql}
                   ORDER BY session_date ASC, recorded_at DESC""",  # noqa: S608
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
                    "recorded_at": iso_or_str(r[4]),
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
            # S608: composed from fixed internal SQL fragments; every value is bound.
            return self._db._db.execute(
                f"""SELECT DISTINCT COALESCE(NULLIF(session_date, ''),
                                    strftime(as_of AT TIME ZONE 'UTC', '%Y-%m-%d')) AS sd
                    FROM intelligence
                    WHERE {st_sql} AND status='COMPLETE' AND {iso_sql}
                    ORDER BY sd DESC
                    LIMIT ?""",  # noqa: S608
                [*st_params, *iso_params, limit],
            ).fetchall()

        return [r[0] for r in await self._db.run_async(_do) if r[0]]

    async def skill_coverage(self, *, strategy_id: str) -> dict[str, Any]:
        """DuckDB analytical query: which skills have records and when."""
        st_sql, st_params = strategy_clause(strategy_id)

        def _do():
            # S608: composed from fixed internal SQL fragments; every value is bound.
            return self._db._db.execute(
                f"""SELECT skill_name, COUNT(*) as cnt,
                          MIN(recorded_at) as first_run,
                          MAX(recorded_at) as last_run
                   FROM intelligence
                   WHERE {st_sql}
                   GROUP BY skill_name
                   ORDER BY last_run DESC
                   LIMIT 50""",  # noqa: S608
                st_params,
            ).fetchall()

        rows = await self._db.run_async(_do)
        return {
            "skills": [
                {
                    "skill_name": r[0],
                    "record_count": r[1],
                    "first_run": iso_or_str(r[2]),
                    "last_run": iso_or_str(r[3]),
                }
                for r in rows
            ],
            "strategy_id": strategy_id,
        }
