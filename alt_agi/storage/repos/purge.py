"""Data lifecycle purge (retention windows) and the row-count alert check."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any, cast

import duckdb

from alt_agi.storage.duckdb_database import MONITORED_TABLES, DuckDatabase
from alt_agi.storage.repos import common
from alt_agi.storage.repos.common import in_transaction
from alt_agi.storage.repos.isolation import ACTUAL_SOURCE_TYPES

# Kept on the historical logger name (alerting / log searches key on it).
logger = logging.getLogger("alt_agi.storage.duckdb_repositories")


# Agent-learning rows (migration 19), purged with the agent-audit retention window. Table
# names and predicates are fixed internal constants; the cutoff is always bound.
_LEARNING_PREDICATES = {
    "agent_tool_failures": "recorded_at < ?",
    "agent_lesson_deliveries": (
        "delivered_at < ? AND lesson_id IN (SELECT lesson_id FROM agent_lessons WHERE status = 'retired')"
    ),
}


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
        if not days:
            return None  # 0 / None → category disabled
        if days < 0:
            raise ValueError("retention days must be >= 0 (0 disables the category)")
        return common.now_utc() - timedelta(days=days)

    @staticmethod
    def _eligible_predicate(
        categories: dict[str, str],
        cutoffs: dict[str, datetime | None],
        alias: str = "",
        extra: tuple[Any, ...] = (),
    ) -> tuple[str, list[Any]]:
        """OR of the enabled categories; each binds its cutoff, then ``extra`` (the values of
        any placeholders appended to every category predicate)."""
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
            params += [cut, *extra]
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
        keep_params: tuple[Any, ...] = ()
        if protect_actual:
            keep = f" AND source_type NOT IN ({', '.join('?' for _ in ACTUAL_SOURCE_TYPES)})"
            cats = {name: pred + keep for name, pred in cats.items()}
            keep_params = ACTUAL_SOURCE_TYPES

        def _count(pred: str, params: list[Any]) -> int:
            # S608: composed from fixed internal SQL fragments; every value is bound.
            return cast(
                tuple,
                self._db._db.execute(f"SELECT COUNT(*) FROM intelligence WHERE {pred}", params).fetchone(),  # noqa: S608
            )[0]

        def _do():
            counts = {
                name: (_count(cats[name], [cut, *keep_params]) if cut is not None else 0)
                for name, cut in cutoffs.items()
            }
            elig_e, p_e = self._eligible_predicate(cats, cutoffs, "eligible", keep_params)
            elig_r, p_r = self._eligible_predicate(cats, cutoffs, "ref", keep_params)
            # Eligible records still referenced as supersedes_id by a surviving record.
            # S608: composed from fixed internal SQL fragments; every value is bound.
            superseded_ref_count = self._db._db.execute(
                f"""SELECT COUNT(*) FROM intelligence eligible
                    WHERE {elig_e}
                    AND EXISTS (
                      SELECT 1 FROM intelligence ref
                      WHERE ref.supersedes_id = eligible.intelligence_id AND NOT {elig_r}
                    )""",  # noqa: S608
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

            pred, params = self._eligible_predicate(cats, cutoffs, extra=keep_params)
            conn = self._db._db
            # S608: composed from fixed internal SQL fragments; every value is bound.
            in_transaction(conn, lambda: conn.execute(f"DELETE FROM intelligence WHERE {pred}", params))  # noqa: S608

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
        actual = f"source_type IN ({', '.join('?' for _ in ACTUAL_SOURCE_TYPES)})"
        actual_params = list(ACTUAL_SOURCE_TYPES)
        guard = f"NOT {cited}" + (f" AND NOT ({actual})" if protect_actual else "")
        guard_params = actual_params if protect_actual else []

        def _count(sql: str, params: list[Any]) -> int:
            return int(cast(tuple, self._db._db.execute(sql, params).fetchone())[0])

        def _do():
            elig, p = self._eligible_predicate(cats, cutoffs)
            counts = {
                # S608: composed from fixed internal SQL fragments; every value is bound.
                name: (
                    _count(f"SELECT COUNT(*) FROM snapshots WHERE ({cats[name]}) AND {guard}", [cut, *guard_params])  # noqa: S608
                    if cut is not None
                    else 0
                )
                for name, cut in cutoffs.items()
            }
            # S608: composed from fixed internal SQL fragments; every value is bound.
            cited_kept = _count(f"SELECT COUNT(*) FROM snapshots WHERE {elig} AND {cited}", p)  # noqa: S608
            # S608: composed from fixed internal SQL fragments; every value is bound.
            actual_kept = (
                _count(
                    f"SELECT COUNT(*) FROM snapshots WHERE {elig} AND NOT {cited} AND ({actual})",  # noqa: S608
                    [*p, *actual_params],
                )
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

            conn = self._db._db
            # S608: composed from fixed internal SQL fragments; every value is bound.
            delete_sql = f"DELETE FROM snapshots WHERE {elig} AND {guard}"  # noqa: S608
            in_transaction(conn, lambda: conn.execute(delete_sql, [*p, *guard_params]))

            return {
                "dry_run": False,
                "fixture_snapshots_deleted": counts["fixture"],
                "old_operational_snapshots_deleted": counts["old"],
                "total_deleted": total,
                **retained,
                "disabled_categories": [n for n, c in cutoffs.items() if c is None],
            }

        return await self._db.run_async(_do)

    async def purge_agent_learning(self, *, retention_days: int | None = 90, dry_run: bool = True) -> dict[str, Any]:
        """Agent-learning rows older than the agent-audit window: tool failures (lessons keep a
        copy of the failures they cite) and the delivery log of retired lessons (an active
        lesson's evaluation reads its log). Lessons themselves are never purged."""
        cutoff = self._cutoff(retention_days)
        suffix, total = ("eligible", "total_eligible") if dry_run else ("deleted", "total_deleted")
        if cutoff is None:
            counts = dict.fromkeys(_LEARNING_PREDICATES, 0)
            return {"dry_run": dry_run, **{f"{t}_{suffix}": 0 for t in counts}, total: 0, "disabled": True}

        def _do() -> dict[str, int]:
            conn = self._db._db
            found = {
                t: int(cast(tuple, conn.execute(f"SELECT COUNT(*) FROM {t} WHERE {p}", [cutoff]).fetchone())[0])  # noqa: S608
                for t, p in _LEARNING_PREDICATES.items()
            }
            if not dry_run:

                def _delete() -> None:
                    for t, p in _LEARNING_PREDICATES.items():
                        conn.execute(f"DELETE FROM {t} WHERE {p}", [cutoff])  # noqa: S608

                in_transaction(conn, _delete)
            return found

        counts = await self._db.run_async(_do)
        return {"dry_run": dry_run, **{f"{t}_{suffix}": n for t, n in counts.items()}, total: sum(counts.values())}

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
        # S608: composed from fixed internal SQL fragments; every value is bound.
        runs_sub = f"SELECT run_id FROM agent_runs WHERE {runs_pred}"  # noqa: S608
        # S608: composed from fixed internal SQL fragments; every value is bound.
        orphan_pred = (
            f"recorded_at < ? AND run_id NOT IN (SELECT run_id FROM agent_runs) AND run_id NOT IN ({cited_runs})"  # noqa: S608
        )

        def _count(sql: str, params: list[Any]) -> int:
            return int(cast(tuple, self._db._db.execute(sql, params).fetchone())[0])

        def _do():
            if disabled:
                counts = {"agent_runs": 0, "agent_evidence": 0, "extractor_runs": 0}
                breaks = {"producer_run_reference_break_count": 0, "extractor_intelligence_reference_break_count": 0}
            else:
                c2 = [cutoff, cutoff]
                # S608: composed from fixed internal SQL fragments; every value is bound.
                counts = {
                    "agent_runs": _count(f"SELECT COUNT(*) FROM agent_runs WHERE {runs_pred}", c2),  # noqa: S608
                    # S608: composed from fixed internal SQL fragments; every value is bound.
                    "agent_evidence": _count(
                        f"SELECT COUNT(*) FROM agent_evidence WHERE run_id IN ({runs_sub}) OR ({orphan_pred})",  # noqa: S608
                        [*c2, cutoff],
                    ),
                    "extractor_runs": _count("SELECT COUNT(*) FROM extractor_runs WHERE created_at < ?", [cutoff]),
                }
                breaks = {
                    # S608: composed from fixed internal SQL fragments; every value is bound.
                    "producer_run_reference_break_count": _count(
                        f"SELECT COUNT(*) FROM intelligence WHERE producer_run_id IN ({runs_sub})",  # noqa: S608
                        c2,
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
            conn = self._db._db

            def _delete() -> None:
                # Evidence first (it is selected through its run), then the runs.
                # S608: composed from fixed internal SQL fragments; every value is bound.
                conn.execute(
                    f"DELETE FROM agent_evidence WHERE run_id IN ({runs_sub}) OR ({orphan_pred})",  # noqa: S608
                    [*c2, cutoff],
                )
                # S608: composed from fixed internal SQL fragments; every value is bound.
                conn.execute(f"DELETE FROM agent_runs WHERE {runs_pred}", c2)  # noqa: S608
                conn.execute("DELETE FROM extractor_runs WHERE created_at < ?", [cutoff])

            in_transaction(conn, _delete)
            return {
                "dry_run": False,
                **{f"{t}_deleted": n for t, n in counts.items()},
                "total_deleted": total,
                "disabled_categories": [],
            }

        return await self._db.run_async(_do)

    async def row_count_alert_check(self, threshold: int = 100000) -> dict[str, Any]:
        """Check if any table exceeds the alert threshold. Log WARNING if so."""

        def _do():
            counts: dict[str, int] = {}
            for t in MONITORED_TABLES:
                try:
                    # S608: table name from an internal constant list.
                    row = self._db._db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()  # noqa: S608
                except duckdb.CatalogException:
                    continue  # table not created on this schema version
                counts[t] = row[0] if row else 0
            return counts

        counts = await self._db.run_async(_do)
        alerts = {t: c for t, c in counts.items() if c > threshold}
        if alerts:
            for t, c in alerts.items():
                logger.warning(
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
