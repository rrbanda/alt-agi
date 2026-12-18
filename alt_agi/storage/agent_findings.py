"""agent_findings — reviewable claims extracted from agent advisory records (migration 10).

The agent tier exists to PROVE that agentic work adds value. Each disagreement,
hypothesis and open question an agent publishes in an AdvisoryAnalysis (incl. the
SESSION_DEBRIEF) becomes one finding that a human reviews:

    open → confirmed | rejected | actioned | duplicate

``actioned`` carries an ``actioned_ref`` (commit, PR, experiment id) — the strongest
evidence of value. Near-identical statements repeated across days are deduplicated
by a normalized-text hash keyed on (kind, strategy_id, skill): a repeat bumps ``occurrences`` / ``last_seen_at``
on the existing finding instead of creating a new one, so a finding the agent keeps
restating counts once in the value metrics. Normalization ignores only case,
whitespace, punctuation and ISO dates — numbers are kept, so "VIX closed at 27.4" and
"VIX closed at 31.0" are different findings.

Open questions carry no evidence (they are plain strings), so they are stored as
findings (``details.ungrounded = true``) but excluded from the headline value totals.

``observation_flag`` is reserved for flagged observations (not auto-extracted).
Findings are the value record and are not purged with the agent-run audit trail.
"""

from __future__ import annotations

import builtins

import hashlib
import json
import re
from datetime import datetime, UTC
from typing import Any

import duckdb

from alt_agi.storage.duckdb_database import DuckDatabase

KINDS = ("disagreement", "hypothesis", "open_question", "observation_flag", "defect")
# ``escalated``: filed as a GitHub issue (automatic escalation, migration 13); the issue's
# closure later moves it to confirmed (closed as completed) or rejected (not planned /
# duplicate) — see ``apply_issue_state``.
STATUSES = ("open", "confirmed", "rejected", "actioned", "duplicate", "escalated")
VERDICTS = ("confirmed", "rejected", "actioned", "duplicate")
SEVERITIES = ("blocker", "high", "medium", "low")

_COLS = (
    "finding_id",
    "run_id",
    "intelligence_id",
    "kind",
    "statement",
    "statement_hash",
    "grounded_in",
    "status",
    "reviewer",
    "review_note",
    "actioned_ref",
    "created_at",
    "reviewed_at",
    "occurrences",
    "last_seen_at",
    "last_run_id",
    "last_intelligence_id",
    "skill",
    "session_date",
    "strategy_id",
    "details",
    "environment",
)
_JSON_COLS = ("grounded_in", "details")
_TS_COLS = ("created_at", "reviewed_at", "last_seen_at")


def _create_table(conn: duckdb.DuckDBPyConnection, name: str) -> None:
    conn.execute(f"""
        CREATE TABLE IF NOT EXISTS {name} (
            finding_id           VARCHAR PRIMARY KEY,
            run_id               VARCHAR NOT NULL,
            intelligence_id      VARCHAR NOT NULL,
            kind                 VARCHAR NOT NULL,
            statement            VARCHAR NOT NULL,
            statement_hash       VARCHAR NOT NULL,
            grounded_in          JSON,
            status               VARCHAR NOT NULL DEFAULT 'open',
            reviewer             VARCHAR,
            review_note          VARCHAR,
            actioned_ref         VARCHAR,
            created_at           TIMESTAMPTZ NOT NULL,
            reviewed_at          TIMESTAMPTZ,
            occurrences          INTEGER NOT NULL DEFAULT 1,
            last_seen_at         TIMESTAMPTZ NOT NULL,
            last_run_id          VARCHAR,
            last_intelligence_id VARCHAR,
            skill                VARCHAR,
            session_date         VARCHAR,
            strategy_id          VARCHAR,
            details              JSON,
            environment          VARCHAR
        )
    """)


def _create_indexes(conn: duckdb.DuckDBPyConnection) -> None:
    conn.execute(_KEY_INDEX)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_agent_findings_status ON agent_findings (status, created_at)")


def migration_10_agent_findings(conn: duckdb.DuckDBPyConnection) -> None:
    _create_table(conn, "agent_findings")
    _create_indexes(conn)


_KEY_INDEX = (
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_findings_key "
    "ON agent_findings (kind, strategy_id, skill, statement_hash)"
)


def migration_12_rebuild_agent_findings(conn: duckdb.DuckDBPyConnection) -> None:
    """Bring agent_findings from any earlier build of migration 10 to the current shape.

    DuckDB refuses CREATE INDEX on a table with outstanding UPDATEs in the same
    transaction ("Cannot create index with outstanding updates"), which broke the old
    in-place approach on files whose findings had NULL strategy_id / skill. The table is
    rebuilt instead: a new table with the current DDL is filled by INSERT … SELECT
    (strategy_id / skill NULL → '' — the values the finding ids were minted with;
    environment NULL → the producing run's args.environment, else 'paper'), the old
    table (and its indexes, e.g. the legacy unique (kind, statement_hash)) is dropped,
    the new one renamed, and the indexes created. Ids, hashes and review state are kept.
    Idempotent: on a current-shape table it only backfills NULL environments.
    """
    old_cols = {r[0] for r in conn.execute("DESCRIBE agent_findings").fetchall()}

    def col(name: str, fallback: str = "NULL") -> str:
        return f"f.{name}" if name in old_cols else fallback

    run_env = "NULLIF(json_extract_string(r.args, '$.environment'), '')"
    exprs = {c: col(c) for c in _COLS}
    exprs["skill"] = f"COALESCE({col('skill')}, '')"
    exprs["strategy_id"] = f"COALESCE({col('strategy_id')}, '')"
    exprs["environment"] = f"COALESCE({col('environment')}, {run_env}, 'paper')"
    exprs["status"] = f"COALESCE({col('status')}, 'open')"
    exprs["occurrences"] = f"COALESCE({col('occurrences')}, 1)"
    conn.execute("DROP TABLE IF EXISTS agent_findings__rebuild")
    _create_table(conn, "agent_findings__rebuild")
    # S608: column names from internal constants; values bound.
    conn.execute(
        f"INSERT INTO agent_findings__rebuild ({', '.join(_COLS)}) "  # noqa: S608
        f"SELECT {', '.join(exprs[c] for c in _COLS)} FROM agent_findings f "
        "LEFT JOIN agent_runs r ON r.run_id = f.run_id"
    )
    conn.execute("DROP TABLE agent_findings")
    conn.execute("ALTER TABLE agent_findings__rebuild RENAME TO agent_findings")
    _create_indexes(conn)


def migration_13_agent_finding_issues(conn: duckdb.DuckDBPyConnection) -> None:
    """agent_finding_issues — the GitHub issue filed for an escalated finding (one per
    finding) and its last synced state. A separate table, not new agent_findings
    columns: DuckDB refuses ALTER TABLE ADD COLUMN on a table with indexes."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS agent_finding_issues (
            finding_id        VARCHAR PRIMARY KEY,
            issue_url         VARCHAR NOT NULL,
            issue_number      INTEGER NOT NULL,
            filed_by          VARCHAR NOT NULL,
            filed_at          TIMESTAMPTZ NOT NULL,
            state             VARCHAR NOT NULL DEFAULT 'open',
            state_reason      VARCHAR,
            state_updated_at  TIMESTAMPTZ,
            state_updated_by  VARCHAR
        )
    """)


_ISSUE_COLS = (
    "finding_id",
    "issue_url",
    "issue_number",
    "filed_by",
    "filed_at",
    "state",
    "state_reason",
    "state_updated_at",
    "state_updated_by",
)

# GitHub issue closure → finding status (automatic confirmation for value scoring).
# Only "closed as completed" confirms a defect; not planned / duplicate reject it.
ISSUE_CLOSED_STATUS = {"completed": "confirmed", "not_planned": "rejected", "duplicate": "rejected"}


_ISO_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_NON_WORD = re.compile(r"[^a-z0-9#%.\s]+")
_STRAY_DOT = re.compile(r"(?<!\d)\.|\.(?!\d)")
_SPACE = re.compile(r"\s+")


def normalize_statement(text: str) -> str:
    """Lowercase, ISO dates → ``#date``, punctuation dropped (decimal points and ``%``
    inside numbers kept), whitespace collapsed. Numbers are NOT normalized:

    "VIX closed at 27.4 on 2026-12-15." and "vix closed at 27.4 on 2026-12-16" are the same
    finding; "VIX closed at 31.0" is a different one.
    """
    t = _ISO_DATE.sub("#date", (text or "").lower())
    t = _NON_WORD.sub(" ", t)
    t = _STRAY_DOT.sub(" ", t)
    return _SPACE.sub(" ", t).strip()


def statement_hash(text: str) -> str:
    return hashlib.sha256(normalize_statement(text).encode()).hexdigest()


def finding_id_for(kind: str, digest: str, strategy_id: str | None = "", skill: str | None = "") -> str:
    key = f"{kind}|{strategy_id or ''}|{skill or ''}|{digest}"
    return "fnd_" + hashlib.sha256(key.encode()).hexdigest()[:20]


def extract_findings(typed_output: dict[str, Any]) -> list[dict[str, Any]]:
    """Disagreements, hypotheses, PIPELINE_AUDIT defects and open questions of an
    AdvisoryAnalysis typed output. SESSION_DEBRIEF ``trade_explanations`` (account data)
    are deliberately never extracted: findings feed the auto-escalated issues."""
    out: list[dict[str, Any]] = []
    for d in typed_output.get("disagreements") or []:
        if isinstance(d, dict) and d.get("statement"):
            out.append(
                {
                    "kind": "disagreement",
                    "statement": d["statement"],
                    "grounded_in": list(d.get("grounded_in") or []),
                    "details": {},
                }
            )
    for h in typed_output.get("hypotheses") or []:
        if isinstance(h, dict) and h.get("statement"):
            out.append(
                {
                    "kind": "hypothesis",
                    "statement": h["statement"],
                    "grounded_in": list(h.get("grounded_in") or []),
                    "details": {k: h[k] for k in ("test_plan", "experiment_id") if h.get(k)},
                }
            )
    for d in typed_output.get("defects") or []:
        if isinstance(d, dict) and d.get("statement"):
            out.append(
                {
                    "kind": "defect",
                    "statement": d["statement"],
                    "grounded_in": list(d.get("grounded_in") or []),
                    "details": {
                        k: d.get(k)
                        for k in ("severity", "record_ids", "check", "expected", "observed", "fix_area")
                        if d.get(k)
                    },
                }
            )
    for q in typed_output.get("open_questions") or []:
        if isinstance(q, str) and q.strip():
            out.append({"kind": "open_question", "statement": q, "grounded_in": [], "details": {"ungrounded": True}})
    return out


def _atomic(db: duckdb.DuckDBPyConnection, fn):
    """Run ``fn(db)`` in one explicit transaction (called inside the single-writer
    executor, so no other statement interleaves); ROLLBACK on any error."""
    db.execute("BEGIN")
    try:
        out = fn(db)
        db.execute("COMMIT")
        return out
    except Exception:
        try:
            db.execute("ROLLBACK")
        except Exception:
            pass
        raise


def _now() -> datetime:
    return datetime.now(UTC)


def _row(row: tuple) -> dict[str, Any]:
    out = dict(zip(_COLS, row))
    for col in _JSON_COLS:
        if isinstance(out.get(col), str):
            try:
                out[col] = json.loads(out[col])
            except ValueError:
                pass
    for col in _TS_COLS:
        if isinstance(out.get(col), datetime):
            out[col] = out[col].astimezone(UTC).isoformat()
    return out


class AgentFindingsRepo:
    def __init__(self, db: DuckDatabase) -> None:
        self._db = db

    async def record_from_advisory(
        self,
        *,
        intelligence_id: str,
        run_id: str,
        typed_output: dict[str, Any],
        skill: str | None,
        session_date: str | None,
        strategy_id: str | None,
        environment: str | None = None,
        item_environments: list[str | None] | None = None,
    ) -> dict[str, int]:
        """Insert new findings / count repeats. Returns {"created": n, "repeated": m}.

        ``item_environments`` (aligned with ``extract_findings(typed_output)``): a per-finding
        environment (``evidence.claim_environments``); default = ``environment`` for all."""
        items = extract_findings(typed_output)
        if item_environments is not None and len(item_environments) == len(items):
            items = [{**it, "environment": env} for it, env in zip(items, item_environments)]
        else:
            items = [{**it, "environment": environment} for it in items]

        def _do() -> dict[str, int]:
            db = self._db._db
            now = _now()
            created = repeated = 0
            seen: set[str] = set()
            for item in items:
                digest = statement_hash(item["statement"])
                fid = finding_id_for(item["kind"], digest, strategy_id, skill)
                if fid in seen:  # the same claim twice in one record counts once
                    continue
                seen.add(fid)
                existing = db.execute(
                    "SELECT last_intelligence_id FROM agent_findings WHERE finding_id=?", [fid]
                ).fetchone()
                if existing is None:
                    db.execute(
                        "INSERT INTO agent_findings (finding_id, run_id, intelligence_id, kind, statement, "
                        "statement_hash, grounded_in, status, created_at, occurrences, last_seen_at, "
                        "last_run_id, last_intelligence_id, skill, session_date, strategy_id, details, "
                        "environment) VALUES (?,?,?,?,?,?,?,'open',?,1,?,?,?,?,?,?,?,?)",
                        [
                            fid,
                            run_id,
                            intelligence_id,
                            item["kind"],
                            item["statement"][:2000],
                            digest,
                            json.dumps(item["grounded_in"]),
                            now,
                            now,
                            run_id,
                            intelligence_id,
                            skill or "",
                            session_date,
                            strategy_id or "",
                            json.dumps(item["details"]),
                            item["environment"],
                        ],
                    )
                    created += 1
                elif existing[0] != intelligence_id:
                    db.execute(
                        "UPDATE agent_findings SET occurrences = occurrences + 1, last_seen_at=?, "
                        "last_run_id=?, last_intelligence_id=? WHERE finding_id=?",
                        [now, run_id, intelligence_id, fid],
                    )
                    repeated += 1
            return {"created": created, "repeated": repeated}

        return await self._db.run_async(_do)

    async def get(self, finding_id: str) -> dict[str, Any] | None:
        def _do():
            # S608: column names from internal constants; values bound.
            return self._db._db.execute(
                f"SELECT {', '.join(_COLS)} FROM agent_findings WHERE finding_id=?",  # noqa: S608
                [finding_id],
            ).fetchone()

        row = await self._db.run_async(_do)
        return _row(row) if row else None

    async def list(
        self,
        *,
        status: str | None = None,
        kind: str | None = None,
        since: datetime | None = None,
        limit: int = 100,
        environments: set[str] | frozenset[str] | None = None,
        environment: str | None = None,
    ) -> builtins.list[dict[str, Any]]:
        """``environments`` (a token's allowed list): only findings from those account
        environments or ``public``; ``environment``: one environment exactly."""
        where: list[str] = []
        params: list[Any] = []
        if environments is not None:
            allowed = sorted(set(environments) | {"public"})
            where.append(f"environment IN ({', '.join('?' for _ in allowed)})")
            params += allowed
        if environment:
            where.append("environment=?")
            params.append(environment)
        if status:
            where.append("status=?")
            params.append(status)
        if kind:
            where.append("kind=?")
            params.append(kind)
        if since is not None:
            where.append("last_seen_at >= ?")
            params.append(since)
        clause = f"WHERE {' AND '.join(where)}" if where else ""
        params.append(limit)

        def _do():
            # S608: column names from internal constants; values bound.
            return self._db._db.execute(
                f"SELECT {', '.join(_COLS)} FROM agent_findings {clause} ORDER BY created_at DESC LIMIT ?",  # noqa: S608
                params,
            ).fetchall()

        return [_row(r) for r in await self._db.run_async(_do)]

    async def review(
        self, finding_id: str, *, verdict: str, note: str, reviewer: str, actioned_ref: str | None
    ) -> dict[str, Any] | None:
        if verdict not in VERDICTS:
            raise ValueError(f"verdict must be one of {VERDICTS}")

        def _do():
            db = self._db._db
            if db.execute("SELECT 1 FROM agent_findings WHERE finding_id=?", [finding_id]).fetchone() is None:
                return False
            db.execute(
                "UPDATE agent_findings SET status=?, review_note=?, reviewer=?, actioned_ref=?, "
                "reviewed_at=? WHERE finding_id=?",
                [verdict, note, reviewer, actioned_ref, _now(), finding_id],
            )
            return True

        if not await self._db.run_async(_do):
            return None
        return await self.get(finding_id)

    async def status_counts(self) -> dict[str, int]:
        def _do():
            return self._db._db.execute("SELECT status, COUNT(*) FROM agent_findings GROUP BY status").fetchall()

        counts = dict.fromkeys(STATUSES, 0)
        counts.update({s: int(n) for s, n in await self._db.run_async(_do)})
        return counts

    async def oldest_open_created_at(self) -> datetime | None:
        def _do():
            return self._db._db.execute("SELECT MIN(created_at) FROM agent_findings WHERE status='open'").fetchone()

        row = await self._db.run_async(_do)
        return row[0] if row and row[0] is not None else None

    # ── automatic escalation (GitHub issues filed by the issue-filer principal) ──

    async def escalation_candidates(
        self,
        severities: tuple[str, ...],
        *,
        environments: set[str] | frozenset[str] | None = None,
        escalate_environments: set[str] | frozenset[str] | None = None,
        limit: int | None = None,
    ) -> builtins.list[dict[str, Any]]:
        """Open ``defect`` findings of the given severities from a VERIFIED run (the first
        or the latest occurrence) with no issue filed yet. Findings are already unique per
        dedupe key (kind, strategy, skill, normalized statement), so a restated defect is
        the same finding and is never escalated twice. ``escalate_environments``: only
        findings of these record environments are eligible (config; the tracker may be public).
        ``environments``: the caller token's allowed list. Ordered by severity (blocker
        first) then age (oldest first); the daily / per-record caps are applied on top by
        ``agent_tier.escalation.select_escalations``."""
        if not severities or (escalate_environments is not None and not escalate_environments):
            return []
        where = [
            "f.kind='defect'",
            "f.status='open'",
            "i.finding_id IS NULL",
            "(COALESCE(r1.verified, FALSE) OR COALESCE(r2.verified, FALSE))",
            f"json_extract_string(f.details, '$.severity') IN ({', '.join('?' for _ in severities)})",
        ]
        params: list[Any] = list(severities)
        if escalate_environments is not None:
            allowed_esc = sorted(escalate_environments)
            where.append(f"f.environment IN ({', '.join('?' for _ in allowed_esc)})")
            params += allowed_esc
        if environments is not None:
            allowed = sorted(set(environments) | {"public"})
            where.append(f"f.environment IN ({', '.join('?' for _ in allowed)})")
            params += allowed
        rank = " ".join(f"WHEN '{s}' THEN {i}" for i, s in enumerate(SEVERITIES))
        order = (
            f"CASE json_extract_string(f.details, '$.severity') {rank} ELSE {len(SEVERITIES)} END, "
            "f.created_at, f.finding_id"
        )
        lim = ""
        if limit is not None:
            lim = " LIMIT ?"
            params.append(limit)
        cols = ", ".join(f"f.{c}" for c in _COLS)

        def _do():
            # S608: column names from internal constants; values bound.
            return self._db._db.execute(
                f"SELECT {cols} FROM agent_findings f "  # noqa: S608
                "LEFT JOIN agent_finding_issues i ON i.finding_id = f.finding_id "
                "LEFT JOIN agent_runs r1 ON r1.run_id = f.run_id "
                "LEFT JOIN agent_runs r2 ON r2.run_id = f.last_run_id "
                f"WHERE {' AND '.join(where)} ORDER BY {order}{lim}",
                params,
            ).fetchall()

        return [_row(r) for r in await self._db.run_async(_do)]

    async def issues_filed_between(self, start: datetime, end: datetime) -> builtins.list[dict[str, Any]]:
        """Findings (with their details) whose issue was recorded in [start, end) — the
        escalations already spent against today's cap."""
        cols = ", ".join(f"f.{c}" for c in _COLS)

        def _do():
            # S608: column names from internal constants; values bound.
            return self._db._db.execute(
                f"SELECT {cols} FROM agent_finding_issues i JOIN agent_findings f ON f.finding_id = i.finding_id "  # noqa: S608
                "WHERE i.filed_at >= ? AND i.filed_at < ? ORDER BY i.filed_at",
                [start, end],
            ).fetchall()

        return [_row(r) for r in await self._db.run_async(_do)]

    async def get_issue(self, finding_id: str) -> dict[str, Any] | None:
        def _do():
            # S608: column names from internal constants; values bound.
            return self._db._db.execute(
                f"SELECT {', '.join(_ISSUE_COLS)} FROM agent_finding_issues WHERE finding_id=?",  # noqa: S608
                [finding_id],
            ).fetchone()

        row = await self._db.run_async(_do)
        if row is None:
            return None
        out = dict(zip(_ISSUE_COLS, row))
        for col in ("filed_at", "state_updated_at"):
            if isinstance(out.get(col), datetime):
                out[col] = out[col].astimezone(UTC).isoformat()
        return out

    async def record_issue(
        self, finding_id: str, *, issue_url: str, issue_number: int, filed_by: str
    ) -> tuple[dict[str, Any] | None, bool]:
        """Store the filed issue (idempotent: an existing row is returned unchanged,
        created=False) and move an open finding to ``escalated`` — both in one transaction."""

        def _tx(db) -> bool:
            if db.execute("SELECT 1 FROM agent_finding_issues WHERE finding_id=?", [finding_id]).fetchone():
                return False
            now = _now()
            db.execute(
                "INSERT INTO agent_finding_issues (finding_id, issue_url, issue_number, filed_by, filed_at, state) "
                "VALUES (?,?,?,?,?,'open')",
                [finding_id, issue_url, issue_number, filed_by, now],
            )
            db.execute(
                "UPDATE agent_findings SET status='escalated', reviewer=?, reviewed_at=?, actioned_ref=?, "
                "review_note=? WHERE finding_id=? AND status='open'",
                [filed_by, now, issue_url, "automatically escalated: GitHub issue filed", finding_id],
            )
            return True

        def _do() -> bool:
            return _atomic(self._db._db, _tx)

        created = await self._db.run_async(_do)
        return await self.get_issue(finding_id), created

    async def apply_issue_state(
        self, finding_id: str, *, state: str, state_reason: str | None, updated_by: str
    ) -> dict[str, Any] | None:
        """Sync the issue's state; a closed issue settles the finding automatically:
        completed → confirmed, not_planned / duplicate → rejected; reopened → escalated.
        Findings with a human (non-filer) verdict other than escalated keep it."""
        reason = (state_reason or "").lower() or None

        def _tx(db) -> bool:
            if db.execute("SELECT 1 FROM agent_finding_issues WHERE finding_id=?", [finding_id]).fetchone() is None:
                return False
            now = _now()
            db.execute(
                "UPDATE agent_finding_issues SET state=?, state_reason=?, state_updated_at=?, state_updated_by=? "
                "WHERE finding_id=?",
                [state, reason, now, updated_by, finding_id],
            )
            if state == "closed":
                new = ISSUE_CLOSED_STATUS.get(reason or "")
                if new is not None:
                    db.execute(
                        "UPDATE agent_findings SET status=?, reviewed_at=?, review_note=?, reviewer=? "
                        "WHERE finding_id=? AND status IN ('escalated', 'confirmed', 'rejected')",
                        [new, now, f"GitHub issue closed ({reason})", updated_by, finding_id],
                    )
            else:
                db.execute(
                    "UPDATE agent_findings SET status='escalated', reviewed_at=?, review_note=? "
                    "WHERE finding_id=? AND status IN ('confirmed', 'rejected') AND reviewer=?",
                    [now, "GitHub issue reopened", finding_id, updated_by],
                )
            return True

        def _do() -> bool:
            return _atomic(self._db._db, _tx)

        if not await self._db.run_async(_do):
            return None
        return await self.get_issue(finding_id)
