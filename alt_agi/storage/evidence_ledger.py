"""agent_evidence — the per-run evidence ledger (schema migration 9).

Every MCP read tool call made while an alt-agi agent run is active is recorded here
with a SERVER-MINTED evidence id (``ev_<run>_<n>_<nonce>``), the tool name and
arguments, the exact payload the agent was shown (when within the bounds below),
its sha256, the source, the data timestamp (``as_of``), when the server knew/retrieved
it (``known_at``), and the evidence ids it was derived from.

Bounds (config): a payload is kept only if it is at most ``EVIDENCE_MAX_PAYLOAD_BYTES``
(256 KB), the run has fewer than ``EVIDENCE_MAX_ENTRIES_PER_RUN`` (2,000) entries and the
run's total kept payload stays within ``EVIDENCE_MAX_RUN_PAYLOAD_BYTES`` (10 MB).
Otherwise the entry is recorded digest-only (``payload_kept=false``): the agent still
gets the data and the id can be cited, but references into its payload are refused
with the reason (``drop_reason``).

Publish tools may only cite these ids; the stored record's ``evidence[]`` is rendered
from this ledger, never from agent-written text. Rows reference ``agent_runs.run_id``
(no FK constraint, so purge/backup tooling can treat the table independently).
"""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import datetime, UTC
from typing import Any, cast

import duckdb

from alt_agi.config import settings
from alt_agi.storage.duckdb_database import DuckDatabase

_COLS = (
    "evidence_id",
    "run_id",
    "seq",
    "tool",
    "args",
    "payload",
    "payload_sha256",
    "payload_bytes",
    "payload_kept",
    "source",
    "source_reference",
    "as_of",
    "known_at",
    "derived_from",
    "inputs",
    "recorded_at",
)
_JSON_COLS = ("args", "payload", "derived_from", "inputs")


def migration_9_agent_evidence(conn: duckdb.DuckDBPyConnection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS agent_evidence (
            evidence_id      VARCHAR PRIMARY KEY,
            run_id           VARCHAR NOT NULL,
            seq              INTEGER NOT NULL,
            tool             VARCHAR NOT NULL,
            args             JSON,
            payload          JSON,
            payload_sha256   VARCHAR NOT NULL,
            payload_bytes    INTEGER NOT NULL,
            payload_kept     BOOLEAN NOT NULL,
            source           VARCHAR NOT NULL,
            source_reference VARCHAR NOT NULL,
            as_of            TIMESTAMPTZ,
            known_at         TIMESTAMPTZ NOT NULL,
            derived_from     JSON,
            inputs           JSON,
            recorded_at      TIMESTAMPTZ NOT NULL
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_agent_evidence_run ON agent_evidence (run_id, seq)")


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def payload_digest(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


def mint_evidence_id(run_id: str, seq: int) -> str:
    """``ev_<run>_<n>_<nonce>`` — the nonce makes ids unguessable before they are returned."""
    run_part = run_id.removeprefix("agr_")[:12] or "run"
    return f"ev_{run_part}_{seq}_{secrets.token_hex(8)}"


def drop_reason(entry: dict[str, Any]) -> str | None:
    """Why an entry's payload was not kept (None when kept) — derived from size and seq."""
    if entry.get("payload_kept"):
        return None
    size, seq = int(entry.get("payload_bytes") or 0), int(entry.get("seq") or 0)
    if size > settings.EVIDENCE_MAX_PAYLOAD_BYTES:
        return (
            f"payload ({size} bytes) exceeds the per-entry cap of "
            f"{settings.EVIDENCE_MAX_PAYLOAD_BYTES} bytes; only its digest was kept — "
            "re-read a narrower slice"
        )
    if seq > settings.EVIDENCE_MAX_ENTRIES_PER_RUN:
        return (
            f"the run reached its cap of {settings.EVIDENCE_MAX_ENTRIES_PER_RUN} evidence "
            "entries with kept payloads; this read was recorded digest-only"
        )
    return (
        f"the run reached its cap of {settings.EVIDENCE_MAX_RUN_PAYLOAD_BYTES} bytes of kept "
        "evidence payload; this read was recorded digest-only"
    )


def _row(row: tuple) -> dict[str, Any]:
    out = dict(zip(_COLS, row))
    for col in _JSON_COLS:
        if isinstance(out.get(col), str):
            try:
                out[col] = json.loads(out[col])
            except ValueError:
                pass
    for col in ("as_of", "known_at", "recorded_at"):
        if isinstance(out.get(col), datetime):
            out[col] = out[col].astimezone(UTC)
    out["drop_reason"] = drop_reason(out)
    return out


class EvidenceLedgerRepo:
    def __init__(self, db: DuckDatabase) -> None:
        self._db = db

    async def record(
        self,
        *,
        run_id: str,
        tool: str,
        args: dict[str, Any],
        payload: Any,
        source: str,
        source_reference: str,
        as_of: datetime | None,
        known_at: datetime,
        derived_from: list[str] | None = None,
        inputs: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        text = canonical_json(payload)
        digest = hashlib.sha256(text.encode()).hexdigest()
        size = len(text.encode())
        now = datetime.now(UTC)
        max_entry = settings.EVIDENCE_MAX_PAYLOAD_BYTES
        max_entries = settings.EVIDENCE_MAX_ENTRIES_PER_RUN
        max_run_bytes = settings.EVIDENCE_MAX_RUN_PAYLOAD_BYTES

        def _do() -> dict[str, Any]:
            # Runs on the single DB writer thread: seq allocation, the per-run cap check
            # and the insert are atomic.
            row = self._db._db.execute(
                "SELECT COALESCE(MAX(seq), 0), "
                "COALESCE(SUM(CASE WHEN payload_kept THEN payload_bytes ELSE 0 END), 0) "
                "FROM agent_evidence WHERE run_id=?",
                [run_id],
            ).fetchone()
            row = cast(tuple, row)  # aggregate query: always exactly one row
            seq = int(row[0]) + 1
            kept = size <= max_entry and seq <= max_entries and int(row[1]) + size <= max_run_bytes
            evidence_id = mint_evidence_id(run_id, seq)
            # S608: column names from internal constants; values bound.
            self._db._db.execute(
                f"INSERT INTO agent_evidence ({', '.join(_COLS)}) VALUES ({','.join('?' * len(_COLS))})",  # noqa: S608
                [
                    evidence_id,
                    run_id,
                    seq,
                    tool,
                    canonical_json(args),
                    text if kept else None,
                    digest,
                    size,
                    kept,
                    source,
                    source_reference[:512],
                    as_of,
                    known_at,
                    json.dumps(list(derived_from or [])),
                    json.dumps(inputs or []),
                    now,
                ],
            )
            out = {
                "evidence_id": evidence_id,
                "run_id": run_id,
                "seq": seq,
                "tool": tool,
                "args": args,
                "payload": payload if kept else None,
                "payload_sha256": digest,
                "payload_bytes": size,
                "payload_kept": kept,
                "source": source,
                "source_reference": source_reference[:512],
                "as_of": as_of,
                "known_at": known_at,
                "derived_from": list(derived_from or []),
                "inputs": inputs or [],
                "recorded_at": now,
            }
            out["drop_reason"] = drop_reason(out)
            return out

        return await self._db.run_async(_do)

    async def max_seq(self, run_id: str) -> int:
        def _do():
            return self._db._db.execute(
                "SELECT COALESCE(MAX(seq), 0) FROM agent_evidence WHERE run_id=?", [run_id]
            ).fetchone()

        return int((await self._db.run_async(_do))[0])

    async def get_many(self, evidence_ids: list[str]) -> dict[str, dict[str, Any]]:
        ids = sorted({i for i in evidence_ids if isinstance(i, str)})
        if not ids:
            return {}

        def _do():
            # S608: column names from internal constants; values bound.
            return self._db._db.execute(
                f"SELECT {', '.join(_COLS)} FROM agent_evidence WHERE evidence_id IN ({','.join('?' * len(ids))})",  # noqa: S608
                ids,
            ).fetchall()

        return {r[0]: _row(r) for r in await self._db.run_async(_do)}

    async def list_for_run(self, run_id: str, *, include_payload: bool = False) -> list[dict[str, Any]]:
        def _do():
            # S608: column names from internal constants; values bound.
            return self._db._db.execute(
                f"SELECT {', '.join(_COLS)} FROM agent_evidence WHERE run_id=? ORDER BY seq",  # noqa: S608
                [run_id],
            ).fetchall()

        rows = [_row(r) for r in await self._db.run_async(_do)]
        if not include_payload:
            for r in rows:
                r.pop("payload", None)
        return rows

    async def existing_record_ids(self, ids: list[str]) -> set[str]:
        """Which of ``ids`` exist as intelligence records or snapshots."""
        wanted = sorted({i for i in ids if isinstance(i, str)})
        if not wanted:
            return set()
        marks = ",".join("?" * len(wanted))

        def _do():
            db = self._db._db
            found = {
                r[0]
                # S608: only ? placeholders are interpolated.
                for r in db.execute(
                    f"SELECT intelligence_id FROM intelligence WHERE intelligence_id IN ({marks})",  # noqa: S608
                    wanted,
                ).fetchall()
            }
            found |= {
                r[0]
                # S608: only ? placeholders are interpolated.
                for r in db.execute(
                    f"SELECT snapshot_id FROM snapshots WHERE snapshot_id IN ({marks})",  # noqa: S608
                    wanted,
                ).fetchall()
            }
            return found

        return await self._db.run_async(_do)
