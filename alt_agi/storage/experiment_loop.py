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

import builtins

import hashlib
import json
import uuid
from datetime import date, datetime, timedelta, UTC
from typing import Any

import duckdb

from alt_agi.analytics.experiment_eval import (
    baseline_changes,
    changed_params,
    restamp_variant,
    split_window,
    trading_days,
    variant_digest,
)
from alt_agi.contracts.experiments import (
    FORWARD_STATUSES,
    POST_PROMOTION_STATUSES,
    effective_fidelity,
    param_fidelity,
)
from alt_agi.market_calendar import ET, next_trading_day, previous_trading_day, session_close_et
from alt_agi.storage.digests import experiment_digest, experiment_result_digest
from alt_agi.storage.duckdb_database import DuckDatabase
from alt_agi.contracts.errors import Conflict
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
        [json.dumps([LEGACY_REASON])],
    )
    # Columns added after the first build of this migration (never deployed): keep files
    # created by that build in step.
    conn.execute("ALTER TABLE experiment_lifecycle ADD COLUMN IF NOT EXISTS provisional BOOLEAN")
    conn.execute("ALTER TABLE experiment_lifecycle ADD COLUMN IF NOT EXISTS provisional_gaps JSON")


def migration_ambiguity_mode_verdicts(conn: duckdb.DuckDBPyConnection) -> None:
    """v1.5: per-ambiguity-mode verdicts ({"conservative", "optimistic"}) of the primary and
    replication results. NULL = the runner posted no modes (provisional). Idempotent."""
    conn.execute("ALTER TABLE experiment_lifecycle ADD COLUMN IF NOT EXISTS mode_verdicts JSON")
    conn.execute("ALTER TABLE experiment_lifecycle ADD COLUMN IF NOT EXISTS replication_mode_verdicts JSON")


_FORWARD_COLUMNS = (
    ("promoted_at", "TIMESTAMPTZ"),  # promotion PR synced merged (forward window starts next session)
    ("sensitivity", "VARCHAR"),  # primary corners disagreed: ambiguity- / fidelity-bracket-sensitive
    ("forward_state", "JSON"),  # old/new values, active forward claim, checked_through, history
    ("forward_verdict", "VARCHAR"),  # latest forward result's combined verdict
    ("forward_mode_verdicts", "JSON"),
    ("forward_result_id", "VARCHAR"),
    ("forward_days", "INTEGER"),
    ("forward_confirmed_at", "TIMESTAMPTZ"),
    ("reversal_pr_url", "VARCHAR"),
    ("reverted_at", "TIMESTAMPTZ"),
)


def migration_forward_confirmation(conn: duckdb.DuckDBPyConnection) -> None:
    """v1.6 corner sensitivity + v1.7 forward confirmation columns. Experiments already
    PROMOTED (merged before v1.7) enter MONITORING with ``promoted_at`` = their decision
    time. Idempotent (ADD COLUMN IF NOT EXISTS; the backfill only touches PROMOTED rows)."""
    for col, typ in _FORWARD_COLUMNS:
        conn.execute(f"ALTER TABLE experiment_lifecycle ADD COLUMN IF NOT EXISTS {col} {typ}")
    rows = conn.execute(
        "SELECT experiment_id, variant, catalog_version, forward_state FROM experiment_lifecycle "
        "WHERE status='PROMOTED'"
    ).fetchall()
    for exp_id, variant, version, fstate in rows:
        # The forward baseline = the catalog ``current`` values the experiment was evaluated
        # against (exactly what set_pr_state captures at a v1.7 merge). Without them a forward
        # run would compare the deployed value with itself (false FORWARD_CONFIRMED).
        cat = ExperimentLoopRepo._catalog_by_version_sync(conn, version)
        fs = initial_forward_state(changed_params(_j(variant)), cat)
        fs.update({k: v for k, v in (_j(fstate) or {}).items() if k not in fs or v})
        conn.execute(
            "UPDATE experiment_lifecycle SET status='MONITORING', forward_state=?, "
            "promoted_at=coalesce(promoted_at, decided_at, updated_at) WHERE experiment_id=?",
            [_dump(fs), exp_id],
        )


def initial_forward_state(overrides: dict[str, Any], catalog: dict[str, Any] | None) -> dict[str, Any]:
    """Forward state at the merge: ``new_values`` = the overrides; ``old_values`` = the
    catalog ``current`` of each overridden parameter — only parameters the catalog actually
    lists (a missing one leaves the baseline unknown; the forward claim then refuses)."""
    params = {p["name"]: p for p in (catalog or {}).get("params") or []}
    return {
        "old_values": {n: params[n].get("current") for n in sorted(overrides) if n in params},
        "new_values": dict(overrides),
        "checked_through": None,
        "attempts": 0,
        "history": [],
        "reversal_prs": [],
    }


def forward_baseline_problem(fstate: dict[str, Any], new_values: dict[str, Any]) -> str | None:
    """None when the forward baseline (old values) covers every promoted parameter."""
    old = fstate.get("old_values")
    if not new_values:
        return "forward baseline unknown: no promoted values recorded"
    if not isinstance(old, dict):
        return "forward baseline unknown: old values were not captured at promotion"
    missing = sorted(set(new_values) - set(old))
    if missing:
        return f"forward baseline unknown: no old value for {missing}"
    return None


# Runner error code for a playbook window with no regime session (backtest/experiment_runner)
NO_REGIME_SESSIONS = "NO_REGIME_SESSIONS"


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


class LifecycleError(Conflict):
    """Invalid transition — message says why. A domain ``Conflict``: uncaught it becomes
    HTTP 409 ``{"detail": str(exc)}`` (alt_agi.api.errors)."""


def _now() -> datetime:
    return datetime.now(UTC)


def last_completed_session(now: datetime) -> date:
    """The latest NYSE trading day whose regular session has closed at ``now``."""
    today = now.astimezone(ET).date()
    close = session_close_et(today)
    if close is not None and now >= close:
        return today
    return previous_trading_day(today)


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
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


_LC_COLS = [
    "status",
    "phase",
    "status_reasons",
    "variant",
    "variant_digest",
    "catalog_version",
    "evaluation_plan",
    "created_by",
    "producer_run_id",
    "claim_id",
    "claimed_by",
    "claimed_at",
    "claim_expires_at",
    "attempts",
    "last_error",
    "verdict",
    "primary_result_id",
    "replication_verdict",
    "replication_result_id",
    "provisional",
    "provisional_gaps",
    "mode_verdicts",
    "replication_mode_verdicts",
    "pr_url",
    "decided_by",
    "decision_reference",
    "decided_at",
    "updated_at",
    *(c for c, _ in _FORWARD_COLUMNS),
]
_JSON_COLS = {
    "status_reasons",
    "variant",
    "evaluation_plan",
    "provisional_gaps",
    "mode_verdicts",
    "replication_mode_verdicts",
    "forward_state",
    "forward_mode_verdicts",
}
# S608: column names from internal constants; values bound.
_SELECT = (
    "SELECT e.experiment_id, e.hypothesis, e.spec, e.created_at, e.recorded_at, "  # noqa: S608
    + ", ".join(f"l.{c}" for c in _LC_COLS)
    + " FROM experiments e LEFT JOIN experiment_lifecycle l USING (experiment_id)"
)


def _row(r: tuple, *, include_claim: bool = False) -> dict[str, Any]:
    d: dict[str, Any] = {
        "experiment_id": r[0],
        "hypothesis": r[1],
        "spec": _j(r[2]) or {},
        "created_at": _iso(r[3]),
        "recorded_at": _iso(r[4]),
    }
    for col, val in zip(_LC_COLS, r[5:]):
        d[col] = _j(val) if col in _JSON_COLS else _iso(val)
    if d["status"] is None:  # no lifecycle row (should not happen post-migration)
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
        # fidelity_ok (v1.6) is fidelity metadata, not a parameter spec: excluded so a catalog
        # published before v1.6 keeps its params digest (no false 409 on re-publish).
        params_digest = _sha(
            {
                "base_preset": catalog["base_preset"],
                "params": [{k: v for k, v in p.items() if k != "fidelity_ok"} for p in catalog["params"]],
            }
        )
        version = catalog["catalog_version"]

        def _do():
            db = self._db._db
            now = _now()
            db.execute("BEGIN")
            try:
                clash = db.execute(
                    "SELECT 1 FROM experiment_catalogs WHERE catalog_version=? AND params_digest<>? LIMIT 1",
                    [version, params_digest],
                ).fetchone()
                if clash:
                    raise ConflictError(
                        version,
                        f"catalog_version {version!r} already published with "
                        "different params/base_preset — a params change needs a "
                        "new catalog_version",
                    )
                exists = db.execute("SELECT 1 FROM experiment_catalogs WHERE catalog_digest=?", [digest]).fetchone()
                if exists:
                    db.execute(
                        "UPDATE experiment_catalogs SET last_published_at=? WHERE catalog_digest=?", [now, digest]
                    )
                else:
                    db.execute(
                        "INSERT INTO experiment_catalogs (catalog_digest, catalog_version, params_digest, "
                        "catalog, published_by, recorded_at, last_published_at) VALUES (?,?,?,?,?,?,?)",
                        [digest, version, params_digest, _dump(catalog), published_by, now, now],
                    )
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
            "FROM experiment_catalogs ORDER BY last_published_at DESC, recorded_at DESC LIMIT 1"
        ).fetchone()
        if r is None:
            return None
        return {
            "catalog": _j(r[0]),
            "catalog_version": r[1],
            "catalog_digest": r[2],
            "published_by": r[3],
            "recorded_at": _iso(r[4]),
            "published_at": _iso(r[5]),
        }

    async def latest_catalog(self) -> dict[str, Any] | None:
        return await self._db.run_async(lambda: self._latest_catalog_sync(self._db._db))

    @staticmethod
    def _catalog_by_version_sync(db, version: str | None) -> dict[str, Any] | None:
        r = db.execute(
            "SELECT catalog FROM experiment_catalogs WHERE catalog_version=? ORDER BY last_published_at DESC LIMIT 1",
            [version],
        ).fetchone()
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
            "WHERE status='QUEUED' AND coalesce(catalog_version, '') <> ?",
            [new_version],
        ).fetchall()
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
                # S608: composed from fixed internal SQL fragments; every value is bound.
                dup = db.execute(
                    "SELECT experiment_id FROM experiment_lifecycle WHERE variant_digest=? "  # noqa: S608
                    f"AND experiment_id<>? AND status NOT IN {RETESTABLE_STATUSES} LIMIT 1",
                    [digest, exp_id],
                ).fetchone()
                if dup:
                    normalized, reasons = None, [f"identical to {dup[0]} under catalog {new_version!r}"]
            if normalized is None:
                db.execute(
                    "UPDATE experiment_lifecycle SET status='NOT_RUNNABLE', status_reasons=?, "
                    "updated_at=? WHERE experiment_id=?",
                    [
                        _dump(
                            [
                                f"catalog changed since proposal (was {old_version!r}, now "
                                f"{new_version!r}): " + "; ".join(reasons) + " — re-propose"
                            ]
                        ),
                        now,
                        exp_id,
                    ],
                )
                continue
            plan["catalog_version"] = new_version
            db.execute(
                "UPDATE experiment_lifecycle SET catalog_version=?, variant=?, variant_digest=?, "
                "evaluation_plan=?, updated_at=? WHERE experiment_id=?",
                [new_version, _dump(normalized), digest, _dump(plan), now, exp_id],
            )

    # ── create / read ────────────────────────────────────────────────────────

    @staticmethod
    def _active_count_sync(db) -> int:
        return db.execute("SELECT count(*) FROM experiment_lifecycle WHERE status IN ('QUEUED','RUNNING')").fetchone()[
            0
        ]

    async def queue_state(self, limit: int) -> dict[str, Any]:
        active = await self._db.run_async(lambda: self._active_count_sync(self._db._db))
        return {"active": active, "max_queued": limit, "full": active >= limit}

    async def create(
        self,
        *,
        spec: dict[str, Any],
        lifecycle: dict[str, Any],
        enforce_agent_limits: bool,
        max_queued: int,
        max_per_run: int,
    ) -> dict[str, Any]:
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
                existing = db.execute(
                    "SELECT content_digest FROM experiments WHERE experiment_id=?", [exp_id]
                ).fetchone()
                if existing:
                    if existing[0] != digest:
                        raise ConflictError(exp_id, f"Experiment {exp_id!r} already exists with different content")
                    st = db.execute(
                        "SELECT status FROM experiment_lifecycle WHERE experiment_id=?", [exp_id]
                    ).fetchone()
                    db.execute("ROLLBACK")
                    return {"result": "exists", "experiment_id": exp_id, "status": st[0] if st else None}
                vd = lifecycle.get("variant_digest")
                if vd:
                    # S608: composed from fixed internal SQL fragments; every value is bound.
                    dup = db.execute(
                        "SELECT experiment_id, status FROM experiment_lifecycle WHERE variant_digest=? "  # noqa: S608
                        f"AND status NOT IN {RETESTABLE_STATUSES} ORDER BY created_at LIMIT 1",
                        [vd],
                    ).fetchone()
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
                                "AND variant_digest IS NOT NULL",
                                [run_id],
                            ).fetchone()[0]
                            if n >= max_per_run:
                                raise RunLimit(n, max_per_run)
                db.execute(
                    "INSERT INTO experiments (experiment_id, hypothesis, spec, created_at, recorded_at, "
                    "content_digest) VALUES (?,?,?,?,?,?)",
                    [
                        exp_id,
                        spec["hypothesis"],
                        _dump(spec),
                        datetime.fromisoformat(str(spec["created_at"]).replace("Z", "+00:00")),
                        now,
                        digest,
                    ],
                )
                cols = [
                    "experiment_id",
                    "status",
                    "phase",
                    "status_reasons",
                    "variant",
                    "variant_digest",
                    "catalog_version",
                    "evaluation_plan",
                    "created_by",
                    "producer_run_id",
                    "attempts",
                    "created_at",
                    "updated_at",
                ]
                vals = [
                    exp_id,
                    lifecycle["status"],
                    lifecycle.get("phase"),
                    _dump(lifecycle.get("status_reasons") or []),
                    _dump(lifecycle.get("variant")),
                    vd,
                    lifecycle.get("catalog_version"),
                    _dump(lifecycle.get("evaluation_plan")),
                    lifecycle.get("created_by"),
                    lifecycle.get("producer_run_id"),
                    0,
                    now,
                    now,
                ]
                # S608: column names from internal constants; values bound.
                db.execute(
                    f"INSERT INTO experiment_lifecycle ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",  # noqa: S608
                    vals,
                )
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

    async def list(
        self, *, statuses: builtins.list[str] | None = None, limit: int = 50, offset: int = 0
    ) -> builtins.list[dict[str, Any]]:
        def _do():
            sql, params = _SELECT, []
            if statuses:
                sql += " WHERE coalesce(l.status, 'NOT_RUNNABLE') IN (" + ",".join("?" * len(statuses)) + ")"
                params += statuses
            sql += " ORDER BY e.recorded_at DESC, e.experiment_id LIMIT ? OFFSET ?"
            return self._db._db.execute(sql, params + [limit, offset]).fetchall()

        return [_row(r) for r in await self._db.run_async(_do)]

    # ── runner ───────────────────────────────────────────────────────────────

    async def claim(
        self,
        *,
        principal: str,
        ttl: timedelta,
        max_attempts: int,
        forward: dict[str, Any] | None = None,
        phases: builtins.list[str] | None = None,
    ) -> dict[str, Any] | None:
        """Expire stale claims, then hand out (1) the oldest-promoted experiment whose FORWARD
        window is due (v1.7, only when ``forward`` config is given), else (2) the oldest
        QUEUED experiment (FIFO by creation). A QUEUED experiment proposed against a catalog
        that is no longer current is set NOT_RUNNABLE instead of being handed out.
        ``phases``: QUEUED phases the runner can run (default primary + replication); others
        stay QUEUED untouched (no attempt used)."""
        queued_phases = list(phases) if phases is not None else ["primary", "replication"]

        def _do():
            db = self._db._db
            now = _now()
            db.execute("BEGIN")
            try:
                self._expire_sync(db, now, max_attempts)
                latest = self._latest_catalog_sync(db)
                claimed = None
                if latest is not None and forward is not None:
                    claimed = self._claim_forward_sync(db, latest, principal, now, ttl, forward)
                if latest is not None and claimed is None and queued_phases:
                    self._restamp_queued_sync(db, latest, now)
                    # S608: only ? placeholders are interpolated.
                    r = db.execute(
                        "SELECT l.experiment_id, l.evaluation_plan, l.variant FROM experiment_lifecycle l "  # noqa: S608
                        "JOIN experiments e USING (experiment_id) WHERE l.status='QUEUED' "
                        "AND coalesce(l.phase, 'primary') IN (" + ",".join("?" * len(queued_phases)) + ") "
                        "ORDER BY e.recorded_at, l.experiment_id LIMIT 1",
                        queued_phases,
                    ).fetchone()
                    if r is not None:
                        plan = _j(r[1]) or {}
                        overrides = changed_params(_j(r[2]))
                        plan["fidelity"] = effective_fidelity(latest["catalog"])  # engine at claim time
                        pf = param_fidelity(latest["catalog"])
                        plan["param_fidelity"] = {n: pf.get(n, False) for n in sorted(overrides)}
                        plan["required_corners"] = latest["catalog"].get("required_corners")
                        claim_id = f"clm_{uuid.uuid4().hex}"
                        db.execute(
                            "UPDATE experiment_lifecycle SET status='RUNNING', claim_id=?, claimed_by=?, "
                            "claimed_at=?, claim_expires_at=?, evaluation_plan=?, updated_at=? "
                            "WHERE experiment_id=?",
                            [claim_id, principal, now, now + ttl, _dump(plan), now, r[0]],
                        )
                        claimed = r[0]
                db.execute("COMMIT")
                return claimed
            except Exception:
                db.execute("ROLLBACK")
                raise

        exp_id = await self._db.run_async(_do)
        return await self.get(exp_id, include_claim=True) if exp_id else None

    # ── v1.7 forward confirmation ────────────────────────────────────────────

    @staticmethod
    def _claim_forward_sync(
        db, latest: dict[str, Any], principal: str, now: datetime, ttl: timedelta, cfg: dict[str, Any]
    ) -> str | None:
        """Claim the first due MONITORING / FORWARD_CONFIRMED experiment (oldest promoted).

        Due: at least ``every_days`` (``confirmed_every_days`` once FORWARD_CONFIRMED) NYSE
        trading days completed since the last checked forward window end (or since the
        promotion). Window = every trading day after the ET date of ``promoted_at`` up to the
        last completed session; split like the plan (in-sample / out-of-sample) so the result
        has the usual shape. Baseline = the old values, variant = the promoted values, run with
        the CURRENT catalog / engine."""
        last = last_completed_session(now)
        rows = db.execute(
            "SELECT experiment_id, status, promoted_at, forward_state, variant, evaluation_plan "
            "FROM experiment_lifecycle WHERE status IN ('MONITORING','FORWARD_CONFIRMED') "
            "AND promoted_at IS NOT NULL AND claim_id IS NULL ORDER BY promoted_at, experiment_id"
        ).fetchall()
        catalog = latest["catalog"]
        params = {p["name"]: p for p in catalog.get("params") or []}
        for exp_id, status, promoted_at, fstate, variant, plan in rows:
            fstate, variant, plan = _j(fstate) or {}, _j(variant) or {}, _j(plan) or {}
            start = next_trading_day(promoted_at.astimezone(ET).date())
            if start > last:
                continue
            every = cfg["confirmed_every_days"] if status == "FORWARD_CONFIRMED" else cfg["every_days"]
            checked = fstate.get("checked_through")
            since = date.fromisoformat(checked) if checked else start - timedelta(days=1)
            new_days = trading_days(since + timedelta(days=1), last)
            if len(new_days) < max(2, int(every)):
                continue
            new_values = dict(fstate.get("new_values") or changed_params(variant))
            playbook = variant.get("playbook") if isinstance(variant.get("playbook"), dict) else None
            problem = forward_baseline_problem(fstate, new_values)
            if problem:
                # Never default the baseline to {}: the current preset already holds the promoted
                # value, so baseline == variant would produce a false FORWARD_CONFIRMED.
                if fstate.get("baseline_unknown") != problem:
                    fstate.update(baseline_unknown=problem, last_error=problem)
                    db.execute(
                        "UPDATE experiment_lifecycle SET forward_state=?, status_reasons=?, updated_at=? "
                        "WHERE experiment_id=?",
                        [
                            _dump(fstate),
                            _dump(
                                [
                                    problem + " — not forward-claimed; record the old values "
                                    "(operator) to resume monitoring"
                                ]
                            ),
                            now,
                            exp_id,
                        ],
                    )
                continue
            missing = sorted(n for n in new_values if n not in params)
            if missing:
                # Cannot run against this catalog: skip this cycle, keep the reason visible.
                fstate.update(
                    checked_through=last.isoformat(),
                    last_error=f"forward window {start}..{last} skipped: {missing} not in catalog "
                    f"{latest['catalog_version']!r}",
                )
                db.execute(
                    "UPDATE experiment_lifecycle SET forward_state=?, updated_at=? WHERE experiment_id=?",
                    [_dump(fstate), now, exp_id],
                )
                continue
            window = split_window(trading_days(start, last), float(plan.get("split_fraction") or 0.7))
            if window is None:
                continue
            thresholds = {
                **(plan.get("thresholds") or {}),
                "min_trades": int(cfg["min_trades"]),
                "min_oos_trades": int(cfg["min_oos_trades"]),
            }
            pf = param_fidelity(catalog)
            fstate["claim"] = {
                "window": {k: v.isoformat() if isinstance(v, date) else v for k, v in window.items()},
                "catalog_version": latest["catalog_version"],
                "engine_ref": catalog.get("engine_ref"),
                "fidelity": effective_fidelity(catalog),
                "param_fidelity": {n: pf.get(n, False) for n in sorted(new_values)},
                "required_corners": catalog.get("required_corners"),
                "thresholds": thresholds,
                "min_days": int(cfg["min_days"]),
                # a playbook's forward run: baseline = production, variant = the playbook
                "baseline_overrides": {} if playbook else dict(fstate.get("old_values") or {}),
                "variant_overrides": {} if playbook else new_values,
                "playbook": playbook,
                "catalog_current": {n: params[n].get("current") for n in sorted(new_values)},
            }
            claim_id = f"clm_{uuid.uuid4().hex}"
            db.execute(
                "UPDATE experiment_lifecycle SET phase='forward', claim_id=?, claimed_by=?, claimed_at=?, "
                "claim_expires_at=?, forward_state=?, updated_at=? WHERE experiment_id=?",
                [claim_id, principal, now, now + ttl, _dump(fstate), now, exp_id],
            )
            return exp_id
        return None

    @staticmethod
    def _forward_fail_sync(db, exp_id: str, error: str, now: datetime, max_attempts: int) -> str:
        """A forward claim failed / expired: the experiment keeps its status; after
        ``max_attempts`` the window is skipped (checked_through = its end) until the next cycle."""
        r = db.execute(
            "SELECT status, forward_state FROM experiment_lifecycle WHERE experiment_id=?", [exp_id]
        ).fetchone()
        fstate = _j(r[1]) or {}
        claim = fstate.pop("claim", None) or {}
        if error.startswith(NO_REGIME_SESSIONS) or f": {NO_REGIME_SESSIONS}" in error[:200]:
            # A regime playbook's forward window held no regime session: nothing to measure
            # yet. Not a failure — mark the window checked, consume no attempt.
            fstate["checked_through"] = (claim.get("window") or {}).get("end") or fstate.get("checked_through")
            fstate["attempts"] = 0
            fstate["last_error"] = None
            fstate["last_note"] = error[:500]
            db.execute(
                "UPDATE experiment_lifecycle SET forward_state=?, claim_id=NULL, claimed_by=NULL, "
                "claimed_at=NULL, claim_expires_at=NULL, updated_at=? WHERE experiment_id=?",
                [_dump(fstate), now, exp_id],
            )
            return r[0]
        attempts = int(fstate.get("attempts") or 0) + 1
        fstate["last_error"] = error[:1000]
        if attempts >= max_attempts:
            fstate["checked_through"] = (claim.get("window") or {}).get("end") or fstate.get("checked_through")
            fstate["attempts"] = 0
            fstate["last_error"] = (
                f"forward attempts exhausted ({attempts}/{max_attempts}), window skipped: " + error[:900]
            )
        else:
            fstate["attempts"] = attempts
        db.execute(
            "UPDATE experiment_lifecycle SET forward_state=?, claim_id=NULL, claimed_by=NULL, "
            "claimed_at=NULL, claim_expires_at=NULL, last_error=?, updated_at=? WHERE experiment_id=?",
            [_dump(fstate), error[:4000], now, exp_id],
        )
        return r[0]

    async def record_forward_result(
        self,
        experiment_id: str,
        *,
        claim_id: str,
        result: dict[str, Any],
        verdict: str,
        mode_verdicts: dict[str, str] | None,
        transition: str | None,
        days: int,
    ) -> dict[str, Any]:
        """Store a forward ExperimentResult and apply the forward verdict rule in one
        transaction. ``transition``: REVERSAL_PROPOSED | FORWARD_CONFIRMED | None (keep)."""
        result_id = result["result_id"]
        digest = experiment_result_digest(experiment_id, result)

        def _do():
            db = self._db._db
            now = _now()
            db.execute("BEGIN")
            try:
                prev = db.execute(
                    "SELECT content_digest FROM experiment_results WHERE result_id=?", [result_id]
                ).fetchone()
                if prev is not None:
                    db.execute("ROLLBACK")
                    if prev[0] == digest:
                        st = db.execute(
                            "SELECT status FROM experiment_lifecycle WHERE experiment_id=?", [experiment_id]
                        ).fetchone()
                        return {"created": False, "status": st[0] if st else None}
                    raise ConflictError(result_id, f"result {result_id!r} already recorded with different content")
                r = db.execute(
                    "SELECT status, claim_id, phase, claim_expires_at, forward_state, forward_confirmed_at "
                    "FROM experiment_lifecycle WHERE experiment_id=?",
                    [experiment_id],
                ).fetchone()
                if r is None or r[0] not in FORWARD_STATUSES or r[2] != "forward" or r[1] != claim_id:
                    raise LifecycleError(
                        "no active forward claim with this claim_id (expired, already reported or never claimed)"
                    )
                if r[3] is not None and r[3] <= now:
                    raise LifecycleError("the claim expired at " + _iso(r[3]) + " — the result is not accepted")
                fstate = _j(r[4]) or {}
                claim = fstate.pop("claim", None) or {}
                db.execute(
                    "INSERT INTO experiment_results (result_id, experiment_id, source_type, result, "
                    "recorded_at, content_digest) VALUES (?,?,?,?,?,?)",
                    [result_id, experiment_id, result["source_type"], _dump(result), now, digest],
                )
                status = transition or r[0]
                fwd = result.get("evaluation", {}).get("forward") or {}
                history = list(fstate.get("history") or [])
                history.append(
                    {
                        "result_id": result_id,
                        "window_end": (claim.get("window") or {}).get("end"),
                        "days": days,
                        "verdict": verdict,
                        "mode_verdicts": mode_verdicts,
                        "actionable": fwd.get("actionable"),
                        "transition": transition,
                        "recorded_at": now.isoformat(),
                    }
                )
                fstate.update(
                    checked_through=(claim.get("window") or {}).get("end"),
                    attempts=0,
                    last_error=None,
                    history=history[-50:],
                )
                sets = (
                    "status=?, forward_state=?, forward_verdict=?, forward_mode_verdicts=?, forward_result_id=?, "
                    "forward_days=?"
                )
                vals: list[Any] = [status, _dump(fstate), verdict, _dump(mode_verdicts), result_id, days]
                if transition == "FORWARD_CONFIRMED" and r[5] is None:
                    sets += ", forward_confirmed_at=?"
                    vals.append(now)
                if transition == "REVERSAL_PROPOSED":
                    sets += ", status_reasons=?"
                    vals.append(
                        _dump(
                            [
                                f"forward verdict WORSE at every corner over {days} trading days after "
                                f"promotion ({result_id}) — revert PR proposed"
                            ]
                        )
                    )
                # S608: column names from internal constants; values bound.
                db.execute(
                    f"UPDATE experiment_lifecycle SET {sets}, claim_id=NULL, claimed_by=NULL, claimed_at=NULL, "  # noqa: S608
                    "claim_expires_at=NULL, last_error=NULL, updated_at=? WHERE experiment_id=?",
                    vals + [now, experiment_id],
                )
                db.execute("COMMIT")
                return {"created": True, "status": status}
            except Exception:
                try:
                    db.execute("ROLLBACK")
                except Exception:
                    pass
                raise

        return await self._db.run_async(_do)

    @staticmethod
    def _expire_sync(db, now: datetime, max_attempts: int) -> None:
        rows = db.execute(
            "SELECT experiment_id, attempts FROM experiment_lifecycle WHERE status='RUNNING' AND claim_expires_at <= ?",
            [now],
        ).fetchall()
        for exp_id, attempts in rows:
            ExperimentLoopRepo._fail_attempt_sync(db, exp_id, int(attempts or 0), "claim expired", now, max_attempts)
        rows = db.execute(
            "SELECT experiment_id FROM experiment_lifecycle WHERE phase='forward' "
            "AND claim_id IS NOT NULL AND status IN ('MONITORING','FORWARD_CONFIRMED') "
            "AND claim_expires_at <= ?",
            [now],
        ).fetchall()
        for (exp_id,) in rows:
            ExperimentLoopRepo._forward_fail_sync(db, exp_id, "forward claim expired", now, max_attempts)

    @staticmethod
    def _fail_attempt_sync(db, exp_id: str, attempts: int, error: str, now: datetime, max_attempts: int) -> str:
        attempts += 1
        status = "FAILED" if attempts >= max_attempts else "QUEUED"
        reasons = [f"attempts exhausted ({attempts}/{max_attempts}): {error[:500]}"] if status == "FAILED" else None
        # S608: composed from fixed internal SQL fragments; every value is bound.
        db.execute(
            "UPDATE experiment_lifecycle SET status=?, attempts=?, last_error=?, claim_id=NULL, "  # noqa: S608
            "claimed_by=NULL, claimed_at=NULL, claim_expires_at=NULL, updated_at=?"
            + (", status_reasons=?" if reasons else "")
            + " WHERE experiment_id=?",
            [status, attempts, error[:4000], now] + ([_dump(reasons)] if reasons else []) + [exp_id],
        )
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

    async def record_failure(self, experiment_id: str, claim_id: str, error: str, max_attempts: int) -> dict[str, Any]:
        def _do():
            db = self._db._db
            db.execute("BEGIN")
            try:
                self._expire_sync(db, _now(), max_attempts)
                r = db.execute(
                    "SELECT status, claim_id, attempts, phase FROM experiment_lifecycle WHERE experiment_id=?",
                    [experiment_id],
                ).fetchone()
                if r is not None and r[3] == "forward" and r[0] in FORWARD_STATUSES and r[1] == claim_id and claim_id:
                    status = self._forward_fail_sync(db, experiment_id, error, _now(), max_attempts)
                    db.execute("COMMIT")
                    return {"experiment_id": experiment_id, "status": status, "phase": "forward"}
                if r is None or r[0] != "RUNNING" or r[1] != claim_id:
                    raise LifecycleError(
                        "no active claim with this claim_id (expired, already reported or never claimed)"
                    )
                status = self._fail_attempt_sync(db, experiment_id, int(r[2] or 0), error, _now(), max_attempts)
                db.execute("COMMIT")
                return {"experiment_id": experiment_id, "status": status, "attempts": int(r[2] or 0) + 1}
            except Exception:
                db.execute("ROLLBACK")
                raise

        return await self._db.run_async(_do)

    async def record_result(
        self,
        experiment_id: str,
        *,
        claim_id: str,
        phase: str,
        result: dict[str, Any],
        verdict: str,
        provisional_gaps: builtins.list[str] | None = None,
        replication_blockers: builtins.list[str] | None = None,
        mode_verdicts: dict[str, str] | None = None,
        plan_pins: dict[str, Any] | None = None,
        sensitivity: str | None = None,
    ) -> dict[str, Any]:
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
        mode_verdicts (v1.5/v1.6): per-corner verdicts stored next to the combined
                     ``verdict`` (``mode_verdicts`` / ``replication_mode_verdicts``).
        sensitivity (primary only): "ambiguity-sensitive" / "fidelity-bracket-sensitive" when
                     the corners disagreed (value-hook counts).
        A retried post of the identical result for a claim already recorded → "exists".
        """
        result_id = result["result_id"]
        digest = experiment_result_digest(experiment_id, result)

        def _do():
            db = self._db._db
            now = _now()
            db.execute("BEGIN")
            try:
                prev = db.execute(
                    "SELECT content_digest, result FROM experiment_results WHERE result_id=?", [result_id]
                ).fetchone()
                if prev is not None:
                    db.execute("ROLLBACK")
                    if prev[0] == digest:
                        st = db.execute(
                            "SELECT status FROM experiment_lifecycle WHERE experiment_id=?", [experiment_id]
                        ).fetchone()
                        return {"created": False, "status": st[0] if st else None}
                    raise ConflictError(result_id, f"result {result_id!r} already recorded with different content")
                r = db.execute(
                    "SELECT status, claim_id, phase, evaluation_plan, claim_expires_at "
                    "FROM experiment_lifecycle WHERE experiment_id=?",
                    [experiment_id],
                ).fetchone()
                if r is None or r[0] != "RUNNING" or r[1] != claim_id:
                    raise LifecycleError(
                        "no active claim with this claim_id (expired, already reported or never claimed)"
                    )
                if r[4] is not None and r[4] <= now:
                    raise LifecycleError(
                        "the claim expired at " + _iso(r[4]) + " — the result is not "
                        "accepted (the experiment is re-queued by attempts)"
                    )
                if (r[2] or "primary") != phase:
                    raise LifecycleError(f"claimed phase is {r[2]!r}, not {phase!r}")
                plan = _j(r[3]) or {}
                db.execute(
                    "INSERT INTO experiment_results (result_id, experiment_id, source_type, result, "
                    "recorded_at, content_digest) VALUES (?,?,?,?,?,?)",
                    [result_id, experiment_id, result["source_type"], _dump(result), now, digest],
                )
                clear = (
                    "claim_id=NULL, claimed_by=NULL, claimed_at=NULL, claim_expires_at=NULL, "
                    "last_error=NULL, updated_at=?"
                )
                if plan_pins and phase == "primary":
                    plan.update(plan_pins)
                    db.execute(
                        "UPDATE experiment_lifecycle SET evaluation_plan=? WHERE experiment_id=?",
                        [_dump(plan), experiment_id],
                    )
                if replication_blockers and phase == "replication":
                    status = "NOT_REPLICATED"
                    sets = "status=?, replication_verdict=?, replication_result_id=?, status_reasons=?"
                    vals = [
                        status,
                        verdict,
                        result_id,
                        _dump(
                            [
                                f"replication not comparable to the primary (verdict {verdict} ignored): "
                                + "; ".join(replication_blockers)
                            ]
                        ),
                    ]
                elif provisional_gaps is not None:
                    status = "EVALUATED"
                    col = "verdict" if phase == "primary" else "replication_verdict"
                    rid = "primary_result_id" if phase == "primary" else "replication_result_id"
                    sets = f"status=?, {col}=?, {rid}=?, provisional=true, provisional_gaps=?, status_reasons=?"
                    vals = [
                        "EVALUATED",
                        verdict,
                        result_id,
                        _dump(provisional_gaps),
                        _dump(
                            [
                                f"provisional {phase} verdict {verdict}: "
                                + "; ".join(provisional_gaps)
                                + " — not replicated, not promotable"
                            ]
                        ),
                    ]
                elif phase == "primary":
                    if verdict != "IMPROVED":
                        status, sets, vals = (
                            "EVALUATED",
                            "status=?, verdict=?, primary_result_id=?, provisional=false",
                            ["EVALUATED", verdict, result_id],
                        )
                    elif plan.get("replication"):
                        status = "QUEUED"
                        sets = "status=?, phase=?, attempts=0, verdict=?, primary_result_id=?, provisional=false"
                        vals = ["QUEUED", "replication", verdict, result_id]
                    else:
                        status = "NOT_REPLICATED"
                        sets = "status=?, verdict=?, primary_result_id=?, status_reasons=?, provisional=false"
                        vals = [
                            "NOT_REPLICATED",
                            verdict,
                            result_id,
                            _dump([plan.get("replication_note") or "no replication window"]),
                        ]
                else:
                    status = "PROMOTABLE" if verdict == "IMPROVED" else "NOT_REPLICATED"
                    sets = "status=?, replication_verdict=?, replication_result_id=?, provisional=false"
                    vals = [status, verdict, result_id]
                    if status == "NOT_REPLICATED":
                        sets += ", status_reasons=?"
                        vals.append(_dump([f"replication verdict {verdict} (primary was IMPROVED)"]))
                sets += ", mode_verdicts=?" if phase == "primary" else ", replication_mode_verdicts=?"
                vals.append(_dump(mode_verdicts))
                if phase == "primary":
                    sets += ", sensitivity=?"
                    vals.append(sensitivity)
                # S608: column names from internal constants; values bound.
                db.execute(
                    f"UPDATE experiment_lifecycle SET {sets}, {clear} WHERE experiment_id=?",  # noqa: S608
                    vals + [now, experiment_id],
                )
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
                r = db.execute(
                    "SELECT status, pr_url, decision_reference, variant, catalog_version, forward_state, "
                    "reversal_pr_url FROM experiment_lifecycle WHERE experiment_id=?",
                    [experiment_id],
                ).fetchone()
                if r is None:
                    raise KeyError(experiment_id)
                cur = {
                    "status": r[0],
                    "pr_url": r[1],
                    "decision_reference": r[2],
                    "variant": _j(r[3]) or {},
                    "catalog_version": r[4],
                    "forward_state": _j(r[5]) or {},
                    "reversal_pr_url": r[6],
                }
                out = fn(db, cur, _now())
                db.execute("COMMIT")
                return out
            except Exception:
                db.execute("ROLLBACK")
                raise

        return await self._db.run_async(_do)

    @staticmethod
    def _url_taken_sync(db, url: str, experiment_id: str, *, own_pr: str | None = None) -> None:
        other = db.execute(
            "SELECT experiment_id FROM experiment_lifecycle WHERE (pr_url=? OR reversal_pr_url=?) "
            "AND experiment_id<>? LIMIT 1",
            [url, url, experiment_id],
        ).fetchone()
        if other:
            raise LifecycleError(f"pr_url is already recorded for experiment {other[0]!r}")
        if own_pr is not None and own_pr == url:
            raise LifecycleError("the revert PR cannot be the promotion PR")

    async def set_pr(self, experiment_id: str, pr_url: str, principal: str) -> dict[str, Any]:
        def fn(db, cur, now):
            if cur["pr_url"] == pr_url and cur["status"] in (
                "PR_OPENED",
                "PROMOTED",
                "REJECTED",
                *POST_PROMOTION_STATUSES,
            ):
                return {"created": False, "status": cur["status"]}
            self._url_taken_sync(db, pr_url, experiment_id)
            if cur["status"] != "PROMOTABLE":
                raise LifecycleError(
                    f"status is {cur['status']}, a PR can only be recorded for PROMOTABLE"
                    + (f" (already {cur['pr_url']})" if cur["pr_url"] else "")
                )
            db.execute(
                "UPDATE experiment_lifecycle SET status='PR_OPENED', pr_url=?, decided_by=?, "
                "updated_at=? WHERE experiment_id=?",
                [pr_url, principal, now, experiment_id],
            )
            return {"created": True, "status": "PR_OPENED"}

        return await self._transition(experiment_id, fn)

    async def set_pr_state(self, experiment_id: str, pr_url: str, state: str, principal: str) -> dict[str, Any]:
        """Promotion PR synced: merged → MONITORING (v1.7: ``promoted_at`` stamped, old / new
        values captured for the forward window); closed unmerged → REJECTED."""

        def fn(db, cur, now):
            if cur["pr_url"] != pr_url:
                raise LifecycleError(f"pr_url does not match the recorded PR {cur['pr_url']!r}")
            if state == "merged" and cur["status"] in ("PROMOTED", *POST_PROMOTION_STATUSES):
                return {"created": False, "status": cur["status"], "promoted": True}
            if state == "closed" and cur["status"] == "REJECTED":
                return {"created": False, "status": "REJECTED", "promoted": False}
            if cur["status"] != "PR_OPENED":
                raise LifecycleError(f"status is {cur['status']}, expected PR_OPENED")
            if state == "closed":
                db.execute(
                    "UPDATE experiment_lifecycle SET status='REJECTED', decided_by=?, decided_at=?, "
                    "decision_reference=?, updated_at=? WHERE experiment_id=?",
                    [principal, now, f"PR closed: {pr_url}", now, experiment_id],
                )
                return {"created": True, "status": "REJECTED", "promoted": False}
            overrides = changed_params(cur["variant"])
            catalog = self._catalog_by_version_sync(db, cur["catalog_version"]) or {}
            fstate = initial_forward_state(overrides, catalog)
            db.execute(
                "UPDATE experiment_lifecycle SET status='MONITORING', promoted_at=?, forward_state=?, "
                "decided_by=?, decided_at=?, decision_reference=?, updated_at=? WHERE experiment_id=?",
                [now, _dump(fstate), principal, now, f"PR merged: {pr_url}", now, experiment_id],
            )
            return {"created": True, "status": "MONITORING", "promoted": True, "promoted_at": now.isoformat()}

        return await self._transition(experiment_id, fn)

    async def set_reversal_pr(self, experiment_id: str, pr_url: str, principal: str) -> dict[str, Any]:
        """REVERSAL_PROPOSED → REVERSAL_PR_OPENED (the promoter opened the revert PR)."""

        def fn(db, cur, now):
            if cur["reversal_pr_url"] == pr_url and cur["status"] in ("REVERSAL_PR_OPENED", "REVERTED"):
                return {"created": False, "status": cur["status"]}
            self._url_taken_sync(db, pr_url, experiment_id, own_pr=cur["pr_url"])
            if cur["status"] != "REVERSAL_PROPOSED":
                raise LifecycleError(
                    f"status is {cur['status']}, a revert PR can only be recorded for "
                    "REVERSAL_PROPOSED" + (f" (already {cur['reversal_pr_url']})" if cur["reversal_pr_url"] else "")
                )
            db.execute(
                "UPDATE experiment_lifecycle SET status='REVERSAL_PR_OPENED', reversal_pr_url=?, "
                "updated_at=? WHERE experiment_id=?",
                [pr_url, now, experiment_id],
            )
            return {"created": True, "status": "REVERSAL_PR_OPENED"}

        return await self._transition(experiment_id, fn)

    async def set_reversal_state(self, experiment_id: str, pr_url: str, state: str, principal: str) -> dict[str, Any]:
        """Revert PR synced: merged → REVERTED; closed unmerged → MONITORING resumes."""

        def fn(db, cur, now):
            fstate = cur["forward_state"]
            closed_before = any(
                p.get("pr_url") == pr_url and p.get("state") == "closed" for p in fstate.get("reversal_prs") or []
            )
            if state == "closed" and closed_before and cur["reversal_pr_url"] != pr_url:
                return {"created": False, "status": cur["status"]}
            if cur["reversal_pr_url"] != pr_url:
                raise LifecycleError(f"pr_url does not match the recorded revert PR {cur['reversal_pr_url']!r}")
            if state == "merged" and cur["status"] == "REVERTED":
                return {"created": False, "status": "REVERTED"}
            if cur["status"] != "REVERSAL_PR_OPENED":
                raise LifecycleError(f"status is {cur['status']}, expected REVERSAL_PR_OPENED")
            prs = list(fstate.get("reversal_prs") or [])
            prs.append({"pr_url": pr_url, "state": state, "synced_at": now.isoformat(), "by": principal})
            fstate["reversal_prs"] = prs
            if state == "merged":
                db.execute(
                    "UPDATE experiment_lifecycle SET status='REVERTED', reverted_at=?, forward_state=?, "
                    "status_reasons=?, updated_at=? WHERE experiment_id=?",
                    [now, _dump(fstate), _dump([f"reverted: revert PR merged ({pr_url})"]), now, experiment_id],
                )
                return {"created": True, "status": "REVERTED"}
            db.execute(
                "UPDATE experiment_lifecycle SET status='MONITORING', reversal_pr_url=NULL, forward_state=?, "
                "status_reasons=?, updated_at=? WHERE experiment_id=?",
                [
                    _dump(fstate),
                    _dump([f"revert PR closed unmerged ({pr_url}) — monitoring resumes"]),
                    now,
                    experiment_id,
                ],
            )
            return {"created": True, "status": "MONITORING"}

        return await self._transition(experiment_id, fn)

    async def admin_reject(self, experiment_id: str, reference: str, principal: str) -> dict[str, Any]:
        def fn(db, cur, now):
            if cur["status"] == "REJECTED" and cur["decision_reference"] == reference:
                return {"created": False, "status": "REJECTED"}
            if cur["status"] in ("RUNNING", *FINAL_STATUSES, *POST_PROMOTION_STATUSES):
                raise LifecycleError(
                    f"status is {cur['status']} — cannot reject"
                    + (
                        " (the change is merged; a revert goes through the forward reversal PR)"
                        if cur["status"] in POST_PROMOTION_STATUSES
                        else ""
                    )
                )
            db.execute(
                "UPDATE experiment_lifecycle SET status='REJECTED', decided_by=?, decided_at=?, "
                "decision_reference=?, updated_at=? WHERE experiment_id=?",
                [principal, now, reference, now, experiment_id],
            )
            return {"created": True, "status": "REJECTED"}

        return await self._transition(experiment_id, fn)

    async def results(self, result_ids: builtins.list[str | None]) -> dict[str, dict[str, Any]]:
        ids = [i for i in result_ids if i]
        if not ids:
            return {}

        def _do():
            # S608: only ? placeholders are interpolated.
            return self._db._db.execute(
                "SELECT result_id, result, recorded_at FROM experiment_results WHERE result_id IN ("  # noqa: S608
                + ",".join("?" * len(ids))
                + ")",
                ids,
            ).fetchall()

        return {r[0]: {**(_j(r[1]) or {}), "recorded_at": _iso(r[2])} for r in await self._db.run_async(_do)}
