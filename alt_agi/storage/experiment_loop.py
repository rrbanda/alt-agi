"""Experiment loop storage — parameter catalogs and experiment lifecycle state.

Tables (migration ``migration_experiment_loop``; registered in duckdb_database.MIGRATIONS):

* ``experiment_catalogs`` — every distinct catalog body the runner published, keyed by
  its server content digest; ``catalog_version`` is the runner's params hash (same
  version + different params → 409). The latest catalog is the row with the greatest
  ``last_published_at`` (an idempotent re-publish of an older body makes it latest again).
* ``experiment_lifecycle`` — server-owned state per experiment (status, phase, stamped
  variant / evaluation plan, claim, attempts, verdicts, PR). The ``experiments`` table
  itself stays immutable (and is referenced by an FK, which DuckDB cannot update
  through), so the mutable state lives here, without FKs or secondary indexes.

Every method runs inside the single-writer executor (``DuckDatabase.run_async``);
multi-step changes are one transaction.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import duckdb

from alt_agi.analytics.experiment_eval import baseline_changes, restamp_variant, variant_digest
from alt_agi.contracts.experiments import effective_fidelity
from alt_agi.storage.digests import experiment_digest, experiment_result_digest
from alt_agi.storage.duckdb_database import DuckDatabase
from alt_agi.storage.duckdb_repositories import ConflictError

ACTIVE_STATUSES = ("QUEUED", "RUNNING")
FINAL_STATUSES = ("PROMOTED", "REJECTED")
# Ended without a verdict (attempts exhausted / catalog-invalidated): an identical variant may
# be proposed again — these do not count for dedupe. (SQL tuple literal, constants only.)
RETESTABLE_STATUSES = "('FAILED', 'NOT_RUNNABLE')"
LEGACY_REASON = "created before the experiment loop (no variant)"

_DDL = """
CREATE TABLE IF NOT EXISTS experiment_catalogs (
    catalog_digest     VARCHAR PRIMARY KEY,
    catalog_version    VARCHAR NOT NULL,
    params_digest      VARCHAR NOT NULL,
    catalog            JSON NOT NULL,
    published_by       VARCHAR,
    recorded_at        TIMESTAMPTZ NOT NULL,
    last_published_at  TIMESTAMPTZ NOT NULL
);
CREATE TABLE IF NOT EXISTS experiment_lifecycle (
    experiment_id         VARCHAR PRIMARY KEY,
    status                VARCHAR NOT NULL,
    phase                 VARCHAR,
    status_reasons        JSON,
    variant               JSON,
    variant_digest        VARCHAR,
    catalog_version       VARCHAR,
    evaluation_plan       JSON,
    created_by            VARCHAR,
    producer_run_id       VARCHAR,
    claim_id              VARCHAR,
    claimed_by            VARCHAR,
    claimed_at            TIMESTAMPTZ,
    claim_expires_at      TIMESTAMPTZ,
    attempts              INTEGER NOT NULL DEFAULT 0,
    last_error            VARCHAR,
    verdict               VARCHAR,
    primary_result_id     VARCHAR,
    replication_verdict   VARCHAR,
    replication_result_id VARCHAR,
    provisional           BOOLEAN,
    provisional_gaps      JSON,
    pr_url                VARCHAR,
    decided_by            VARCHAR,
    decision_reference    VARCHAR,
    decided_at            TIMESTAMPTZ,
    created_at            TIMESTAMPTZ NOT NULL,
    updated_at            TIMESTAMPTZ NOT NULL
)
"""


def migration_experiment_loop(conn: duckdb.DuckDBPyConnection) -> None:
    """Create the catalog + lifecycle tables; experiments that predate the loop get a
    NOT_RUNNABLE lifecycle row. Idempotent (IF NOT EXISTS / NOT IN)."""
    for stmt in _DDL.strip().split(";\n"):
        if stmt.strip():
            conn.execute(stmt)
    conn.execute(
        "INSERT INTO experiment_lifecycle (experiment_id, status, status_reasons, attempts, "
        "created_at, updated_at) "
        "SELECT experiment_id, 'NOT_RUNNABLE', ?, 0, recorded_at, recorded_at FROM experiments "
        "WHERE experiment_id NOT IN (SELECT experiment_id FROM experiment_lifecycle)",
        [json.dumps([LEGACY_REASON])])
    # Columns added after the first build of this migration (never deployed): keep files
    # created by that build in step.
    conn.execute("ALTER TABLE experiment_lifecycle ADD COLUMN IF NOT EXISTS provisional BOOLEAN")
    conn.execute("ALTER TABLE experiment_lifecycle ADD COLUMN IF NOT EXISTS provisional_gaps JSON")


def migration_ambiguity_mode_verdicts(conn: duckdb.DuckDBPyConnection) -> None:
    """v1.5: per-ambiguity-mode verdicts ({"conservative", "optimistic"}) of the primary and
    replication results. NULL = the runner posted no modes (provisional). Idempotent."""
    conn.execute("ALTER TABLE experiment_lifecycle ADD COLUMN IF NOT EXISTS mode_verdicts JSON")
    conn.execute("ALTER TABLE experiment_lifecycle ADD COLUMN IF NOT EXISTS replication_mode_verdicts JSON")


class QueueFull(Exception):
    def __init__(self, active: int, limit: int):
        super().__init__(f"experiment queue full: {active} QUEUED/RUNNING (max {limit})")
        self.active, self.limit = active, limit


class RunLimit(Exception):
    def __init__(self, count: int, limit: int):
        super().__init__(f"this agent run already created {count} runnable experiment(s) (max {limit})")
        self.count, self.limit = count, limit


class CatalogChanged(Exception):
    pass


class LifecycleError(Exception):
    """Invalid transition (→ 409) — message says why."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _j(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _dump(value: Any) -> str | None:
    return None if value is None else json.dumps(value, default=str, sort_keys=True)


def _iso(value: Any) -> Any:
    return value.isoformat() if isinstance(value, datetime) else value


def _sha(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     default=str).encode()).hexdigest()


_LC_COLS = ["status", "phase", "status_reasons", "variant", "variant_digest", "catalog_version",
            "evaluation_plan", "created_by", "producer_run_id", "claim_id", "claimed_by", "claimed_at",
            "claim_expires_at", "attempts", "last_error", "verdict", "primary_result_id",
            "replication_verdict", "replication_result_id", "provisional", "provisional_gaps", "mode_verdicts",
            "replication_mode_verdicts", "pr_url", "decided_by",
            "decision_reference", "decided_at", "updated_at"]
_JSON_COLS = {"status_reasons", "variant", "evaluation_plan", "provisional_gaps", "mode_verdicts",
              "replication_mode_verdicts"}
_SELECT = ("SELECT e.experiment_id, e.hypothesis, e.spec, e.created_at, e.recorded_at, "
           + ", ".join(f"l.{c}" for c in _LC_COLS)
           + " FROM experiments e LEFT JOIN experiment_lifecycle l USING (experiment_id)")


def _row(r: tuple, *, include_claim: bool = False) -> dict[str, Any]:
    d: dict[str, Any] = {"experiment_id": r[0], "hypothesis": r[1], "spec": _j(r[2]) or {},
                         "created_at": _iso(r[3]), "recorded_at": _iso(r[4])}
    for col, val in zip(_LC_COLS, r[5:]):
        d[col] = _j(val) if col in _JSON_COLS else _iso(val)
    if d["status"] is None:                     # no lifecycle row (should not happen post-migration)
        d.update(status="NOT_RUNNABLE", status_reasons=[LEGACY_REASON], attempts=0)
    if not include_claim:
        d.pop("claim_id", None)
    return d


class ExperimentLoopRepo:
    def __init__(self, db: DuckDatabase) -> None:
        self._db = db

    # ── catalog ──────────────────────────────────────────────────────────────

    async def put_catalog(self, catalog: dict[str, Any], published_by: str | None) -> dict[str, Any]:
        digest = _sha(catalog)
        params_digest = _sha({"base_preset": catalog["base_preset"], "params": catalog["params"]})
        version = catalog["catalog_version"]

        def _do():
            db = self._db._db
            now = _now()
            db.execute("BEGIN")
            try:
                clash = db.execute(
                    "SELECT 1 FROM experiment_catalogs WHERE catalog_version=? AND params_digest<>? LIMIT 1",
                    [version, params_digest]).fetchone()
                if clash:
                    raise ConflictError(version, f"catalog_version {version!r} already published with "
                                                 "different params/base_preset — a params change needs a "
                                                 "new catalog_version")
                exists = db.execute("SELECT 1 FROM experiment_catalogs WHERE catalog_digest=?",
                                    [digest]).fetchone()
                if exists:
                    db.execute("UPDATE experiment_catalogs SET last_published_at=? WHERE catalog_digest=?",
                               [now, digest])
                else:
                    db.execute(
                        "INSERT INTO experiment_catalogs (catalog_digest, catalog_version, params_digest, "
                        "catalog, published_by, recorded_at, last_published_at) VALUES (?,?,?,?,?,?,?)",
                        [digest, version, params_digest, _dump(catalog), published_by, now, now])
                self._restamp_queued_sync(db, self._latest_catalog_sync(db), now)
                db.execute("COMMIT")
                return not exists
            except Exception:
                db.execute("ROLLBACK")
                raise

        created = await self._db.run_async(_do)
        return {"created": created, "catalog_version": version, "catalog_digest": digest, "latest": True}

    @staticmethod
    def _latest_catalog_sync(db) -> dict[str, Any] | None:
        r = db.execute(
            "SELECT catalog, catalog_version, catalog_digest, published_by, recorded_at, last_published_at "
            "FROM experiment_catalogs ORDER BY last_published_at DESC, recorded_at DESC LIMIT 1").fetchone()
        if r is None:
            return None
        return {"catalog": _j(r[0]), "catalog_version": r[1], "catalog_digest": r[2],
                "published_by": r[3], "recorded_at": _iso(r[4]), "published_at": _iso(r[5])}

    async def latest_catalog(self) -> dict[str, Any] | None:
        return await self._db.run_async(lambda: self._latest_catalog_sync(self._db._db))

    @staticmethod
    def _catalog_by_version_sync(db, version: str | None) -> dict[str, Any] | None:
        r = db.execute("SELECT catalog FROM experiment_catalogs WHERE catalog_version=? "
                       "ORDER BY last_published_at DESC LIMIT 1", [version]).fetchone()
        return _j(r[0]) if r else None

    async def catalog_by_version(self, version: str) -> dict[str, Any] | None:
        return await self._db.run_async(lambda: self._catalog_by_version_sync(self._db._db, version))

    def _restamp_queued_sync(self, db, latest: dict[str, Any] | None, now: datetime) -> None:
        """QUEUED experiments proposed against another catalog_version: re-stamp the new
        version when every overridden parameter kept its type, bounds and choices
        (``restamp_variant``); otherwise NOT_RUNNABLE with the reason. Wording, caveat and
        fidelity changes never invalidate queued work."""
        if latest is None:
            return
        new_cat, new_version = latest["catalog"], latest["catalog_version"]
        rows = db.execute(
            "SELECT experiment_id, catalog_version, variant, evaluation_plan, phase FROM experiment_lifecycle "
            "WHERE status='QUEUED' AND coalesce(catalog_version, '') <> ?", [new_version]).fetchall()
        for exp_id, old_version, variant, plan, phase in rows:
            variant, plan = _j(variant) or {}, _j(plan) or {}
            old_cat = self._catalog_by_version_sync(db, old_version)
            normalized, reasons = restamp_variant(variant, plan, old_cat, new_cat)
            if normalized is not None and phase == "replication":
                # The replication must re-run the primary's baseline (v1.3 §2).
                changed = baseline_changes(variant, old_cat, new_cat)
                if changed:
                    normalized, reasons = None, [f"baseline changed ({', '.join(changed)})"]
            digest = variant_digest(normalized, new_cat) if normalized else None
            if digest:
                dup = db.execute("SELECT experiment_id FROM experiment_lifecycle WHERE variant_digest=? "
                                 f"AND experiment_id<>? AND status NOT IN {RETESTABLE_STATUSES} LIMIT 1",
                                 [digest, exp_id]).fetchone()
                if dup:
                    normalized, reasons = None, [f"identical to {dup[0]} under catalog {new_version!r}"]
            if normalized is None:
                db.execute("UPDATE experiment_lifecycle SET status='NOT_RUNNABLE', status_reasons=?, "
                           "updated_at=? WHERE experiment_id=?",
                           [_dump([f"catalog changed since proposal (was {old_version!r}, now "
                                   f"{new_version!r}): " + "; ".join(reasons) + " — re-propose"]),
                            now, exp_id])
                continue
            plan["catalog_version"] = new_version
            db.execute("UPDATE experiment_lifecycle SET catalog_version=?, variant=?, variant_digest=?, "
                       "evaluation_plan=?, updated_at=? WHERE experiment_id=?",
                       [new_version, _dump(normalized), digest, _dump(plan), now, exp_id])

    # ── create / read ────────────────────────────────────────────────────────

    @staticmethod
    def _active_count_sync(db) -> int:
        return db.execute("SELECT count(*) FROM experiment_lifecycle WHERE status IN ('QUEUED','RUNNING')"
                          ).fetchone()[0]

    async def queue_state(self, limit: int) -> dict[str, Any]:
        active = await self._db.run_async(lambda: self._active_count_sync(self._db._db))
        return {"active": active, "max_queued": limit, "full": active >= limit}

    async def create(self, *, spec: dict[str, Any], lifecycle: dict[str, Any],
                     enforce_agent_limits: bool, max_queued: int, max_per_run: int) -> dict[str, Any]:
        """Insert spec + lifecycle atomically.

        Returns {"result": "created"|"exists"|"duplicate", "experiment_id", "status"}.
        Raises ConflictError (same id, different content), QueueFull / RunLimit (agent
        limits, runnable proposals only), CatalogChanged (catalog replaced meanwhile).
        """
        exp_id = spec["experiment_id"]
        digest = experiment_digest(spec)

        def _do():
            db = self._db._db
            now = _now()
            db.execute("BEGIN")
            try:
                existing = db.execute("SELECT content_digest FROM experiments WHERE experiment_id=?",
                                      [exp_id]).fetchone()
                if existing:
                    if existing[0] != digest:
                        raise ConflictError(exp_id, f"Experiment {exp_id!r} already exists with different content")
                    st = db.execute("SELECT status FROM experiment_lifecycle WHERE experiment_id=?",
                                    [exp_id]).fetchone()
                    db.execute("ROLLBACK")
                    return {"result": "exists", "experiment_id": exp_id, "status": st[0] if st else None}
                vd = lifecycle.get("variant_digest")
                if vd:
                    dup = db.execute(
                        "SELECT experiment_id, status FROM experiment_lifecycle WHERE variant_digest=? "
                        f"AND status NOT IN {RETESTABLE_STATUSES} ORDER BY created_at LIMIT 1", [vd]).fetchone()
                    if dup:
                        db.execute("ROLLBACK")
                        return {"result": "duplicate", "experiment_id": dup[0], "status": dup[1]}
                if lifecycle["status"] == "QUEUED":
                    latest = self._latest_catalog_sync(db)
                    if latest is None or latest["catalog_version"] != lifecycle["catalog_version"]:
                        raise CatalogChanged("the catalog changed while the proposal was validated — retry")
                    if enforce_agent_limits:
                        active = self._active_count_sync(db)
                        if active >= max_queued:
                            raise QueueFull(active, max_queued)
                        run_id = lifecycle.get("producer_run_id")
                        if run_id:
                            n = db.execute(
                                "SELECT count(*) FROM experiment_lifecycle WHERE producer_run_id=? "
                                "AND variant_digest IS NOT NULL", [run_id]).fetchone()[0]
                            if n >= max_per_run:
                                raise RunLimit(n, max_per_run)
                db.execute(
                    "INSERT INTO experiments (experiment_id, hypothesis, spec, created_at, recorded_at, "
                    "content_digest) VALUES (?,?,?,?,?,?)",
                    [exp_id, spec["hypothesis"], _dump(spec),
                     datetime.fromisoformat(str(spec["created_at"]).replace("Z", "+00:00")), now, digest])
                cols = ["experiment_id", "status", "phase", "status_reasons", "variant", "variant_digest",
                        "catalog_version", "evaluation_plan", "created_by", "producer_run_id", "attempts",
                        "created_at", "updated_at"]
                vals = [exp_id, lifecycle["status"], lifecycle.get("phase"),
                        _dump(lifecycle.get("status_reasons") or []), _dump(lifecycle.get("variant")),
                        vd, lifecycle.get("catalog_version"), _dump(lifecycle.get("evaluation_plan")),
                        lifecycle.get("created_by"), lifecycle.get("producer_run_id"), 0, now, now]
                db.execute(f"INSERT INTO experiment_lifecycle ({','.join(cols)}) "
                           f"VALUES ({','.join('?' * len(cols))})", vals)
                db.execute("COMMIT")
                return {"result": "created", "experiment_id": exp_id, "status": lifecycle["status"]}
            except Exception:
                try:
                    db.execute("ROLLBACK")
                except Exception:
                    pass
                raise

        return await self._db.run_async(_do)

    async def get(self, experiment_id: str, *, include_claim: bool = False) -> dict[str, Any] | None:
        def _do():
            return self._db._db.execute(_SELECT + " WHERE e.experiment_id=?", [experiment_id]).fetchone()
        r = await self._db.run_async(_do)
        return _row(r, include_claim=include_claim) if r else None

    async def list(self, *, statuses: list[str] | None = None, limit: int = 50,
                   offset: int = 0) -> list[dict[str, Any]]:
        def _do():
            sql, params = _SELECT, []
            if statuses:
                sql += (" WHERE coalesce(l.status, 'NOT_RUNNABLE') IN ("
                        + ",".join("?" * len(statuses)) + ")")
                params += statuses
            sql += " ORDER BY e.recorded_at DESC, e.experiment_id LIMIT ? OFFSET ?"
            return self._db._db.execute(sql, params + [limit, offset]).fetchall()
        return [_row(r) for r in await self._db.run_async(_do)]

    # ── runner ───────────────────────────────────────────────────────────────

    async def claim(self, *, principal: str, ttl: timedelta, max_attempts: int) -> dict[str, Any] | None:
        """Expire stale claims, then claim the oldest QUEUED experiment (FIFO by creation).
        A QUEUED experiment proposed against a catalog that is no longer current is set
        NOT_RUNNABLE instead of being handed out."""
        def _do():
            db = self._db._db
            now = _now()
            db.execute("BEGIN")
            try:
                self._expire_sync(db, now, max_attempts)
                latest = self._latest_catalog_sync(db)
                claimed = None
                if latest is not None:
                    self._restamp_queued_sync(db, latest, now)
                    r = db.execute(
                        "SELECT l.experiment_id, l.evaluation_plan FROM experiment_lifecycle l "
                        "JOIN experiments e USING (experiment_id) WHERE l.status='QUEUED' "
                        "ORDER BY e.recorded_at, l.experiment_id LIMIT 1").fetchone()
                    if r is not None:
                        plan = _j(r[1]) or {}
                        plan["fidelity"] = effective_fidelity(latest["catalog"])   # engine at claim time
                        claim_id = f"clm_{uuid.uuid4().hex}"
                        db.execute(
                            "UPDATE experiment_lifecycle SET status='RUNNING', claim_id=?, claimed_by=?, "
                            "claimed_at=?, claim_expires_at=?, evaluation_plan=?, updated_at=? "
                            "WHERE experiment_id=?",
                            [claim_id, principal, now, now + ttl, _dump(plan), now, r[0]])
                        claimed = r[0]
                db.execute("COMMIT")
                return claimed
            except Exception:
                db.execute("ROLLBACK")
                raise

        exp_id = await self._db.run_async(_do)
        return await self.get(exp_id, include_claim=True) if exp_id else None

    @staticmethod
    def _expire_sync(db, now: datetime, max_attempts: int) -> None:
        rows = db.execute("SELECT experiment_id, attempts FROM experiment_lifecycle "
                          "WHERE status='RUNNING' AND claim_expires_at <= ?", [now]).fetchall()
        for exp_id, attempts in rows:
            ExperimentLoopRepo._fail_attempt_sync(db, exp_id, int(attempts or 0), "claim expired", now,
                                                  max_attempts)

    @staticmethod
    def _fail_attempt_sync(db, exp_id: str, attempts: int, error: str, now: datetime,
                           max_attempts: int) -> str:
        attempts += 1
        status = "FAILED" if attempts >= max_attempts else "QUEUED"
        reasons = [f"attempts exhausted ({attempts}/{max_attempts}): {error[:500]}"] if status == "FAILED" else None
        db.execute(
            "UPDATE experiment_lifecycle SET status=?, attempts=?, last_error=?, claim_id=NULL, "
            "claimed_by=NULL, claimed_at=NULL, claim_expires_at=NULL, updated_at=?"
            + (", status_reasons=?" if reasons else "") + " WHERE experiment_id=?",
            [status, attempts, error[:4000], now] + ([_dump(reasons)] if reasons else []) + [exp_id])
        return status

    async def expire_claims(self, max_attempts: int) -> None:
        def _do():
            db = self._db._db
            db.execute("BEGIN")
            try:
                self._expire_sync(db, _now(), max_attempts)
                db.execute("COMMIT")
            except Exception:
                db.execute("ROLLBACK")
                raise
        await self._db.run_async(_do)

    async def record_failure(self, experiment_id: str, claim_id: str, error: str,
                             max_attempts: int) -> dict[str, Any]:
        def _do():
            db = self._db._db
            db.execute("BEGIN")
            try:
                self._expire_sync(db, _now(), max_attempts)
                r = db.execute("SELECT status, claim_id, attempts FROM experiment_lifecycle "
                               "WHERE experiment_id=?", [experiment_id]).fetchone()
                if r is None or r[0] != "RUNNING" or r[1] != claim_id:
                    raise LifecycleError("no active claim with this claim_id (expired, already reported "
                                         "or never claimed)")
                status = self._fail_attempt_sync(db, experiment_id, int(r[2] or 0), error, _now(), max_attempts)
                db.execute("COMMIT")
                return {"experiment_id": experiment_id, "status": status, "attempts": int(r[2] or 0) + 1}
            except Exception:
                db.execute("ROLLBACK")
                raise
        return await self._db.run_async(_do)

    async def record_result(self, experiment_id: str, *, claim_id: str, phase: str,
                            result: dict[str, Any], verdict: str,
                            provisional_gaps: list[str] | None = None,
                            replication_blockers: list[str] | None = None,
                            mode_verdicts: dict[str, str] | None = None,
                            plan_pins: dict[str, Any] | None = None) -> dict[str, Any]:
        """Store the ExperimentResult and advance the lifecycle in one transaction.

        primary:     IMPROVED → QUEUED(replication) (or NOT_REPLICATED without a
                     replication window); otherwise EVALUATED.
        replication: IMPROVED → PROMOTABLE; otherwise NOT_REPLICATED.
        provisional (engine fidelity partial at claim, engine_ref not a clean sha or
                     engine_digest missing,
                     ``provisional_gaps`` not None): verdict stored, status EVALUATED,
                     provisional=true — never replicated, never PROMOTABLE.
        replication_blockers (replication ran another engine_digest / baseline than the
                     primary): NOT_REPLICATED with the reasons, whatever the verdict.
        plan_pins (primary only): primary_engine_digest + baseline_digest (+ primary_engine_ref
                     for provenance) written into the
                     evaluation plan for the replication check.
        mode_verdicts (v1.5): per-ambiguity-mode verdicts stored next to the combined
                     ``verdict`` (``mode_verdicts`` / ``replication_mode_verdicts``).
        A retried post of the identical result for a claim already recorded → "exists".
        """
        result_id = result["result_id"]
        digest = experiment_result_digest(experiment_id, result)

        def _do():
            db = self._db._db
            now = _now()
            db.execute("BEGIN")
            try:
                prev = db.execute("SELECT content_digest, result FROM experiment_results WHERE result_id=?",
                                  [result_id]).fetchone()
                if prev is not None:
                    db.execute("ROLLBACK")
                    if prev[0] == digest:
                        st = db.execute("SELECT status FROM experiment_lifecycle WHERE experiment_id=?",
                                        [experiment_id]).fetchone()
                        return {"created": False, "status": st[0] if st else None}
                    raise ConflictError(result_id, f"result {result_id!r} already recorded with different content")
                r = db.execute("SELECT status, claim_id, phase, evaluation_plan, claim_expires_at "
                               "FROM experiment_lifecycle WHERE experiment_id=?", [experiment_id]).fetchone()
                if r is None or r[0] != "RUNNING" or r[1] != claim_id:
                    raise LifecycleError("no active claim with this claim_id (expired, already reported "
                                         "or never claimed)")
                if r[4] is not None and r[4] <= now:
                    raise LifecycleError("the claim expired at " + _iso(r[4]) + " — the result is not "
                                         "accepted (the experiment is re-queued by attempts)")
                if (r[2] or "primary") != phase:
                    raise LifecycleError(f"claimed phase is {r[2]!r}, not {phase!r}")
                plan = _j(r[3]) or {}
                db.execute(
                    "INSERT INTO experiment_results (result_id, experiment_id, source_type, result, "
                    "recorded_at, content_digest) VALUES (?,?,?,?,?,?)",
                    [result_id, experiment_id, result["source_type"], _dump(result), now, digest])
                clear = ("claim_id=NULL, claimed_by=NULL, claimed_at=NULL, claim_expires_at=NULL, "
                         "last_error=NULL, updated_at=?")
                if plan_pins and phase == "primary":
                    plan.update(plan_pins)
                    db.execute("UPDATE experiment_lifecycle SET evaluation_plan=? WHERE experiment_id=?",
                               [_dump(plan), experiment_id])
                if replication_blockers and phase == "replication":
                    status = "NOT_REPLICATED"
                    sets = "status=?, replication_verdict=?, replication_result_id=?, status_reasons=?"
                    vals = [status, verdict, result_id,
                            _dump([f"replication not comparable to the primary (verdict {verdict} ignored): "
                                   + "; ".join(replication_blockers)])]
                elif provisional_gaps is not None:
                    status = "EVALUATED"
                    col = "verdict" if phase == "primary" else "replication_verdict"
                    rid = "primary_result_id" if phase == "primary" else "replication_result_id"
                    sets = f"status=?, {col}=?, {rid}=?, provisional=true, provisional_gaps=?, status_reasons=?"
                    vals = ["EVALUATED", verdict, result_id, _dump(provisional_gaps),
                            _dump([f"provisional {phase} verdict {verdict}: " + "; ".join(provisional_gaps)
                                   + " — not replicated, not promotable"])]
                elif phase == "primary":
                    if verdict != "IMPROVED":
                        status, sets, vals = "EVALUATED", "status=?, verdict=?, primary_result_id=?, provisional=false", \
                            ["EVALUATED", verdict, result_id]
                    elif plan.get("replication"):
                        status = "QUEUED"
                        sets = "status=?, phase=?, attempts=0, verdict=?, primary_result_id=?, provisional=false"
                        vals = ["QUEUED", "replication", verdict, result_id]
                    else:
                        status = "NOT_REPLICATED"
                        sets = "status=?, verdict=?, primary_result_id=?, status_reasons=?, provisional=false"
                        vals = ["NOT_REPLICATED", verdict, result_id,
                                _dump([plan.get("replication_note") or "no replication window"])]
                else:
                    status = "PROMOTABLE" if verdict == "IMPROVED" else "NOT_REPLICATED"
                    sets = "status=?, replication_verdict=?, replication_result_id=?, provisional=false"
                    vals = [status, verdict, result_id]
                    if status == "NOT_REPLICATED":
                        sets += ", status_reasons=?"
                        vals.append(_dump([f"replication verdict {verdict} (primary was IMPROVED)"]))
                sets += ", mode_verdicts=?" if phase == "primary" else ", replication_mode_verdicts=?"
                vals.append(_dump(mode_verdicts))
                db.execute(f"UPDATE experiment_lifecycle SET {sets}, {clear} WHERE experiment_id=?",
                           vals + [now, experiment_id])
                db.execute("COMMIT")
                return {"created": True, "status": status}
            except Exception:
                try:
                    db.execute("ROLLBACK")
                except Exception:
                    pass
                raise

        return await self._db.run_async(_do)

    # ── promotion ────────────────────────────────────────────────────────────

    async def _transition(self, experiment_id: str, fn) -> dict[str, Any]:
        def _do():
            db = self._db._db
            db.execute("BEGIN")
            try:
                r = db.execute("SELECT status, pr_url, decision_reference FROM experiment_lifecycle "
                               "WHERE experiment_id=?", [experiment_id]).fetchone()
                if r is None:
                    raise KeyError(experiment_id)
                out = fn(db, {"status": r[0], "pr_url": r[1], "decision_reference": r[2]}, _now())
                db.execute("COMMIT")
                return out
            except Exception:
                db.execute("ROLLBACK")
                raise
        return await self._db.run_async(_do)

    async def set_pr(self, experiment_id: str, pr_url: str, principal: str) -> dict[str, Any]:
        def fn(db, cur, now):
            if cur["pr_url"] == pr_url and cur["status"] in ("PR_OPENED", "PROMOTED", "REJECTED"):
                return {"created": False, "status": cur["status"]}
            other = db.execute("SELECT experiment_id FROM experiment_lifecycle WHERE pr_url=? "
                               "AND experiment_id<>? LIMIT 1", [pr_url, experiment_id]).fetchone()
            if other:
                raise LifecycleError(f"pr_url is already recorded for experiment {other[0]!r}")
            if cur["status"] != "PROMOTABLE":
                raise LifecycleError(f"status is {cur['status']}, a PR can only be recorded for PROMOTABLE"
                                     + (f" (already {cur['pr_url']})" if cur["pr_url"] else ""))
            db.execute("UPDATE experiment_lifecycle SET status='PR_OPENED', pr_url=?, decided_by=?, "
                       "updated_at=? WHERE experiment_id=?", [pr_url, principal, now, experiment_id])
            return {"created": True, "status": "PR_OPENED"}
        return await self._transition(experiment_id, fn)

    async def set_pr_state(self, experiment_id: str, pr_url: str, state: str,
                           principal: str) -> dict[str, Any]:
        target = "PROMOTED" if state == "merged" else "REJECTED"

        def fn(db, cur, now):
            if cur["pr_url"] != pr_url:
                raise LifecycleError(f"pr_url does not match the recorded PR {cur['pr_url']!r}")
            if cur["status"] == target:
                return {"created": False, "status": target}
            if cur["status"] != "PR_OPENED":
                raise LifecycleError(f"status is {cur['status']}, expected PR_OPENED")
            db.execute("UPDATE experiment_lifecycle SET status=?, decided_by=?, decided_at=?, "
                       "decision_reference=?, updated_at=? WHERE experiment_id=?",
                       [target, principal, now, f"PR {state}: {pr_url}", now, experiment_id])
            return {"created": True, "status": target}
        return await self._transition(experiment_id, fn)

    async def admin_reject(self, experiment_id: str, reference: str, principal: str) -> dict[str, Any]:
        def fn(db, cur, now):
            if cur["status"] == "REJECTED" and cur["decision_reference"] == reference:
                return {"created": False, "status": "REJECTED"}
            if cur["status"] in ("RUNNING", *FINAL_STATUSES):
                raise LifecycleError(f"status is {cur['status']} — cannot reject")
            db.execute("UPDATE experiment_lifecycle SET status='REJECTED', decided_by=?, decided_at=?, "
                       "decision_reference=?, updated_at=? WHERE experiment_id=?",
                       [principal, now, reference, now, experiment_id])
            return {"created": True, "status": "REJECTED"}
        return await self._transition(experiment_id, fn)

    async def results(self, result_ids: list[str]) -> dict[str, dict[str, Any]]:
        ids = [i for i in result_ids if i]
        if not ids:
            return {}

        def _do():
            return self._db._db.execute(
                "SELECT result_id, result, recorded_at FROM experiment_results WHERE result_id IN ("
                + ",".join("?" * len(ids)) + ")", ids).fetchall()
        return {r[0]: {**(_j(r[1]) or {}), "recorded_at": _iso(r[2])} for r in await self._db.run_async(_do)}
