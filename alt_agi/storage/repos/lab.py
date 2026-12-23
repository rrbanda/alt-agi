"""Strategy Lab storage (spec 0017; SQL lives here only): knowledge, ideas, specs, trials."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

from alt_agi.storage.duckdb_database import DuckDatabase

CLAIM_TTL = timedelta(hours=6)
MAX_ATTEMPTS = 3


def _j(value: Any) -> Any:
    if value is None or isinstance(value, dict | list):
        return value
    return json.loads(value)


_IDEA_COLS = ("idea_id, state, title, idea, research, research_run_id, reported_state, report_run_id, created_by, "
              "producer_run_id, created_at, updated_at")
_SPEC_COLS = ("spec_id, idea_id, digest, spec, status, approved_by, approved_at, producer_run_id, issue_url, "
              "pr_url, commit_sha")
_TRIAL_COLS = ("trial_id, spec_id, step, status, lease_id, claimed_by, claimed_at, attempts, passed, result, "
               "created_at, finished_at")


def _row(cols: str, row: tuple[Any, ...] | None, json_cols: tuple[str, ...]) -> dict[str, Any] | None:
    if row is None:
        return None
    names = [c.strip() for c in cols.split(",")]
    out = dict(zip(names, row, strict=True))
    for c in json_cols:
        out[c] = _j(out[c])
    for k, v in out.items():
        if isinstance(v, datetime):
            out[k] = v.isoformat()
    return out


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
            "SELECT version, catalog, published_by, published_at FROM lab_knowledge "
            "ORDER BY published_at DESC LIMIT 1",
            [],
        )
        if row is None:
            return None
        return {"version": row[0], "catalog": _j(row[1]), "published_by": row[2],
                "published_at": row[3].isoformat() if isinstance(row[3], datetime) else row[3]}

    # ── ideas ───────────────────────────────────────────────────────────────

    async def insert_idea(self, idea_id: str, state: str, title: str, idea: dict[str, Any], by: str,
                          run_id: str | None, at: datetime) -> None:
        await self._exec(
            f"INSERT INTO lab_ideas ({_IDEA_COLS}) VALUES (?, ?, ?, ?, NULL, NULL, NULL, NULL, ?, ?, ?, ?)",
            [idea_id, state, title, json.dumps(idea), by, run_id, at, at],
        )

    async def idea(self, idea_id: str) -> dict[str, Any] | None:
        row = await self._one(f"SELECT {_IDEA_COLS} FROM lab_ideas WHERE idea_id=?", [idea_id])
        return _row(_IDEA_COLS, row, ("idea", "research"))

    async def ideas(self, state: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        where, args = ("WHERE state=?", [state]) if state else ("", [])
        rows = await self._all(
            f"SELECT {_IDEA_COLS} FROM lab_ideas {where} ORDER BY updated_at ASC LIMIT ?", [*args, limit]
        )
        return [r for r in (_row(_IDEA_COLS, x, ("idea", "research")) for x in rows) if r]

    async def update_idea(self, idea_id: str, title: str, idea: dict[str, Any], at: datetime) -> None:
        await self._exec("UPDATE lab_ideas SET title=?, idea=?, updated_at=? WHERE idea_id=?",
                         [title, json.dumps(idea), at, idea_id])

    async def move_idea(self, idea_id: str, old: str, new: str, at: datetime) -> bool:
        """Compare-and-set on the state: False when the stored state is no longer ``old``."""
        db = self._db

        def tx() -> bool:
            row = db._db.execute("SELECT state FROM lab_ideas WHERE idea_id=?", [idea_id]).fetchone()
            if row is None or row[0] != old:
                return False
            db._db.execute("UPDATE lab_ideas SET state=?, updated_at=? WHERE idea_id=?", [new, at, idea_id])
            return True

        return await db.run_async(tx)

    async def set_research(self, idea_id: str, report: dict[str, Any], run_id: str | None, at: datetime) -> None:
        await self._exec("UPDATE lab_ideas SET research=?, research_run_id=?, updated_at=? WHERE idea_id=?",
                         [json.dumps(report), run_id, at, idea_id])

    async def set_reported(self, idea_id: str, state: str, run_id: str | None) -> None:
        await self._exec("UPDATE lab_ideas SET reported_state=?, report_run_id=? WHERE idea_id=?",
                         [state, run_id, idea_id])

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
        marks = ",".join("?" for _ in states)
        rows = await self._all(
            f"SELECT {_IDEA_COLS} FROM lab_ideas WHERE state IN ({marks}) "
            "AND (reported_state IS NULL OR reported_state <> state) ORDER BY updated_at ASC LIMIT ?",
            [*states, limit],
        )
        return [r for r in (_row(_IDEA_COLS, x, ("idea", "research")) for x in rows) if r]

    # ── specs ───────────────────────────────────────────────────────────────

    async def insert_spec(self, spec_id: str, idea_id: str, digest: str, spec: dict[str, Any], by: str,
                          run_id: str | None, at: datetime) -> None:
        await self._exec(
            f"INSERT INTO lab_specs ({_SPEC_COLS}) VALUES (?, ?, ?, ?, 'APPROVED', ?, ?, ?, NULL, NULL, NULL)",
            [spec_id, idea_id, digest, json.dumps(spec), by, at, run_id],
        )

    async def spec(self, spec_id: str) -> dict[str, Any] | None:
        row = await self._one(f"SELECT {_SPEC_COLS} FROM lab_specs WHERE spec_id=?", [spec_id])
        return _row(_SPEC_COLS, row, ("spec",))

    async def spec_for_idea(self, idea_id: str) -> dict[str, Any] | None:
        row = await self._one(f"SELECT {_SPEC_COLS} FROM lab_specs WHERE idea_id=?", [idea_id])
        return _row(_SPEC_COLS, row, ("spec",))

    async def specs(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = await self._all(f"SELECT {_SPEC_COLS} FROM lab_specs ORDER BY approved_at ASC LIMIT ?", [limit])
        return [r for r in (_row(_SPEC_COLS, x, ("spec",)) for x in rows) if r]

    async def approved_count(self) -> int:
        row = await self._one("SELECT count(*) FROM lab_specs", [])
        return int(row[0]) if row else 0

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
                f"INSERT INTO lab_trials ({_TRIAL_COLS}) VALUES (?, ?, ?, 'QUEUED', NULL, NULL, NULL, 0, NULL, NULL,"
                " ?, NULL)",
                [trial_id, spec_id, step, at],
            )
            return True

        return await db.run_async(tx)

    async def trial(self, trial_id: str) -> dict[str, Any] | None:
        row = await self._one(f"SELECT {_TRIAL_COLS} FROM lab_trials WHERE trial_id=?", [trial_id])
        return _row(_TRIAL_COLS, row, ("result",))

    async def trials_for_spec(self, spec_id: str) -> list[dict[str, Any]]:
        rows = await self._all(f"SELECT {_TRIAL_COLS} FROM lab_trials WHERE spec_id=? ORDER BY created_at", [spec_id])
        return [r for r in (_row(_TRIAL_COLS, x, ("result",)) for x in rows) if r]

    async def claim(self, by: str, lease_id: str, now: datetime) -> dict[str, Any] | None:
        """The oldest QUEUED trial, or a CLAIMED one whose lease expired (at most MAX_ATTEMPTS claims)."""
        db = self._db
        expired = now - CLAIM_TTL

        def tx() -> tuple[Any, ...] | None:
            row = db._db.execute(
                f"SELECT {_TRIAL_COLS} FROM lab_trials WHERE attempts < ? AND (status='QUEUED' OR "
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
            return db._db.execute(f"SELECT {_TRIAL_COLS} FROM lab_trials WHERE trial_id=?", [row[0]]).fetchone()

        return _row(_TRIAL_COLS, await db.run_async(tx), ("result",))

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
