"""Experiment-loop outcome counts — the hook the agent value report reads.

``await experiment_outcome_counts(db)`` (async; runs on the single-writer executor):

* proposed       — experiments ever created
* queued         — currently QUEUED (either phase)
* not_runnable   — currently NOT_RUNNABLE
* evaluated      — primary backtest verdict recorded (any verdict)
* improved / no_effect / worse / inconclusive — primary verdict counts, NON-provisional only;
                 ``improved`` additionally requires per-ambiguity-mode verdicts (v1.5: robust
                 under both the conservative and optimistic intra-bar readings)
* ambiguity_sensitive  — primary verdicts INCONCLUSIVE because the two ambiguity modes disagreed
* fidelity_bracket_sensitive — primary verdicts INCONCLUSIVE because v1.6 fidelity bracket corners
                         disagreed
* provisional          — evaluated while the engine's fidelity was partial (any verdict)
* provisional_improved — provisional IMPROVED verdicts; never counted as value
* promotable     — replication verdict IMPROVED, robust and non-provisional (reached PROMOTABLE,
                   whatever happened after)
* not_replicated — currently NOT_REPLICATED
* pr_opened      — a promotion PR was recorded (PR_OPENED or later)
* promoted       — promotion PR merged (``promoted_at`` set; legacy status PROMOTED)
* rejected       — PR closed unmerged or admin override
* monitoring     — currently MONITORING (merged, awaiting / collecting forward evidence)
* forward_confirmed — promoted changes confirmed by a forward window (IMPROVED or NO_EFFECT
                   with Δ >= 0 at every corner after the minimum days) and not reverted —
                   the STRONGEST value evidence
* reversal_proposed — currently REVERSAL_PROPOSED / REVERSAL_PR_OPENED
* reverted       — revert PR merged: a promoted change that was WORSE forward (counts AGAINST value)
* no_ops                — accepted "nothing to propose" outcomes of experiment-proposing runs
* duplicate_no_ops      — of those, justified only by re-submitting an existing variant
                          (LOW-QUALITY: capped, see agent_tier/experiment_no_op.py; a value
                          report should not count them as useful work)
"""
from __future__ import annotations

from alt_agi.storage.duckdb_database import DuckDatabase

OUTCOME_KEYS = ("proposed", "queued", "not_runnable", "evaluated", "improved", "no_effect", "worse",
                "inconclusive", "provisional", "provisional_improved", "promotable", "not_replicated",
                "pr_opened", "promoted", "rejected", "ambiguity_sensitive", "fidelity_bracket_sensitive",
                "monitoring", "forward_confirmed", "reversal_proposed", "reverted", "no_ops", "duplicate_no_ops")


async def experiment_outcome_counts(db: DuckDatabase) -> dict[str, int]:
    def _do():
        return db._db.execute("""
            SELECT
              (SELECT count(*) FROM experiments),
              count(*) FILTER (WHERE status = 'QUEUED'),
              count(*) FILTER (WHERE status = 'NOT_RUNNABLE'),
              count(*) FILTER (WHERE verdict IS NOT NULL),
              count(*) FILTER (WHERE verdict = 'IMPROVED' AND NOT coalesce(provisional, false)
                                AND mode_verdicts IS NOT NULL),
              count(*) FILTER (WHERE verdict = 'NO_EFFECT' AND NOT coalesce(provisional, false)),
              count(*) FILTER (WHERE verdict = 'WORSE' AND NOT coalesce(provisional, false)),
              count(*) FILTER (WHERE verdict = 'INCONCLUSIVE' AND NOT coalesce(provisional, false)),
              count(*) FILTER (WHERE provisional),
              count(*) FILTER (WHERE provisional AND (verdict = 'IMPROVED' OR replication_verdict = 'IMPROVED')),
              count(*) FILTER (WHERE replication_verdict = 'IMPROVED' AND NOT coalesce(provisional, false)
                                AND replication_mode_verdicts IS NOT NULL),
              count(*) FILTER (WHERE status = 'NOT_REPLICATED'),
              count(*) FILTER (WHERE pr_url IS NOT NULL),
              count(*) FILTER (WHERE promoted_at IS NOT NULL OR status = 'PROMOTED'),
              count(*) FILTER (WHERE status = 'REJECTED'),
              count(*) FILTER (WHERE sensitivity = 'ambiguity-sensitive'
                                OR (sensitivity IS NULL AND verdict = 'INCONCLUSIVE' AND mode_verdicts IS NOT NULL
                                    AND json_extract_string(mode_verdicts, '$.conservative')
                                        <> json_extract_string(mode_verdicts, '$.optimistic'))),
              count(*) FILTER (WHERE sensitivity = 'fidelity-bracket-sensitive'),
              count(*) FILTER (WHERE status = 'MONITORING'),
              count(*) FILTER (WHERE forward_confirmed_at IS NOT NULL AND status <> 'REVERTED'),
              count(*) FILTER (WHERE status IN ('REVERSAL_PROPOSED', 'REVERSAL_PR_OPENED')),
              count(*) FILTER (WHERE status = 'REVERTED')
            FROM experiment_lifecycle
        """).fetchone()
    def _no_ops():
        return db._db.execute("""
            SELECT count(*) FILTER (WHERE justification IS NOT NULL),
                   count(*) FILTER (WHERE justification = 'duplicate')
            FROM (SELECT json_extract_string(outcome_detail, '$.justification') AS justification
                  FROM agent_runs WHERE outcome = 'no_op')
        """).fetchone()
    row = tuple(await db.run_async(_do)) + tuple(await db.run_async(_no_ops))
    return {k: int(v or 0) for k, v in zip(OUTCOME_KEYS, row)}
