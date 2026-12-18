"""Account-evidence snapshot / ranking reads for the post-close import and the
intelligence-gate / lever value reports.

Callers pass the SQL predicates they already own — ``isolation_clause(...)`` and
``alt_agi.api.provenance.trusted_evidence_sql(...)`` — as ``(sql, params)`` pairs; those
fragments are built from fixed internal text with every value bound as a parameter.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from alt_agi.storage.duckdb_database import DuckDatabase

SqlFragment = tuple[str, list[Any]]
# A snapshot's session date: the column, else the payload's (legacy rows).
_SESSION_DATE_COL = "COALESCE(session_date, json_extract_string(payload, '$.session_date'))"


@dataclass(frozen=True)
class EvidenceWindow:
    """Optional strategy and inclusive session-date bounds (ISO dates) of an evidence read."""

    strategy_id: str | None = None
    start: str | None = None
    end: str | None = None

    def predicate(self, col: str) -> SqlFragment:
        """`` AND ...`` predicate over the session-date expression ``col`` (fixed internal SQL)."""
        sql, params = "", []
        if self.strategy_id:
            sql += " AND strategy_id=?"
            params.append(self.strategy_id)
        if self.start:
            sql += f" AND {col} >= ?"
            params.append(self.start)
        if self.end:
            sql += f" AND {col} <= ?"
            params.append(self.end)
        return sql, params


def _snapshot_dicts(rows: list[tuple]) -> list[dict[str, Any]]:
    return [
        {
            "snapshot_id": r[0],
            "environment": r[1],
            "source_type": r[2],
            "session_date": r[3],
            "recorded_at": str(r[4]),
            "payload": r[5],
        }
        for r in rows
    ]


class AccountEvidenceQueries:
    def __init__(self, db: DuckDatabase) -> None:
        self._db = db

    async def latest_session_snapshot_id(self, snapshot_type: str, session_id: str, trusted: SqlFragment) -> str | None:
        """Newest snapshot of the type for a backend session (``trusted`` predicate applied)."""
        db = self._db
        t_sql, t_params = trusted

        def _do():
            return db._db.execute(
                f"SELECT snapshot_id FROM snapshots WHERE snapshot_type=? AND session_id=?{t_sql} "  # noqa: S608 — fixed predicate, bound params
                "ORDER BY recorded_at DESC LIMIT 1",
                [snapshot_type, session_id, *t_params],
            ).fetchone()

        row = await db.run_async(_do)
        return row[0] if row else None

    async def latest_trade_outcome_id(self, session_date: str, trusted: SqlFragment) -> str | None:
        """Newest TRADE_OUTCOME snapshot for the session date (``trusted`` predicate applied)."""
        db = self._db
        t_sql, t_params = trusted

        def _do():
            # S608: composed from fixed internal SQL fragments; every value is bound.
            return db._db.execute(
                "SELECT snapshot_id FROM snapshots WHERE snapshot_type='TRADE_OUTCOME' AND "  # noqa: S608
                "COALESCE(CAST(session_date AS VARCHAR), json_extract_string(payload, '$.session_date')) = ?"
                f"{t_sql} ORDER BY recorded_at DESC LIMIT 1",
                [session_date, *t_params],
            ).fetchone()

        row = await db.run_async(_do)
        return row[0] if row else None

    async def gate_inputs(
        self,
        *,
        isolation: SqlFragment,
        trusted: dict[str, SqlFragment],
        window: EvidenceWindow,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        """(TRADE_OUTCOME snapshots, DECISION snapshots, deterministic COMPLETE CandidateRanking
        records) under ``isolation`` within the strategy / session-date window, oldest first."""
        db = self._db
        iso_sql, iso_params = isolation

        def _do():
            conn = db._db
            w_sql, w_params = window.predicate(_SESSION_DATE_COL)
            r_sql, r_params = window.predicate("session_date")
            snaps: dict[str, list[dict[str, Any]]] = {"TRADE_OUTCOME": [], "DECISION": []}
            for stype in snaps:
                rows = conn.execute(
                    f"""SELECT snapshot_id, environment, source_type, session_date, recorded_at, payload
                    FROM snapshots WHERE snapshot_type=? AND {iso_sql}{trusted[stype][0]}{w_sql}
                    ORDER BY recorded_at, snapshot_id""",  # noqa: S608 — fixed predicates, bound params
                    [stype, *iso_params, *trusted[stype][1], *w_params],
                ).fetchall()
                snaps[stype] = _snapshot_dicts(rows)
            rows = conn.execute(
                f"""SELECT intelligence_id, environment, source_type, session_date, recorded_at, typed_output
                FROM intelligence
                WHERE typed_output_type='CandidateRanking' AND model_id='deterministic'
                  AND status='COMPLETE' AND {iso_sql}{r_sql}
                ORDER BY recorded_at, intelligence_id""",  # noqa: S608 — fixed predicates, bound params
                [*iso_params, *r_params],
            ).fetchall()
            ranks = [
                {
                    "intelligence_id": r[0],
                    "environment": r[1],
                    "source_type": r[2],
                    "session_date": r[3],
                    "recorded_at": str(r[4]),
                    "typed_output": r[5],
                }
                for r in rows
            ]
            return snaps["TRADE_OUTCOME"], snaps["DECISION"], ranks

        return await db.run_async(_do)

    async def typed_snapshots(
        self,
        snapshot_type: str,
        *,
        isolation: SqlFragment,
        trusted: SqlFragment,
        window: EvidenceWindow,
    ) -> list[dict[str, Any]]:
        """Snapshots of ``snapshot_type`` under ``isolation`` + ``trusted`` within the strategy /
        session-date window, oldest first."""
        db = self._db
        iso_sql, iso_params = isolation
        w_sql, w_params = window.predicate(_SESSION_DATE_COL)
        sql, params = trusted[0] + w_sql, [*trusted[1], *w_params]

        def _do() -> list[dict[str, Any]]:
            rows = db._db.execute(
                f"""SELECT snapshot_id, environment, source_type, session_date, recorded_at, payload
                FROM snapshots WHERE snapshot_type=? AND {iso_sql}{sql}
                ORDER BY recorded_at, snapshot_id""",  # noqa: S608 — fixed predicates, bound params
                [snapshot_type, *iso_params, *params],
            ).fetchall()
            return _snapshot_dicts(rows)

        return await db.run_async(_do)
