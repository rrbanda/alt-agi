"""Product-signal storage (SQL lives here only): the capability-gap ledger, the occurrence rows behind
GET /v1/product/signals and the product-proposal ledger (migration 24).

Every occurrence query takes a half-open time range ``[start, end)`` and the caller's allowed
account environments (None = unrestricted; ``public`` is always allowed) and returns plain rows
in the column order services/signals.py unpacks. Environment filters are composed from fixed
internal fragments; every value is bound.
"""

from __future__ import annotations

import builtins
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from alt_agi.storage.agent_runs import run_environment_sql
from alt_agi.storage.duckdb_database import DuckDatabase

# Sources that are not product evidence: fixtures and hypothetical / evaluation records.
_NOT_EVIDENCE_SOURCES = ("SYNTHETIC_FIXTURE", "QUARANTINED_FIXTURE", "SHADOW_SIMULATION")
# Rows written by an evaluation replay (trigger 'eval') are not product evidence.
_NOT_EVAL = "run_id NOT IN (SELECT run_id FROM agent_runs WHERE trigger = 'eval')"
_TERMINAL = ("completed", "failed", "cancelled", "interrupted", "timeout", "approval_denied", "error", "skipped")

_PROPOSAL_COLS = [
    "proposal_id",
    "title",
    "proposal_hash",
    "environment",
    "producer_run_id",
    "produced_by",
    "signal",
    "signal_key",
    "window_days",
    "signal_record_ids",
    "baseline",
    "status",
    "problems",
    "duplicate_of",
    "previously_rejected",
    "occurrences",
    "decision",
    "decision_reason",
    "decided_by",
    "decided_at",
    "release_ref",
    "released_by",
    "released_at",
    "outcome",
    "proposed_at",
    "recorded_at",
]
_JSON_COLS = frozenset({"signal_record_ids", "problems", "previously_rejected", "outcome"})
_UPDATABLE = frozenset(
    {
        "status",
        "occurrences",
        "decision",
        "decision_reason",
        "decided_by",
        "decided_at",
        "release_ref",
        "released_by",
        "released_at",
        "outcome",
    }
)
# S608: column names from internal constants.
_SELECT_PROPOSAL = f"SELECT {', '.join(_PROPOSAL_COLS)} FROM product_proposals"  # noqa: S608


@dataclass(frozen=True)
class NewGap:
    gap_id: str
    run_id: str
    skill: str
    environment: str | None
    session_date: str | None
    principal: str | None
    what: str
    why: str
    what_hash: str
    evidence_ids: list[str]
    recorded_at: datetime


def env_clause(col_sql: str, environments: frozenset[str] | None) -> tuple[str, list[Any]]:
    """`` AND <col> IN (...)`` for a restricted caller (its environments + public), else nothing."""
    if environments is None:
        return "", []
    allowed = sorted(set(environments) | {"public"})
    return f" AND {col_sql} IN ({', '.join('?' for _ in allowed)})", allowed


def _json(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value


def _proposal(row: tuple[Any, ...]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for col, val in zip(_PROPOSAL_COLS, row, strict=True):
        if col in _JSON_COLS:
            out[col] = _json(val)
        elif isinstance(val, datetime):
            out[col] = val.isoformat()
        else:
            out[col] = val
    return out


class SignalsRepo:
    def __init__(self, db: DuckDatabase) -> None:
        self._db = db

    def _rows(self, sql: str, params: list[Any]) -> Any:
        return self._db.run_async(lambda: self._db._db.execute(sql, params).fetchall())

    # ── capability gaps ──────────────────────────────────────────────────────

    async def record_gap(self, gap: NewGap) -> None:
        params = [
            gap.gap_id,
            gap.run_id,
            gap.skill,
            gap.environment,
            gap.session_date,
            gap.principal,
            gap.what,
            gap.why,
            gap.what_hash,
            json.dumps(gap.evidence_ids),
            gap.recorded_at,
        ]
        await self._rows(
            "INSERT INTO agent_capability_gaps (gap_id, run_id, skill, environment, session_date, principal, what, "
            "why, what_hash, evidence_ids, recorded_at) VALUES (?,?,?,?,?,?,?,?,?,?,?) RETURNING gap_id",
            params,
        )

    async def gaps_for_run(self, run_id: str) -> int:
        rows = await self._rows("SELECT COUNT(*) FROM agent_capability_gaps WHERE run_id = ?", [run_id])
        return int(rows[0][0])

    async def hash_count(self, what_hash: str) -> int:
        rows = await self._rows("SELECT COUNT(*) FROM agent_capability_gaps WHERE what_hash = ?", [what_hash])
        return int(rows[0][0])

    # ── occurrences (GET /v1/product/signals and outcome verdicts) ───────────

    async def gap_rows(self, start: datetime, end: datetime, environments: frozenset[str] | None) -> list[tuple]:
        """(gap_id, what_hash, what, skill, recorded_at) — eval replays excluded."""
        env, params = env_clause("environment", environments)
        return await self._rows(
            "SELECT gap_id, what_hash, what, skill, recorded_at FROM agent_capability_gaps "  # noqa: S608
            f"WHERE recorded_at >= ? AND recorded_at < ? AND {_NOT_EVAL}{env} ORDER BY recorded_at",
            [start, end, *params],
        )

    async def failure_rows(self, start: datetime, end: datetime, environments: frozenset[str] | None) -> list[tuple]:
        """(failure_id, tool, error_class, recorded_at) — eval replays excluded."""
        env, params = env_clause("environment", environments)
        return await self._rows(
            "SELECT failure_id, tool, error_class, recorded_at FROM agent_tool_failures "  # noqa: S608
            f"WHERE recorded_at >= ? AND recorded_at < ? AND {_NOT_EVAL}{env} ORDER BY recorded_at",
            [start, end, *params],
        )

    async def run_rows(self, start: datetime, end: datetime, environments: frozenset[str] | None) -> list[tuple]:
        """Finished runs (eval replays excluded): (run_id, skill, trigger, status, verified, started_at)."""
        run_env, run_params = run_environment_sql()
        env, params = env_clause(run_env, environments)
        params = [*run_params, *params] if env else []
        marks = ",".join("?" for _ in _TERMINAL)
        return await self._rows(
            "SELECT run_id, skill, trigger, status, verified, started_at FROM agent_runs "  # noqa: S608
            f"WHERE started_at >= ? AND started_at < ? AND trigger <> 'eval' AND status IN ({marks}){env} "
            "ORDER BY started_at",
            [start, end, *_TERMINAL, *params],
        )

    async def data_gap_rows(self, start: datetime, end: datetime, environments: frozenset[str] | None) -> list[tuple]:
        """Records with a data gap: (intelligence_id, status, skill_name, limitations, profile data_gaps,
        recorded_at) — INSUFFICIENT_DATA, any limitation, or a ProfileCheck's data_gaps."""
        env, params = env_clause("environment", environments)
        marks = ",".join("?" for _ in _NOT_EVIDENCE_SOURCES)
        return await self._rows(
            "SELECT intelligence_id, status, skill_name, limitations, "  # noqa: S608
            "CASE WHEN typed_output_type = 'ProfileCheck' THEN json_extract(typed_output, '$.data_gaps') END, "
            "recorded_at FROM intelligence "
            f"WHERE recorded_at >= ? AND recorded_at < ? AND source_type NOT IN ({marks}) "
            "AND (status = 'INSUFFICIENT_DATA' OR json_array_length(limitations) > 0 "
            "OR (typed_output_type = 'ProfileCheck' "
            f"AND COALESCE(json_array_length(json_extract(typed_output, '$.data_gaps')), 0) > 0)){env} "
            "ORDER BY recorded_at",
            [start, end, *_NOT_EVIDENCE_SOURCES, *params],
        )

    async def finding_rows(self, start: datetime, end: datetime, environments: frozenset[str] | None) -> list[tuple]:
        """(finding_id, kind, status, created_at)."""
        env, params = env_clause("environment", environments)
        return await self._rows(
            "SELECT finding_id, kind, status, created_at FROM agent_findings "  # noqa: S608
            f"WHERE created_at >= ? AND created_at < ?{env} ORDER BY created_at",
            [start, end, *params],
        )

    async def known_record_ids(self, ids: builtins.list[str], environments: frozenset[str] | None) -> set[str]:
        """The ids that name a stored signal record (gap, tool failure, run, finding, intelligence)
        visible in ``environments`` (+ public; None = any)."""
        wanted = sorted(set(ids))
        if not wanted:
            return set()
        marks = ",".join("?" for _ in wanted)
        run_env, run_params = run_environment_sql()
        parts: builtins.list[str] = []
        params: builtins.list[Any] = []
        for table, col, env_col, env_col_params in (
            ("agent_capability_gaps", "gap_id", "environment", []),
            ("agent_tool_failures", "failure_id", "environment", []),
            ("agent_runs", "run_id", run_env, run_params),
            ("agent_findings", "finding_id", "environment", []),
            ("intelligence", "intelligence_id", "environment", []),
        ):
            env, env_params = env_clause(env_col, environments)
            # S608: table / column names are internal constants; values bound.
            parts.append(f"SELECT {col} FROM {table} WHERE {col} IN ({marks}){env}")  # noqa: S608
            params += [*wanted, *(env_col_params if env else []), *env_params]
        rows = await self._rows(" UNION ".join(parts), params)
        return {r[0] for r in rows}

    # ── product proposals ────────────────────────────────────────────────────

    async def unsynced_proposals(self) -> builtins.list[tuple]:
        """PRODUCT_PROPOSAL records not yet in the ledger, oldest first:
        (intelligence_id, typed_output, environment, producer_run_id, produced_by, recorded_at)."""
        marks = ",".join("?" for _ in _NOT_EVIDENCE_SOURCES)
        return await self._rows(
            "SELECT i.intelligence_id, i.typed_output, i.environment, i.producer_run_id, i.produced_by, "  # noqa: S608
            "i.recorded_at FROM intelligence i LEFT JOIN product_proposals p ON p.proposal_id = i.intelligence_id "
            "WHERE p.proposal_id IS NULL AND i.typed_output_type = 'AdvisoryAnalysis' "
            "AND json_extract_string(i.typed_output, '$.analysis_kind') = 'PRODUCT_PROPOSAL' "
            f"AND i.source_type NOT IN ({marks}) ORDER BY i.recorded_at, i.intelligence_id",
            [*_NOT_EVIDENCE_SOURCES],
        )

    async def insert_proposal(self, row: dict[str, Any]) -> None:
        """Insert once (a concurrent sync that already recorded the proposal wins; nothing is replaced)."""
        cols = [c for c in _PROPOSAL_COLS if c in row]
        values = [json.dumps(row[c]) if c in _JSON_COLS and row[c] is not None else row[c] for c in cols]
        await self._rows(
            # S608: column names from internal constants; values bound.
            f"INSERT OR IGNORE INTO product_proposals ({', '.join(cols)}) "  # noqa: S608
            f"VALUES ({', '.join('?' for _ in cols)}) RETURNING proposal_id",
            values,
        )

    async def get_proposal(self, proposal_id: str) -> dict[str, Any] | None:
        rows = await self._rows(f"{_SELECT_PROPOSAL} WHERE proposal_id = ?", [proposal_id])
        return _proposal(rows[0]) if rows else None

    async def latest_with_hash(self, proposal_hash: str, environment: str) -> dict[str, Any] | None:
        """The newest grounded, non-duplicate proposal with this hash in ``environment`` (the idea's
        current card there; other environments' cards are never linked, so nothing crosses them)."""
        rows = await self._rows(
            f"{_SELECT_PROPOSAL} WHERE proposal_hash = ? AND environment = ? "
            "AND status NOT IN ('DUPLICATE', 'UNGROUNDED') ORDER BY proposed_at DESC, proposal_id DESC LIMIT 1",
            [proposal_hash, environment],
        )
        return _proposal(rows[0]) if rows else None

    async def duplicate_count(self, proposal_id: str) -> int:
        rows = await self._rows("SELECT COUNT(*) FROM product_proposals WHERE duplicate_of = ?", [proposal_id])
        return int(rows[0][0])

    async def list_proposals(
        self, *, status: str | None, environments: frozenset[str] | None, limit: int
    ) -> builtins.list[dict[str, Any]]:
        env, params = env_clause("environment", environments)
        where = " WHERE TRUE" + env
        if status:
            where += " AND status = ?"
            params.append(status)
        rows = await self._rows(
            f"{_SELECT_PROPOSAL}{where} ORDER BY proposed_at DESC, proposal_id DESC LIMIT ?", [*params, limit]
        )
        return [_proposal(r) for r in rows]

    async def update_proposal(self, proposal_id: str, **fields: Any) -> None:
        unknown = set(fields) - _UPDATABLE
        if unknown:
            msg = f"not updatable: {sorted(unknown)}"
            raise ValueError(msg)
        cols = sorted(fields)
        values = [json.dumps(fields[c]) if c in _JSON_COLS and fields[c] is not None else fields[c] for c in cols]
        await self._rows(
            # S608: column names from the internal allow-list; values bound.
            f"UPDATE product_proposals SET {', '.join(f'{c} = ?' for c in cols)} "  # noqa: S608
            "WHERE proposal_id = ? RETURNING proposal_id",
            [*values, proposal_id],
        )
