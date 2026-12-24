"""Queries behind the agent value report and verdict (alt_agi.agent_tier.value).

Every method returns raw rows in the column order the value module unpacks; the
environment filters are composed from fixed internal fragments plus bound parameters.
"""

from __future__ import annotations

from datetime import datetime, tzinfo
from typing import Any

from alt_agi.storage.agent_runs import run_environment_sql
from alt_agi.storage.duckdb_database import DuckDatabase

# An experiment's producing run: the lifecycle copy, else the spec's (legacy rows).
EXP_RUN_SQL = "COALESCE(l.producer_run_id, json_extract_string(e.spec, '$.producer_run_id'))"
# The producing run's skill (strategy-copilot = a human asked; anything else = autonomous).
# S608: composed from fixed internal SQL fragments; every value is bound.
EXP_SKILL_SQL = f"(SELECT r.skill FROM agent_runs r WHERE r.run_id = {EXP_RUN_SQL})"  # noqa: S608


def env_filter(
    col_sql: str, col_params: list[Any], environments, environment: str | None, public_ok: bool
) -> tuple[str, list[Any]]:
    clauses, params = [], []
    if environments is not None:
        allowed = sorted(set(environments) | ({"public"} if public_ok else set()))
        clauses.append(f"{col_sql} IN ({', '.join('?' for _ in allowed)})")
        params += col_params + allowed
    if environment:
        clauses.append(f"{col_sql} = ?")
        params += col_params + [environment]
    return (" AND " + " AND ".join(clauses)) if clauses else "", params


def _filters(environments, environment: str | None) -> tuple[str, list[Any], str, list[Any]]:
    env_sql, env_params = run_environment_sql()
    run_where, run_params = env_filter(env_sql, env_params, environments, environment, public_ok=False)
    f_where, f_params = env_filter("f.environment", [], environments, environment, public_ok=True)
    return run_where, run_params, f_where, f_params


class AgentValueQueries:
    def __init__(self, db: DuckDatabase) -> None:
        self._db = db

    async def window_rows(
        self, *, since: datetime, stale_before: datetime, environments, environment: str | None
    ) -> tuple[list[tuple], list[tuple], int, list[tuple]]:
        """(runs, findings, unreviewed backlog count, agent-proposed experiments) since ``since``."""
        db = self._db
        run_where, run_params, f_where, f_params = _filters(environments, environment)

        def _do():
            c = db._db
            # S608: composed from fixed internal SQL fragments; every value is bound.
            runs = c.execute(
                "SELECT run_id, trigger, status, verified, usage, runtime, outcome FROM agent_runs "  # noqa: S608
                # eval replays and chat actions (a human approved or declined each write)
                # are not autonomous agent work: not in the value report's run stats.
                f"WHERE started_at >= ? AND trigger NOT IN ('eval', 'chat'){run_where}",
                [since, *run_params],
            ).fetchall()
            # S608: composed from fixed internal SQL fragments; every value is bound.
            findings = c.execute(
                "SELECT f.kind, f.status, f.created_at, f.reviewed_at, f.occurrences, "  # noqa: S608
                "COALESCE(r.verified, FALSE), f.grounded_in FROM agent_findings f "
                "LEFT JOIN agent_runs r ON r.run_id = f.run_id "
                f"WHERE f.created_at >= ?{f_where}",
                [since, *f_params],
            ).fetchall()
            # S608: composed from fixed internal SQL fragments; every value is bound.
            backlog = c.execute(
                "SELECT COUNT(*) FROM agent_findings f LEFT JOIN agent_runs r ON r.run_id = f.run_id "  # noqa: S608
                "WHERE f.status='open' AND f.created_at < ? AND COALESCE(r.verified, FALSE) "
                f"AND f.kind <> 'open_question'{f_where}",
                [stale_before, *f_params],
            ).fetchone()[0]
            # S608: composed from fixed internal SQL fragments; every value is bound.
            exps = c.execute(
                f"SELECT e.experiment_id, COALESCE(l.status, json_extract_string(e.spec, '$.status')), "  # noqa: S608
                f"{EXP_RUN_SQL}, "
                "(SELECT COUNT(*) FROM experiment_results r WHERE r.experiment_id = e.experiment_id), "
                "(SELECT COUNT(*) FROM experiment_results r WHERE r.experiment_id = e.experiment_id "
                "   AND json_extract_string(r.result, '$.acceptance_met') = 'true') "
                "FROM experiments e LEFT JOIN experiment_lifecycle l ON l.experiment_id = e.experiment_id "
                f"WHERE e.recorded_at >= ? AND {EXP_RUN_SQL} LIKE 'agr\\_%' ESCAPE '\\' "
                "ORDER BY e.recorded_at DESC",
                [since],
            ).fetchall()
            return runs, findings, backlog, exps

        return await db.run_async(_do)

    async def value_start_date(self, meta_key: str, *, environments, environment: str | None, tz: tzinfo) -> str | None:
        """The persisted value-window start (ISO date) under ``meta_key``; derived from the
        first verified scheduled run (ET date in ``tz``) and persisted the first time."""
        db = self._db
        run_where, run_params, _f_where, _f_params = _filters(environments, environment)

        def _first():
            c = db._db
            row = c.execute("SELECT value FROM metadata WHERE key=?", [meta_key]).fetchone()
            if row and row[0]:
                return row[0]
            # S608: composed from fixed internal SQL fragments; every value is bound.
            first = c.execute(
                f"SELECT MIN(started_at) FROM agent_runs WHERE trigger='schedule' AND verified{run_where}",  # noqa: S608
                run_params,
            ).fetchone()[0]
            if first is None:
                return None
            c.execute(
                "INSERT OR IGNORE INTO metadata VALUES (?, ?)", [meta_key, first.astimezone(tz).date().isoformat()]
            )
            return c.execute("SELECT value FROM metadata WHERE key=?", [meta_key]).fetchone()[0]

        return await db.run_async(_first)

    async def verdict_rows(
        self, *, start_dt: datetime, environments, environment: str | None
    ) -> tuple[list[tuple], list[tuple], list[tuple]]:
        """(runs, findings with issue state, agent-proposed experiments) since ``start_dt``."""
        db = self._db
        run_where, run_params, f_where, f_params = _filters(environments, environment)

        def _do():
            c = db._db
            # S608: composed from fixed internal SQL fragments; every value is bound.
            runs = c.execute(
                f"SELECT skill, status, verified, outcome, usage, run_id FROM agent_runs WHERE started_at >= ?{run_where}",  # noqa: S608
                [start_dt, *run_params],
            ).fetchall()
            # S608: composed from fixed internal SQL fragments; every value is bound.
            findings = c.execute(
                "SELECT f.skill, f.kind, f.status, json_extract_string(f.details, '$.severity'), f.created_at, "  # noqa: S608
                "f.reviewed_at, (COALESCE(r1.verified, FALSE) OR COALESCE(r2.verified, FALSE)), f.grounded_in, "
                "i.finding_id IS NOT NULL, i.state, i.state_reason, i.state_updated_at, f.run_id, f.reviewer, "
                "f.statement_hash, f.last_seen_at, f.review_note "
                "FROM agent_findings f LEFT JOIN agent_runs r1 ON r1.run_id = f.run_id "
                "LEFT JOIN agent_finding_issues i ON i.finding_id = f.finding_id "
                "LEFT JOIN agent_runs r2 ON r2.run_id = f.last_run_id "
                f"WHERE f.created_at >= ?{f_where}",
                [start_dt, *f_params],
            ).fetchall()
            # S608: composed from fixed internal SQL fragments; every value is bound.
            exps = c.execute(
                f"SELECT e.experiment_id, COALESCE(l.status, json_extract_string(e.spec, '$.status')), "  # noqa: S608
                f"{EXP_RUN_SQL}, {EXP_SKILL_SQL} FROM experiments e "
                "LEFT JOIN experiment_lifecycle l ON l.experiment_id = e.experiment_id "
                f"WHERE e.recorded_at >= ? AND {EXP_RUN_SQL} LIKE 'agr\\_%' ESCAPE '\\'",
                [start_dt],
            ).fetchall()
            return runs, findings, exps

        return await db.run_async(_do)


def _scorecard_sql(include_real: bool) -> str:
    triggers = "" if include_real else " AND r.trigger = 'eval'"
    # S608: fixed internal SQL; every value is bound.
    return (
        "SELECT r.skill, r.trigger, json_extract_string(r.args, '$.label') AS label, "  # noqa: S608
        "json_extract_string(r.runtime, '$.skill_sha256') AS skill_sha256, COUNT(*) AS runs, "
        "COUNT(*) FILTER (WHERE r.verified) AS verified, "
        "COUNT(*) FILTER (WHERE r.outcome = 'no_op') AS no_ops, "
        "AVG(TRY_CAST(json_extract_string(r.usage, '$.total_tokens') AS DOUBLE)) AS avg_tokens, "
        "AVG((SELECT COUNT(*) FROM agent_tool_failures f WHERE f.run_id = r.run_id)) AS avg_tool_failures "
        "FROM agent_runs r WHERE r.started_at >= ? AND r.status NOT IN ('queued', 'running', 'skipped')"
        f"{triggers} AND (? IS NULL OR r.skill = ?) "
        "GROUP BY 1, 2, 3, 4 ORDER BY 1, 2, 3"
    )


async def eval_scorecard(db, since: Any, *, skill: str | None, include_real: bool) -> list[dict[str, Any]]:
    """Finished runs grouped by skill / trigger / label / reviewed-skill digest: the agent's
    quality per configuration (evaluation replays and, optionally, the real runs)."""
    cols = (
        "skill",
        "trigger",
        "label",
        "skill_sha256",
        "runs",
        "verified",
        "no_ops",
        "avg_tokens",
        "avg_tool_failures",
    )

    def _do():
        rows = db._db.execute(_scorecard_sql(include_real), [since, skill, skill]).fetchall()
        out = []
        for row in rows:
            item = dict(zip(cols, row, strict=True))
            item["verified_rate"] = round(item["verified"] / item["runs"], 4) if item["runs"] else None
            for k in ("avg_tokens", "avg_tool_failures"):
                item[k] = round(float(item[k]), 2) if item[k] is not None else None
            out.append(item)
        return out

    return await db.run_async(_do)
