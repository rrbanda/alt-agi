"""agent_evidence — the per-run evidence ledger (schema migration 9).

Every MCP read tool call made while an alt-agi agent run is active is recorded here
with a SERVER-MINTED evidence id (``ev_<run>_<n>_<nonce>``), the tool name and
arguments, the exact payload the agent was shown (kept up to ``MAX_PAYLOAD_BYTES``),
its sha256, the source, the data timestamp (``as_of``), when the server knew/retrieved
it (``known_at``), and the evidence ids it was derived from.

Publish tools may only cite these ids; the stored record's ``evidence[]`` is rendered
from this ledger, never from agent-written text. Rows reference ``agent_runs.run_id``
(no FK constraint, so purge/backup tooling can treat the table independently).
"""
from __future__ import annotations

import hashlib
import json
import secrets
from datetime import datetime, timezone
from typing import Any

import duckdb

from alt_agi.storage.duckdb_database import DuckDatabase

# Payloads above this size are hashed but not kept: they can be cited, not referenced.
MAX_PAYLOAD_BYTES = 1_000_000

_COLS = (
    "evidence_id", "run_id", "seq", "tool", "args", "payload", "payload_sha256",
    "payload_bytes", "payload_kept", "source", "source_reference", "as_of", "known_at",
    "derived_from", "inputs", "recorded_at",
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
            out[col] = out[col].astimezone(timezone.utc)
    return out


class EvidenceLedgerRepo:
    def __init__(self, db: DuckDatabase) -> None:
        self._db = db

    async def record(self, *, run_id: str, tool: str, args: dict[str, Any], payload: Any,
                     source: str, source_reference: str, as_of: datetime | None,
                     known_at: datetime, derived_from: list[str] | None = None,
                     inputs: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        text = canonical_json(payload)
        digest = hashlib.sha256(text.encode()).hexdigest()
        size = len(text.encode())
        kept = size <= MAX_PAYLOAD_BYTES
        now = datetime.now(timezone.utc)

        def _do() -> dict[str, Any]:
            # Runs on the single DB writer thread: seq allocation + insert are atomic.
            row = self._db._db.execute(
                "SELECT COALESCE(MAX(seq), 0) FROM agent_evidence WHERE run_id=?", [run_id]
            ).fetchone()
            seq = int(row[0]) + 1
            evidence_id = mint_evidence_id(run_id, seq)
            self._db._db.execute(
                f"INSERT INTO agent_evidence ({', '.join(_COLS)}) VALUES ({','.join('?' * len(_COLS))})",
                [evidence_id, run_id, seq, tool, canonical_json(args), text if kept else None,
                 digest, size, kept, source, source_reference[:512], as_of, known_at,
                 json.dumps(list(derived_from or [])), json.dumps(inputs or []), now],
            )
            return {"evidence_id": evidence_id, "run_id": run_id, "seq": seq, "tool": tool,
                    "args": args, "payload": payload if kept else None,
                    "payload_sha256": digest, "payload_bytes": size, "payload_kept": kept,
                    "source": source, "source_reference": source_reference[:512],
                    "as_of": as_of, "known_at": known_at,
                    "derived_from": list(derived_from or []), "inputs": inputs or [],
                    "recorded_at": now}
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
            return self._db._db.execute(
                f"SELECT {', '.join(_COLS)} FROM agent_evidence "
                f"WHERE evidence_id IN ({','.join('?' * len(ids))})", ids
            ).fetchall()
        return {r[0]: _row(r) for r in await self._db.run_async(_do)}

    async def list_for_run(self, run_id: str, *, include_payload: bool = False) -> list[dict[str, Any]]:
        def _do():
            return self._db._db.execute(
                f"SELECT {', '.join(_COLS)} FROM agent_evidence WHERE run_id=? ORDER BY seq", [run_id]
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
            found = {r[0] for r in db.execute(
                f"SELECT intelligence_id FROM intelligence WHERE intelligence_id IN ({marks})", wanted
            ).fetchall()}
            found |= {r[0] for r in db.execute(
                f"SELECT snapshot_id FROM snapshots WHERE snapshot_id IN ({marks})", wanted
            ).fetchall()}
            return found
        return await self._db.run_async(_do)
