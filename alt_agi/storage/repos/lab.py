"""Strategy Lab storage (spec 0017; SQL lives here only): knowledge, ideas, specs, trials.

Every statement is a literal; values are always bound parameters.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from alt_agi.storage.duckdb_database import DuckDatabase

CLAIM_TTL = timedelta(hours=6)
MAX_ATTEMPTS = 3

IDEA_FIELDS = (
    "idea_id", "state", "title", "idea", "research", "research_run_id", "reported_state", "report_run_id",
    "created_by", "producer_run_id", "created_at", "updated_at",
)  # fmt: skip
SPEC_FIELDS = (
    "spec_id", "idea_id", "digest", "spec", "status", "approved_by", "approved_at", "producer_run_id", "issue_url",
    "pr_url", "commit_sha",
)  # fmt: skip
TRIAL_FIELDS = (
    "trial_id", "spec_id", "step", "status", "lease_id", "claimed_by", "claimed_at", "attempts", "passed", "result",
    "created_at", "finished_at",
)  # fmt: skip

_SELECT_IDEA = (
    "SELECT idea_id, state, title, idea, research, research_run_id, reported_state, report_run_id, created_by, "
    "producer_run_id, created_at, updated_at FROM lab_ideas"
)
_SELECT_SPEC = (
    "SELECT spec_id, idea_id, digest, spec, status, approved_by, approved_at, producer_run_id, issue_url, pr_url, "
    "commit_sha FROM lab_specs"
)
_SELECT_TRIAL = (
    "SELECT trial_id, spec_id, step, status, lease_id, claimed_by, claimed_at, attempts, passed, result, created_at, "
    "finished_at FROM lab_trials"
)


@dataclass(frozen=True)
class NewIdea:
    idea_id: str
    state: str
    title: str
    idea: dict[str, Any]
    created_by: str
    run_id: str | None
    at: datetime


@dataclass(frozen=True)
class NewSpec:
    spec_id: str
    idea_id: str
    digest: str
    spec: dict[str, Any]
    approved_by: str
    run_id: str | None
    at: datetime


def _j(value: Any) -> Any:
    if value is None or isinstance(value, dict | list):
        return value
    return json.loads(value)


def _row(fields: tuple[str, ...], row: tuple[Any, ...] | None, json_cols: tuple[str, ...]) -> dict[str, Any] | None:
    if row is None:
        return None
    out = dict(zip(fields, row, strict=True))
    for c in json_cols:
        out[c] = _j(out[c])
    for k, v in out.items():
        if isinstance(v, datetime):
            out[k] = v.isoformat()
    return out


def _idea(row: tuple[Any, ...] | None) -> dict[str, Any] | None:
    return _row(IDEA_FIELDS, row, ("idea", "research"))


def _spec(row: tuple[Any, ...] | None) -> dict[str, Any] | None:
    return _row(SPEC_FIELDS, row, ("spec",))


def _trial(row: tuple[Any, ...] | None) -> dict[str, Any] | None:
    return _row(TRIAL_FIELDS, row, ("result",))


def _some(rows: list[dict[str, Any] | None]) -> list[dict[str, Any]]:
    return [r for r in rows if r is not None]


class LabRepo:
    def __init__(self, db: DuckDatabase) -> None:
        self._db = db

    async def _one(self, sql: str, args: list[Any]) -> tuple[Any, ...] | None:
        db = self._db
        return await db.run_async(lambda: db._db.execute(sql, args).fetchone())

    async def _all(self, sql: str, args: list[Any]) -> list[tuple[Any, ...]]:
        db = self._db
        return await db.run_async(lambda: db._db.execute(sql, args).fetchall())

    async def _exec(self, sql: str, args: list[Any]) -> None:
        db = self._db
        await db.run_async(lambda: db._db.execute(sql, args))

    # ── knowledge ───────────────────────────────────────────────────────────

    async def knowledge(self, version: str) -> dict[str, Any] | None:
        row = await self._one("SELECT catalog FROM lab_knowledge WHERE version=?", [version])
        return _j(row[0]) if row else None

    async def put_knowledge(self, version: str, catalog: dict[str, Any], by: str, at: datetime) -> None:
        await self._exec(
            "INSERT INTO lab_knowledge (version, catalog, published_by, published_at) VALUES (?, ?, ?, ?)",
            [version, json.dumps(catalog), by, at],
        )

    async def latest_knowledge(self) -> dict[str, Any] | None:
        row = await self._one(
            "SELECT version, catalog, published_by, published_at FROM lab_knowledge ORDER BY published_at DESC LIMIT 1",
            [],
        )
        if row is None:
            return None
        at = row[3].isoformat() if isinstance(row[3], datetime) else row[3]
        return {"version": row[0], "catalog": _j(row[1]), "published_by": row[2], "published_at": at}

    # ── ideas ───────────────────────────────────────────────────────────────

    async def insert_idea(self, new: NewIdea) -> None:
        await self._exec(
            "INSERT INTO lab_ideas (idea_id, state, title, idea, created_by, producer_run_id, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [new.idea_id, new.state, new.title, json.dumps(new.idea), new.created_by, new.run_id, new.at, new.at],
        )

    async def idea(self, idea_id: str) -> dict[str, Any] | None:
        return _idea(await self._one(_SELECT_IDEA + " WHERE idea_id=?", [idea_id]))

    async def ideas(self, state: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        rows = await self._all(
            _SELECT_IDEA + " WHERE (? IS NULL OR state = ?) ORDER BY updated_at ASC LIMIT ?", [state, state, limit]
        )
        return _some([_idea(r) for r in rows])

    async def update_idea(self, idea_id: str, idea: dict[str, Any], run_id: str | None, at: datetime) -> None:
        """A refined intake; ``producer_run_id`` becomes the latest intake run (None keeps the old one)."""
        await self._exec(
            "UPDATE lab_ideas SET title=?, idea=?, producer_run_id=coalesce(?, producer_run_id), updated_at=? "
            "WHERE idea_id=?",
            [idea["title"], json.dumps(idea), run_id, at, idea_id],
        )

    async def move_idea(self, idea_id: str, old: str, new: str, at: datetime) -> bool:
        """Compare-and-set on the state: False when the stored state is no longer ``old``."""
        db = self._db

        def tx() -> bool:
            row = db._db.execute("SELECT state FROM lab_ideas WHERE idea_id=?", [idea_id]).fetchone()
            if row is None or row[0] != old:
                return False
            db._db.execute(
                "UPDATE lab_ideas SET state=?, reported_state=NULL, updated_at=? WHERE idea_id=?", [new, at, idea_id]
            )
            return True

        return await db.run_async(tx)

    async def move_with_research(
        self, idea_id: str, old: str, report: dict[str, Any], run_id: str | None, at: datetime
    ) -> bool:
        """The research report and FEEDBACK in one transaction (compare-and-set on the state)."""
        db = self._db

        def tx() -> bool:
            db._db.execute("BEGIN TRANSACTION")
            try:
                row = db._db.execute("SELECT state FROM lab_ideas WHERE idea_id=?", [idea_id]).fetchone()
                if row is None or row[0] != old:
                    db._db.execute("ROLLBACK")
                    return False
                db._db.execute(
                    "UPDATE lab_ideas SET state='FEEDBACK', reported_state=NULL, research=?, research_run_id=?, "
                    "updated_at=? WHERE idea_id=?",
                    [json.dumps(report), run_id, at, idea_id],
                )
                db._db.execute("COMMIT")
            except Exception:
                db._db.execute("ROLLBACK")
                raise
            else:
                return True

        return await db.run_async(tx)

    async def approve(self, new: NewSpec, old_state: str, approved_state: str) -> bool:
        """Store the approved spec and move the idea to APPROVED in one transaction (False: state moved on)."""
        db = self._db

        def tx() -> bool:
            db._db.execute("BEGIN TRANSACTION")
            try:
                row = db._db.execute("SELECT state FROM lab_ideas WHERE idea_id=?", [new.idea_id]).fetchone()
                if row is None or row[0] != old_state:
                    db._db.execute("ROLLBACK")
                    return False
                db._db.execute(
                    "INSERT INTO lab_specs (spec_id, idea_id, digest, spec, status, approved_by, approved_at, "
                    "producer_run_id) VALUES (?, ?, ?, ?, 'APPROVED', ?, ?, ?)",
                    [new.spec_id, new.idea_id, new.digest, json.dumps(new.spec), new.approved_by, new.at, new.run_id],
                )
                db._db.execute(
                    "UPDATE lab_ideas SET state=?, reported_state=NULL, updated_at=? WHERE idea_id=?",
                    [approved_state, new.at, new.idea_id],
                )
                db._db.execute("COMMIT")
            except Exception:
                db._db.execute("ROLLBACK")
                raise
            else:
                return True

        return await db.run_async(tx)

    async def set_research(self, idea_id: str, report: dict[str, Any], run_id: str | None, at: datetime) -> None:
        await self._exec(
            "UPDATE lab_ideas SET research=?, research_run_id=?, updated_at=? WHERE idea_id=?",
            [json.dumps(report), run_id, at, idea_id],
        )

    async def set_reported(self, idea_id: str, state: str, run_id: str | None) -> None:
        await self._exec(
            "UPDATE lab_ideas SET reported_state=?, report_run_id=? WHERE idea_id=?", [state, run_id, idea_id]
        )

    async def records_for_run(self, run_id: str) -> list[str]:
        """``lab-idea:`` / ``lab-research:`` / ``lab-report:`` / ``lab-spec:`` refs a run produced."""
        rows = await self._all(
            "SELECT 'lab-idea:' || idea_id FROM lab_ideas WHERE producer_run_id=? "
            "UNION ALL SELECT 'lab-research:' || idea_id FROM lab_ideas WHERE research_run_id=? "
            "UNION ALL SELECT 'lab-report:' || idea_id FROM lab_ideas WHERE report_run_id=? "
            "UNION ALL SELECT 'lab-spec:' || spec_id FROM lab_specs WHERE producer_run_id=?",
            [run_id, run_id, run_id, run_id],
        )
        return [r[0] for r in rows]

    async def unreported(self, states: tuple[str, ...], limit: int = 20) -> list[dict[str, Any]]:
        rows = await self._all(
            _SELECT_IDEA + " WHERE list_contains(?::VARCHAR[], state) "
            "AND (reported_state IS NULL OR reported_state <> state) ORDER BY updated_at ASC LIMIT ?",
            [list(states), limit],
        )
        return _some([_idea(r) for r in rows])

    # ── specs ───────────────────────────────────────────────────────────────

    async def insert_spec(self, new: NewSpec) -> None:
        await self._exec(
            "INSERT INTO lab_specs (spec_id, idea_id, digest, spec, status, approved_by, approved_at, producer_run_id)"
            " VALUES (?, ?, ?, ?, 'APPROVED', ?, ?, ?)",
            [new.spec_id, new.idea_id, new.digest, json.dumps(new.spec), new.approved_by, new.at, new.run_id],
        )

    async def spec(self, spec_id: str) -> dict[str, Any] | None:
        return _spec(await self._one(_SELECT_SPEC + " WHERE spec_id=?", [spec_id]))

    async def spec_for_idea(self, idea_id: str) -> dict[str, Any] | None:
        return _spec(await self._one(_SELECT_SPEC + " WHERE idea_id=?", [idea_id]))

    async def specs(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = await self._all(_SELECT_SPEC + " ORDER BY approved_at ASC LIMIT ?", [limit])
        return _some([_spec(r) for r in rows])

    async def set_issue(self, spec_id: str, issue_url: str) -> None:
        await self._exec("UPDATE lab_specs SET issue_url=? WHERE spec_id=?", [issue_url, spec_id])

    async def set_build(self, spec_id: str, pr_url: str, commit: str) -> None:
        await self._exec("UPDATE lab_specs SET pr_url=?, commit_sha=? WHERE spec_id=?", [pr_url, commit, spec_id])

    # ── trials ──────────────────────────────────────────────────────────────

    async def insert_trial(self, trial_id: str, spec_id: str, step: str, at: datetime) -> bool:
        db = self._db

        def tx() -> bool:
            exists = db._db.execute("SELECT 1 FROM lab_trials WHERE spec_id=? AND step=?", [spec_id, step]).fetchone()
            if exists:
                return False
            db._db.execute(
                "INSERT INTO lab_trials (trial_id, spec_id, step, status, attempts, created_at) "
                "VALUES (?, ?, ?, 'QUEUED', 0, ?)",
                [trial_id, spec_id, step, at],
            )
            return True

        return await db.run_async(tx)

    async def trial(self, trial_id: str) -> dict[str, Any] | None:
        return _trial(await self._one(_SELECT_TRIAL + " WHERE trial_id=?", [trial_id]))

    async def trials_for_spec(self, spec_id: str) -> list[dict[str, Any]]:
        rows = await self._all(_SELECT_TRIAL + " WHERE spec_id=? ORDER BY created_at", [spec_id])
        return _some([_trial(r) for r in rows])

    async def claim(self, by: str, lease_id: str, now: datetime) -> dict[str, Any] | None:
        """The oldest QUEUED trial, or a CLAIMED one whose lease expired (at most MAX_ATTEMPTS claims)."""
        db = self._db
        expired = now - CLAIM_TTL

        def tx() -> tuple[Any, ...] | None:
            row = db._db.execute(
                "SELECT trial_id FROM lab_trials WHERE attempts < ? AND (status='QUEUED' OR "
                "(status='CLAIMED' AND claimed_at < ?)) ORDER BY created_at ASC LIMIT 1",
                [MAX_ATTEMPTS, expired],
            ).fetchone()
            if row is None:
                return None
            db._db.execute(
                "UPDATE lab_trials SET status='CLAIMED', lease_id=?, claimed_by=?, claimed_at=?, attempts=attempts+1 "
                "WHERE trial_id=?",
                [lease_id, by, now, row[0]],
            )
            return db._db.execute(_SELECT_TRIAL + " WHERE trial_id=?", [row[0]]).fetchone()

        return _trial(await db.run_async(tx))

    async def expire_exhausted(self, now: datetime) -> list[dict[str, Any]]:
        """CLAIMED trials whose last lease expired with no claims left: DONE, failed (runner never reported)."""
        db = self._db
        expired = now - CLAIM_TTL
        result = json.dumps({"status": "error", "reason": f"no result after {MAX_ATTEMPTS} claims"})

        def tx() -> list[tuple[Any, ...] | None]:
            rows = db._db.execute(
                "SELECT trial_id FROM lab_trials WHERE status='CLAIMED' AND attempts >= ? AND claimed_at < ?",
                [MAX_ATTEMPTS, expired],
            ).fetchall()
            for (trial_id,) in rows:
                db._db.execute(
                    "UPDATE lab_trials SET status='DONE', passed=false, result=?, finished_at=? WHERE trial_id=?",
                    [result, now, trial_id],
                )
            return [db._db.execute(_SELECT_TRIAL + " WHERE trial_id=?", [r[0]]).fetchone() for r in rows]

        return _some([_trial(r) for r in await db.run_async(tx)])

    async def requeue(self, trial_id: str, lease_id: str) -> bool:
        """A runner error: back to QUEUED under compare-and-set on the lease (attempts stay counted)."""
        db = self._db

        def tx() -> bool:
            row = db._db.execute("SELECT status, lease_id FROM lab_trials WHERE trial_id=?", [trial_id]).fetchone()
            if row is None or row[0] != "CLAIMED" or row[1] != lease_id:
                return False
            db._db.execute("UPDATE lab_trials SET status='QUEUED', lease_id=NULL WHERE trial_id=?", [trial_id])
            return True

        return await db.run_async(tx)

    async def finish(self, trial_id: str, lease_id: str, passed: bool, result: dict[str, Any], at: datetime) -> bool:
        """Compare-and-set on the lease: False when the trial is not CLAIMED under ``lease_id``."""
        db = self._db

        def tx() -> bool:
            row = db._db.execute("SELECT status, lease_id FROM lab_trials WHERE trial_id=?", [trial_id]).fetchone()
            if row is None or row[0] != "CLAIMED" or row[1] != lease_id:
                return False
            db._db.execute(
                "UPDATE lab_trials SET status='DONE', passed=?, result=?, finished_at=? WHERE trial_id=?",
                [passed, json.dumps(result), at, trial_id],
            )
            return True

        return await db.run_async(tx)
