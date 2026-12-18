"""Experiment-loop outcome counts — the hook the agent value report reads.

``await experiment_outcome_counts(db)`` (async; runs on the single-writer executor):

* proposed       — experiments ever created (or in the requested window / scope)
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

from collections.abc import Iterable
from datetime import datetime
from typing import Any

from alt_agi.storage.duckdb_database import DuckDatabase

OUTCOME_KEYS = (
    "proposed",
    "queued",
    "not_runnable",
    "evaluated",
    "improved",
    "no_effect",
    "worse",
    "inconclusive",
    "provisional",
    "provisional_improved",
    "promotable",
    "not_replicated",
    "pr_opened",
    "promoted",
    "rejected",
    "ambiguity_sensitive",
    "fidelity_bracket_sensitive",
    "monitoring",
    "forward_confirmed",
    "reversal_proposed",
    "reverted",
    "no_ops",
    "duplicate_no_ops",
)


# The experiment's producing run: the lifecycle copy, else the spec's (legacy rows).
_RUN_ID_SQL = "COALESCE(l.producer_run_id, json_extract_string(e.spec, '$.producer_run_id'))"


def _scope(
    since: datetime | None, agent_only: bool, run_ids: Iterable[str] | None, *, run_col: str, time_col: str
) -> tuple[str, list[Any]]:
    where: list[str] = []
    params: list[Any] = []
    if since is not None:
        where.append(f"{time_col} >= ?")
        params.append(since)
    if agent_only:
        where.append(f"{run_col} LIKE 'agr\\_%' ESCAPE '\\'")
    if run_ids is not None:
        ids = sorted(set(run_ids))
        if not ids:
            where.append("FALSE")
        else:
            where.append(f"{run_col} IN ({', '.join('?' for _ in ids)})")
            params += ids
    return (" WHERE " + " AND ".join(where)) if where else "", params


async def experiment_outcome_counts(
    db: DuckDatabase, *, since: datetime | None = None, agent_only: bool = False, run_ids: Iterable[str] | None = None
) -> dict[str, int]:
    """Outcome counts (see module doc). Unfiltered by default (every experiment ever).

    The agent value report passes ``since`` (its window start; experiments by server
    ``recorded_at``, no-ops by run ``started_at``), ``agent_only=True`` (only experiments
    whose producing run is an alt-agi agent run, ``agr_…``) and, under an environment
    filter, ``run_ids`` (the visible agent runs)."""
    exp_where, exp_params = _scope(since, agent_only, run_ids, run_col=_RUN_ID_SQL, time_col="e.recorded_at")
    run_where, run_params = _scope(since, agent_only, run_ids, run_col="run_id", time_col="started_at")
    # S608: composed from fixed internal SQL fragments; every value is bound.
    scoped = (
        f"(SELECT l.* FROM experiment_lifecycle l JOIN experiments e ON e.experiment_id = l.experiment_id{exp_where})"  # noqa: S608
    )
    filtered = bool(exp_where)
    proposed = (
        # S608: composed from fixed internal SQL fragments; every value is bound.
        (
            f"(SELECT count(*) FROM experiments e LEFT JOIN experiment_lifecycle l "  # noqa: S608
            f"ON l.experiment_id = e.experiment_id{exp_where})"
        )
        if filtered
        else "(SELECT count(*) FROM experiments)"
    )

    def _do():
        # S608: composed from fixed internal SQL fragments; every value is bound.
        return db._db.execute(
            f"""
            SELECT
              {proposed},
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
            FROM {scoped if filtered else "experiment_lifecycle"}
        """,  # noqa: S608
            (exp_params * 2) if filtered else [],
        ).fetchone()

    def _no_ops():
        extra = run_where.replace(" WHERE ", " AND ", 1)
        # S608: composed from fixed internal SQL fragments; every value is bound.
        return db._db.execute(
            f"""
            SELECT count(*) FILTER (WHERE justification IS NOT NULL),
                   count(*) FILTER (WHERE justification = 'duplicate')
            FROM (SELECT json_extract_string(outcome_detail, '$.justification') AS justification
                  FROM agent_runs WHERE outcome = 'no_op'{extra})
        """,  # noqa: S608
            run_params,
        ).fetchone()

    row = tuple(await db.run_async(_do)) + tuple(await db.run_async(_no_ops))
    return {k: int(v or 0) for k, v in zip(OUTCOME_KEYS, row, strict=False)}
