"""DuckDB repository layer with canonical contract enforcement.

Key behaviors:
- Idempotent creation: same content_digest + same id → returns 'exists'
- Conflicting creation: same id but different content → raises ConflictError (HTTP 409)
- Server-assigned recorded_at timestamps (UTC, native TIMESTAMPTZ)
- Operational queries exclude expired, synthetic, and INSUFFICIENT_DATA records
- Historical audit queries preserve all records
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any

from alt_agi.storage.duckdb_database import DuckDatabase


class ConflictError(Exception):
    """Raised when a record with the same ID but different content already exists."""
    def __init__(self, record_id: str):
        self.record_id = record_id
        super().__init__(f"Conflicting record identity: {record_id}")


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _ts(dt_or_str: Any) -> datetime:
    """Parse timestamp to UTC datetime. Accepts datetime or ISO string."""
    if isinstance(dt_or_str, datetime):
        return dt_or_str.astimezone(timezone.utc)
    if isinstance(dt_or_str, str):
        s = dt_or_str.replace("Z", "+00:00")
        return datetime.fromisoformat(s).astimezone(timezone.utc)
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
    "snapshot_id", "snapshot_type", "installation_id", "environment",
    "account_ref", "strategy_id", "strategy_version", "config_digest",
    "session_id", "session_date", "data_feed", "source_type", "quality",
    "content_digest", "observed_at", "available_at", "recorded_at",
    "payload", "limitations", "source_ref",
]

_INTEL_COLS = [
    "intelligence_id", "producer_run_id", "skill_name", "skill_version",
    "model_id", "installation_id", "environment", "account_ref",
    "strategy_id", "strategy_version", "config_digest", "session_id",
    "session_date", "data_feed", "source_type", "input_snapshot_ids",
    "as_of", "valid_until", "status", "evidence", "findings", "metrics",
    "typed_output", "typed_output_type", "summary", "limitations",
    "supersedes_id", "recorded_at",
]


class SnapshotRepo:
    def __init__(self, db: DuckDatabase) -> None:
        self._db = db

    async def insert(self, row: dict[str, Any]) -> str:
        """Insert snapshot. Returns 'created', 'exists' (idempotent), or raises ConflictError."""
        snap_id = row["snapshot_id"]

        def _do():
            db = self._db._db
            db.execute("BEGIN")
            try:
                existing = db.execute(
                    "SELECT content_digest FROM snapshots WHERE snapshot_id=?", [snap_id]
                ).fetchone()
                if existing:
                    db.execute("ROLLBACK")
                    if existing[0] == row.get("content_digest"):
                        return "exists"
                    raise ConflictError(snap_id)
                recorded = _now_utc()
                db.execute(
                    """INSERT INTO snapshots VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    [
                        snap_id,
                        row["snapshot_type"],
                        row["installation_id"],
                        row["environment"],
                        row["account_ref"],
                        row["strategy_id"],
                        row["strategy_version"],
                        row["config_digest"],
                        row.get("session_id"),
                        row.get("session_date"),
                        row["data_feed"],
                        row["source_type"],
                        row["quality"],
                        row["content_digest"],
                        _ts(row["observed_at"]),
                        _ts(row["available_at"]),
                        recorded,
                        json.dumps(row["payload"], default=str) if not isinstance(row["payload"], str) else row["payload"],
                        json.dumps(row.get("limitations", []), default=str),
                        row.get("source_ref", ""),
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
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        clauses, params = [], []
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

        def _do():
            return self._db._db.execute(
                f"SELECT {','.join(_SNAP_COLS)} FROM snapshots {where} ORDER BY recorded_at DESC LIMIT ? OFFSET ?",
                params,
            ).fetchall()

        rows = await self._db.run_async(_do)
        return [self._make_snap_response(r) for r in rows]

    async def verify_ids_exist(self, ids: list[str]) -> list[str]:
        if not ids:
            return []

        def _do():
            placeholders = ",".join("?" * len(ids))
            found = {
                r[0] for r in self._db._db.execute(
                    f"SELECT snapshot_id FROM snapshots WHERE snapshot_id IN ({placeholders})",
                    ids,
                ).fetchall()
            }
            return [i for i in ids if i not in found]

        return await self._db.run_async(_do)

    async def get_strategy_id(self, snapshot_id: str) -> str | None:
        def _do():
            row = self._db._db.execute(
                "SELECT strategy_id FROM snapshots WHERE snapshot_id=?", [snapshot_id]
            ).fetchone()
            return row[0] if row else None

        return await self._db.run_async(_do)


def _norm_ts(v: Any) -> str:
    """Normalize any timestamp representation to ISO 8601 UTC string for digest."""
    if isinstance(v, datetime):
        return v.astimezone(timezone.utc).isoformat()
    if isinstance(v, str):
        try:
            return datetime.fromisoformat(v.replace("Z", "+00:00")).astimezone(timezone.utc).isoformat()
        except (ValueError, TypeError):
            return str(v)
    return str(v)


def _canonical_intel_digest(row: dict[str, Any]) -> str:
    """Canonical digest over immutable intelligence fields (excludes recorded_at, producer_run_id).

    Timestamps are normalized to UTC ISO 8601 so string vs datetime representations match.
    """
    key = {
        "intelligence_id": str(row.get("intelligence_id", "")),
        "skill_name": str(row.get("skill_name", "")),
        "as_of": _norm_ts(row.get("as_of", "")),
        "valid_until": _norm_ts(row.get("valid_until", "")),
        "status": str(row.get("status", "")),
        "typed_output_type": str(row.get("typed_output_type", "")),
        "strategy_id": str(row.get("strategy_id", "")),
        "installation_id": str(row.get("installation_id", "")),
    }
    return hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()


class IntelligenceRepo:
    def __init__(self, db: DuckDatabase) -> None:
        self._db = db

    async def insert(self, row: dict[str, Any]) -> str:
        """Insert intelligence. Returns 'created', 'exists', or raises ConflictError."""
        intel_id = row["intelligence_id"]

        content_digest = _canonical_intel_digest(row)

        def _do():
            db = self._db._db
            db.execute("BEGIN")
            try:
                existing = db.execute(
                    "SELECT skill_name, as_of, valid_until, status, typed_output_type, strategy_id, installation_id "
                    "FROM intelligence WHERE intelligence_id=?",
                    [intel_id],
                ).fetchone()
                if existing:
                    stored_digest = _canonical_intel_digest({
                        "intelligence_id": intel_id,
                        "skill_name": existing[0],
                        "as_of": str(existing[1]),
                        "valid_until": str(existing[2]),
                        "status": existing[3],
                        "typed_output_type": existing[4],
                        "strategy_id": existing[5],
                        "installation_id": existing[6],
                    })
                    db.execute("ROLLBACK")
                    if stored_digest == content_digest:
                        return "exists"
                    raise ConflictError(intel_id)
                recorded = _now_utc()

                def _j(v):
                    if v is None:
                        return None
                    return json.dumps(v, default=str) if not isinstance(v, str) else v

                db.execute(
                    f"INSERT INTO intelligence VALUES ({','.join(['?']*len(_INTEL_COLS))})",
                    [
                        intel_id,
                        row.get("producer_run_id", ""),
                        row["skill_name"],
                        row.get("skill_version", ""),
                        row.get("model_id", "deterministic"),
                        row["installation_id"],
                        row["environment"],
                        row["account_ref"],
                        row["strategy_id"],
                        row.get("strategy_version", ""),
                        row.get("config_digest", ""),
                        row.get("session_id"),
                        row.get("session_date"),
                        row["data_feed"],
                        row["source_type"],
                        _j(row.get("input_snapshot_ids", [])),
                        _ts(row["as_of"]),
                        _ts(row["valid_until"]),
                        row["status"],
                        _j(row.get("evidence", [])),
                        _j(row.get("findings", [])),
                        _j(row.get("metrics", {})),
                        _j(row.get("typed_output")),
                        row.get("typed_output_type", ""),
                        row.get("summary", ""),
                        _j(row.get("limitations", [])),
                        row.get("supersedes_id"),
                        recorded,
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

    # Source types that are NEVER returned in operational retrieval.
    # LIVE_ACTUAL and PAPER_ACTUAL are operational but environment-scoped.
    # PUBLIC_OBSERVATION is shareable across environments (no account scope).
    # HISTORICAL_REPLAY and SHADOW_SIMULATION are research-only — excluded from all
    # operational queries. Set exclude_fixtures=False to include them.
    _NON_OPERATIONAL_SOURCE_TYPES = frozenset({
        "SYNTHETIC_FIXTURE",
        "QUARANTINED_FIXTURE",
        "HISTORICAL_REPLAY",
        "SHADOW_SIMULATION",
    })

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
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """List intelligence records with environment-aware scope isolation.

        When exclude_fixtures=True (default):
        - SYNTHETIC_FIXTURE and QUARANTINED_FIXTURE are always excluded.
        - If environment is provided, LIVE_ACTUAL/PAPER_ACTUAL records are
          filtered to match that environment. PUBLIC_OBSERVATION records are
          always included regardless of environment (market data has no account scope).
        """
        clauses, params = [], []
        if skill_name:
            clauses.append("skill_name=?")
            params.append(skill_name)
        if strategy_id:
            clauses.append("strategy_id=?")
            params.append(strategy_id)
        if environment:
            # PUBLIC_OBSERVATION is shared across all environments — always include it
            # regardless of which environment the pipeline wrote it under.
            clauses.append("(environment=? OR source_type='PUBLIC_OBSERVATION')")
            params.append(environment)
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
            clauses.append("valid_until > CURRENT_TIMESTAMP")
        if exclude_fixtures:
            # Exclude non-operational source types (fixtures, replay, simulation)
            excluded = sorted(self._NON_OPERATIONAL_SOURCE_TYPES)
            placeholders = ",".join("?" * len(excluded))
            clauses.append(f"source_type NOT IN ({placeholders})")
            params.extend(excluded)
        if exclude_superseded:
            # Exclude records that have been superseded by a newer Hermes-enhanced record.
            # A superseded record's intelligence_id appears as supersedes_id in another record.
            clauses.append(
                "intelligence_id NOT IN "
                "(SELECT supersedes_id FROM intelligence WHERE supersedes_id IS NOT NULL)"
            )
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params += [limit, offset]

        def _do():
            return self._db._db.execute(
                f"SELECT {','.join(_INTEL_COLS)} FROM intelligence {where} ORDER BY recorded_at DESC LIMIT ? OFFSET ?",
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
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Historical query — includes all records regardless of expiry. Use source_type to scope."""
        limit = min(limit, 500)
        clauses, params = [], []
        if strategy_id:
            clauses.append("strategy_id=?")
            params.append(strategy_id)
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
        params.append(limit)

        def _do():
            return self._db._db.execute(
                f"SELECT {','.join(_INTEL_COLS)} FROM intelligence {where} ORDER BY recorded_at DESC LIMIT ?",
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
            sessions.append({
                "session_date": r[0],
                "skill_name": r[1],
                "metrics": metrics,
                "recorded_at": r[3].isoformat() if isinstance(r[3], datetime) else str(r[3]),
            })
        return {"sessions": sessions, "count": len(sessions), "strategy_id": strategy_id}

    async def timeseries_query(
        self,
        *,
        strategy_id: str,
        skill_name: str,
        days: int = 90,
    ) -> list[dict[str, Any]]:
        """Return one typed_output row per session_date for dashboard charting.

        Picks the latest non-superseded COMPLETE record per session_date.
        """
        import datetime as _dt  # noqa: PLC0415
        cutoff = (_dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(days=days)).isoformat()

        def _do():
            return self._db._db.execute(
                """SELECT session_date, typed_output, typed_output_type, model_id, recorded_at
                   FROM intelligence
                   WHERE strategy_id=?
                     AND skill_name=?
                     AND status='COMPLETE'
                     AND recorded_at >= ?
                     AND source_type NOT IN ('SYNTHETIC_FIXTURE','QUARANTINED_FIXTURE')
                     AND intelligence_id NOT IN
                         (SELECT supersedes_id FROM intelligence WHERE supersedes_id IS NOT NULL)
                   ORDER BY session_date ASC, recorded_at DESC""",
                [strategy_id, skill_name, cutoff],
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
            result.append({
                "session_date": sd,
                "typed_output": typed_out,
                "typed_output_type": r[2],
                "model_id": r[3],
                "recorded_at": r[4].isoformat() if isinstance(r[4], datetime) else str(r[4]),
            })
        return result

    async def skill_coverage(self, *, strategy_id: str) -> dict[str, Any]:
        """DuckDB analytical query: which skills have records and when."""
        def _do():
            return self._db._db.execute(
                """SELECT skill_name, COUNT(*) as cnt,
                          MIN(recorded_at) as first_run,
                          MAX(recorded_at) as last_run
                   FROM intelligence
                   WHERE strategy_id=?
                   GROUP BY skill_name
                   ORDER BY last_run DESC
                   LIMIT 50""",
                [strategy_id],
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
        def _do():
            self._db._db.execute("BEGIN")
            try:
                existing = self._db._db.execute(
                    "SELECT experiment_id FROM experiments WHERE experiment_id=?", [row["experiment_id"]]
                ).fetchone()
                if existing:
                    self._db._db.execute("ROLLBACK")
                    return "exists"
                recorded = _now_utc()
                self._db._db.execute(
                    "INSERT INTO experiments VALUES (?,?,?,?,?)",
                    [
                        row["experiment_id"],
                        row["hypothesis"],
                        json.dumps(row["spec"], default=str) if not isinstance(row["spec"], str) else row["spec"],
                        _ts(row["created_at"]),
                        recorded,
                    ],
                )
                self._db._db.execute("COMMIT")
                return "created"
            except Exception:
                self._db._db.execute("ROLLBACK")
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
        d = {"experiment_id": row[0], "hypothesis": row[1], "recorded_at": row[4].isoformat() if isinstance(row[4], datetime) else str(row[4])}
        try:
            d["spec"] = json.loads(row[2]) if isinstance(row[2], str) else row[2]
        except Exception:
            d["spec"] = {}
        d["created_at"] = row[3].isoformat() if isinstance(row[3], datetime) else str(row[3])
        return d

    async def insert_result(self, row: dict[str, Any]) -> str:
        def _do():
            existing = self._db._db.execute(
                "SELECT result_id FROM experiment_results WHERE result_id=?", [row["result_id"]]
            ).fetchone()
            if existing:
                return "exists"
            recorded = _now_utc()
            self._db._db.execute(
                "INSERT INTO experiment_results VALUES (?,?,?,?,?)",
                [
                    row["result_id"],
                    row["experiment_id"],
                    row["source_type"],
                    json.dumps(row["result"], default=str) if not isinstance(row["result"], str) else row["result"],
                    recorded,
                ],
            )
            return "created"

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
    """Data lifecycle management — purge expired and fixture records.

    Experiment records and quarantine_log are never purged (permanent audit trail).
    All destructive operations require explicit dry_run=False.
    """

    def __init__(self, db: DuckDatabase) -> None:
        self._db = db

    async def purge_expired_intelligence(
        self,
        *,
        intel_retention_days: int = 90,
        fixture_retention_days: int = 7,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        """Purge intelligence records past their retention window.

        Eligibility:
        - SYNTHETIC_FIXTURE or QUARANTINED_FIXTURE with recorded_at older than fixture_retention_days
        - Operational records where valid_until is older than intel_retention_days
          (expired AND stale — not just expired, which would remove today's records at session end)

        dry_run=True (default): count eligible rows only, delete nothing.
        """
        from datetime import timedelta
        now = _now_utc()
        fixture_cutoff = now - timedelta(days=fixture_retention_days)
        intel_cutoff = now - timedelta(days=intel_retention_days)

        def _do():
            fixture_count = self._db._db.execute(
                """SELECT COUNT(*) FROM intelligence
                   WHERE source_type IN ('SYNTHETIC_FIXTURE', 'QUARANTINED_FIXTURE')
                     AND recorded_at < ?""",
                [fixture_cutoff],
            ).fetchone()[0]

            stale_count = self._db._db.execute(
                """SELECT COUNT(*) FROM intelligence
                   WHERE source_type NOT IN ('SYNTHETIC_FIXTURE', 'QUARANTINED_FIXTURE')
                     AND valid_until < ?""",
                [intel_cutoff],
            ).fetchone()[0]

            # Referential integrity: count eligible records still referenced as supersedes_id
            # by other (non-eligible) records. Deleting them severs the supersession chain.
            superseded_ref_count = self._db._db.execute(
                """SELECT COUNT(*) FROM intelligence eligible
                   WHERE (
                     (eligible.source_type IN ('SYNTHETIC_FIXTURE', 'QUARANTINED_FIXTURE') AND eligible.recorded_at < ?)
                     OR (eligible.source_type NOT IN ('SYNTHETIC_FIXTURE', 'QUARANTINED_FIXTURE') AND eligible.valid_until < ?)
                   )
                   AND EXISTS (
                     SELECT 1 FROM intelligence ref
                     WHERE ref.supersedes_id = eligible.intelligence_id
                       AND NOT (
                         (ref.source_type IN ('SYNTHETIC_FIXTURE', 'QUARANTINED_FIXTURE') AND ref.recorded_at < ?)
                         OR (ref.source_type NOT IN ('SYNTHETIC_FIXTURE', 'QUARANTINED_FIXTURE') AND ref.valid_until < ?)
                       )
                   )""",
                [fixture_cutoff, intel_cutoff, fixture_cutoff, intel_cutoff],
            ).fetchone()[0]

            if dry_run:
                return {
                    "dry_run": True,
                    "fixture_records_eligible": fixture_count,
                    "stale_operational_records_eligible": stale_count,
                    "total_eligible": fixture_count + stale_count,
                    "superseded_reference_break_count": superseded_ref_count,
                    "deleted": 0,
                }

            self._db._db.execute("BEGIN")
            try:
                self._db._db.execute(
                    """DELETE FROM intelligence
                       WHERE source_type IN ('SYNTHETIC_FIXTURE', 'QUARANTINED_FIXTURE')
                         AND recorded_at < ?""",
                    [fixture_cutoff],
                )
                self._db._db.execute(
                    """DELETE FROM intelligence
                       WHERE source_type NOT IN ('SYNTHETIC_FIXTURE', 'QUARANTINED_FIXTURE')
                         AND valid_until < ?""",
                    [intel_cutoff],
                )
                self._db._db.execute("COMMIT")
            except Exception:
                try:
                    self._db._db.execute("ROLLBACK")
                except Exception:
                    pass
                raise

            return {
                "dry_run": False,
                "fixture_records_deleted": fixture_count,
                "stale_operational_records_deleted": stale_count,
                "total_deleted": fixture_count + stale_count,
            }

        return await self._db.run_async(_do)

    async def purge_old_snapshots(
        self,
        *,
        snapshot_retention_days: int = 90,
        fixture_retention_days: int = 7,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        """Purge snapshot records past their retention window.

        Eligibility:
        - SYNTHETIC_FIXTURE or QUARANTINED_FIXTURE with recorded_at older than fixture_retention_days
        - Operational snapshots with recorded_at older than snapshot_retention_days

        dry_run=True (default): count eligible rows only, delete nothing.
        """
        from datetime import timedelta
        now = _now_utc()
        fixture_cutoff = now - timedelta(days=fixture_retention_days)
        snap_cutoff = now - timedelta(days=snapshot_retention_days)

        def _do():
            fixture_count = self._db._db.execute(
                """SELECT COUNT(*) FROM snapshots
                   WHERE source_type IN ('SYNTHETIC_FIXTURE', 'QUARANTINED_FIXTURE')
                     AND recorded_at < ?""",
                [fixture_cutoff],
            ).fetchone()[0]

            old_snap_count = self._db._db.execute(
                """SELECT COUNT(*) FROM snapshots
                   WHERE source_type NOT IN ('SYNTHETIC_FIXTURE', 'QUARANTINED_FIXTURE')
                     AND recorded_at < ?""",
                [snap_cutoff],
            ).fetchone()[0]

            # Referential integrity: eligible snapshots still referenced in intelligence
            # input_snapshot_ids (JSON array). Uses LIKE — safe because snapshot_ids are UUIDs.
            snap_ref_count = self._db._db.execute(
                """SELECT COUNT(*) FROM snapshots s
                   WHERE (
                     (s.source_type IN ('SYNTHETIC_FIXTURE', 'QUARANTINED_FIXTURE') AND s.recorded_at < ?)
                     OR (s.source_type NOT IN ('SYNTHETIC_FIXTURE', 'QUARANTINED_FIXTURE') AND s.recorded_at < ?)
                   )
                   AND EXISTS (
                     SELECT 1 FROM intelligence i
                     WHERE i.input_snapshot_ids LIKE '%' || s.snapshot_id || '%'
                   )""",
                [fixture_cutoff, snap_cutoff],
            ).fetchone()[0]

            if dry_run:
                return {
                    "dry_run": True,
                    "fixture_snapshots_eligible": fixture_count,
                    "old_operational_snapshots_eligible": old_snap_count,
                    "total_eligible": fixture_count + old_snap_count,
                    "snapshot_reference_break_count": snap_ref_count,
                    "deleted": 0,
                }

            self._db._db.execute("BEGIN")
            try:
                self._db._db.execute(
                    """DELETE FROM snapshots
                       WHERE source_type IN ('SYNTHETIC_FIXTURE', 'QUARANTINED_FIXTURE')
                         AND recorded_at < ?""",
                    [fixture_cutoff],
                )
                self._db._db.execute(
                    """DELETE FROM snapshots
                       WHERE source_type NOT IN ('SYNTHETIC_FIXTURE', 'QUARANTINED_FIXTURE')
                         AND recorded_at < ?""",
                    [snap_cutoff],
                )
                self._db._db.execute("COMMIT")
            except Exception:
                try:
                    self._db._db.execute("ROLLBACK")
                except Exception:
                    pass
                raise

            return {
                "dry_run": False,
                "fixture_snapshots_deleted": fixture_count,
                "old_operational_snapshots_deleted": old_snap_count,
                "total_deleted": fixture_count + old_snap_count,
            }

        return await self._db.run_async(_do)

    async def row_count_alert_check(self, threshold: int = 100000) -> dict[str, Any]:
        """Check if any table exceeds the alert threshold. Log WARNING if so."""
        import logging as _logging
        _logger = _logging.getLogger(__name__)

        tables = ["snapshots", "intelligence", "experiments",
                  "experiment_results", "quarantine_log"]

        def _do():
            counts: dict[str, int] = {}
            for t in tables:
                row = self._db._db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()
                counts[t] = row[0] if row else 0
            return counts

        counts = await self._db.run_async(_do)
        alerts = {t: c for t, c in counts.items() if c > threshold}
        if alerts:
            for t, c in alerts.items():
                _logger.warning(
                    "duckdb table %s has %d rows (threshold %d) — consider running POST /v1/db/purge",
                    t, c, threshold,
                )
        return {
            "counts": counts,
            "alerts": alerts,
            "threshold": threshold,
            "has_alerts": bool(alerts),
        }
