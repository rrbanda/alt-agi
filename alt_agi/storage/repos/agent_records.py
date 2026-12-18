"""Reads of the records an agent run produced (intelligence, experiments, results) and of
the run ledger, used by run verification, the copilot and escalation (alt_agi.agent_tier)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from alt_agi.storage.duckdb_database import DuckDatabase


class AgentRecordQueries:
    def __init__(self, db: DuckDatabase) -> None:
        self._db = db

    async def produced_intelligence(self, run_id: str) -> list[tuple]:
        """(intelligence_id, skill_name, typed_output_type, typed_output) of the run's records."""
        db = self._db

        def _do():
            return db._db.execute(
                "SELECT intelligence_id, skill_name, typed_output_type, typed_output FROM intelligence "
                "WHERE producer_run_id=?",
                [run_id],
            ).fetchall()

        return await db.run_async(_do)

    async def grounding_records(self, run_id: str) -> tuple[list[tuple], list[tuple], list[tuple]]:
        """(intelligence rows, experiment rows, experiment-result rows) the run produced."""
        db = self._db

        def _load():
            conn = db._db
            intel = conn.execute(
                "SELECT intelligence_id, evidence, typed_output, typed_output_type, skill_name, summary, "
                "session_date, strategy_id, environment FROM intelligence "
                "WHERE producer_run_id=?",
                [run_id],
            ).fetchall()
            exps = conn.execute(
                "SELECT experiment_id, spec FROM experiments WHERE json_extract_string(spec, '$.producer_run_id')=?",
                [run_id],
            ).fetchall()
            results = conn.execute(
                "SELECT result_id, result FROM experiment_results "
                "WHERE json_extract_string(result, '$.producer_run_id')=?",
                [run_id],
            ).fetchall()
            return intel, exps, results

        return await db.run_async(_load)

    async def run_experiment_ids(self, run_id: str, *, runnable_only: bool) -> list[str]:
        """Experiment ids the run created (``runnable_only``: QUEUED variants only), sorted."""
        db = self._db
        if runnable_only:

            def _do():
                return db._db.execute(
                    "SELECT experiment_id FROM experiment_lifecycle WHERE producer_run_id=? "
                    "AND variant_digest IS NOT NULL ORDER BY experiment_id",
                    [run_id],
                ).fetchall()

        else:

            def _do():
                return db._db.execute(
                    "SELECT experiment_id FROM experiment_lifecycle WHERE producer_run_id=? ORDER BY experiment_id",
                    [run_id],
                ).fetchall()

        return [r[0] for r in await db.run_async(_do)]

    async def count_analyses(self, run_id: str, analysis_kind: str, exclude_id: str | None) -> int:
        """AdvisoryAnalysis records of ``analysis_kind`` the run wrote (other than ``exclude_id``)."""
        db = self._db

        def _do():
            return db._db.execute(
                "SELECT COUNT(*) FROM intelligence WHERE producer_run_id=? AND typed_output_type='AdvisoryAnalysis' "
                "AND json_extract_string(typed_output, '$.analysis_kind')=? AND intelligence_id <> ?",
                [run_id, analysis_kind, exclude_id or ""],
            ).fetchone()[0]

        return int(await db.run_async(_do))

    async def latest_analysis(self, run_id: str, analysis_kind: str) -> tuple | None:
        """(intelligence_id, typed_output) of the run's newest AdvisoryAnalysis of the kind."""
        db = self._db

        def _do():
            return db._db.execute(
                "SELECT intelligence_id, typed_output FROM intelligence WHERE producer_run_id=? "
                "AND typed_output_type='AdvisoryAnalysis' AND json_extract_string(typed_output, '$.analysis_kind')=? "
                "ORDER BY recorded_at DESC LIMIT 1",
                [run_id, analysis_kind],
            ).fetchone()

        return await db.run_async(_do)

    async def count_duplicate_no_ops(self, since: datetime) -> int:
        """Runs since ``since`` that ended no_op with justification 'duplicate'."""
        db = self._db

        def _do():
            return db._db.execute(
                "SELECT count(*) FROM agent_runs WHERE outcome='no_op' AND started_at >= ? "
                "AND json_extract_string(outcome_detail, '$.justification') = 'duplicate'",
                [since],
            ).fetchone()[0]

        return int(await db.run_async(_do) or 0)

    async def intelligence_source_type(self, intelligence_id: str) -> str | None:
        db = self._db
        row = await db.run_async(
            lambda: db._db.execute(
                "SELECT source_type FROM intelligence WHERE intelligence_id=?", [intelligence_id]
            ).fetchone()
        )
        return row[0] if row else None

    async def public_skill_names(self, record_ids: list[str]) -> list[Any]:
        """Distinct skill_name of the PUBLIC_OBSERVATION records among ``record_ids``, sorted."""
        db = self._db
        marks = ",".join("?" for _ in record_ids)
        rows = await db.run_async(
            lambda: db._db.execute(
                f"SELECT DISTINCT skill_name FROM intelligence WHERE intelligence_id IN ({marks}) "  # noqa: S608 — placeholders only
                "AND source_type='PUBLIC_OBSERVATION' ORDER BY skill_name",
                record_ids,
            ).fetchall()
        )
        return [r[0] for r in rows]
