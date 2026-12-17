"""Experiment-loop outcome counts — the hook the agent value report reads.

``await experiment_outcome_counts(db)`` (async; runs on the single-writer executor):

* proposed       — experiments ever created
* queued         — currently QUEUED (either phase)
* not_runnable   — currently NOT_RUNNABLE
* evaluated      — primary backtest verdict recorded (any verdict)
* improved / no_effect / worse / inconclusive — primary verdict counts, NON-provisional only
* provisional          — evaluated while the engine's fidelity was partial (any verdict)
* provisional_improved — provisional IMPROVED verdicts; never counted as value
* promotable     — replication verdict IMPROVED (reached PROMOTABLE, whatever happened after)
* not_replicated — currently NOT_REPLICATED
* pr_opened      — a promotion PR was recorded (PR_OPENED or later)
* promoted       — PR merged
* rejected       — PR closed unmerged or admin override
"""
from __future__ import annotations

from alt_agi.storage.duckdb_database import DuckDatabase

OUTCOME_KEYS = ("proposed", "queued", "not_runnable", "evaluated", "improved", "no_effect", "worse",
                "inconclusive", "provisional", "provisional_improved", "promotable", "not_replicated",
                "pr_opened", "promoted", "rejected")


async def experiment_outcome_counts(db: DuckDatabase) -> dict[str, int]:
    def _do():
        return db._db.execute("""
            SELECT
              (SELECT count(*) FROM experiments),
              count(*) FILTER (WHERE status = 'QUEUED'),
              count(*) FILTER (WHERE status = 'NOT_RUNNABLE'),
              count(*) FILTER (WHERE verdict IS NOT NULL),
              count(*) FILTER (WHERE verdict = 'IMPROVED' AND NOT coalesce(provisional, false)),
              count(*) FILTER (WHERE verdict = 'NO_EFFECT' AND NOT coalesce(provisional, false)),
              count(*) FILTER (WHERE verdict = 'WORSE' AND NOT coalesce(provisional, false)),
              count(*) FILTER (WHERE verdict = 'INCONCLUSIVE' AND NOT coalesce(provisional, false)),
              count(*) FILTER (WHERE provisional),
              count(*) FILTER (WHERE provisional AND (verdict = 'IMPROVED' OR replication_verdict = 'IMPROVED')),
              count(*) FILTER (WHERE replication_verdict = 'IMPROVED' AND NOT coalesce(provisional, false)),
              count(*) FILTER (WHERE status = 'NOT_REPLICATED'),
              count(*) FILTER (WHERE pr_url IS NOT NULL),
              count(*) FILTER (WHERE status = 'PROMOTED'),
              count(*) FILTER (WHERE status = 'REJECTED')
            FROM experiment_lifecycle
        """).fetchone()
    row = await db.run_async(_do)
    return {k: int(v or 0) for k, v in zip(OUTCOME_KEYS, row)}
