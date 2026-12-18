# ruff: noqa: PLR0911, PLW2901 — frozen verbatim copy; a lint fix would edit released migration code.
"""FROZEN copy of alt_agi/storage/digests.py as of schema 18 — the digest functions the
data migrations (2, 4, 8) backfill with. Never edit: if the live digest format ever
changes, the migration that re-digests rows gets its own frozen copy.

Canonical content digests used for idempotency and conflict detection.

A digest is the SHA-256 of a canonical JSON document built from every
client-supplied field of a record. Server-assigned fields (``recorded_at``,
the stored digest itself) are excluded. Timestamps are normalised to UTC ISO
8601 so that ``...Z`` and ``...+00:00`` (or a ``datetime``) hash identically.

Rules:
- Same id + same digest  -> idempotent replay ("exists")
- Same id + other digest -> conflict (HTTP 409)

The functions take the flat *row* shape the repositories store (context fields
flattened to top level), so a digest can be recomputed from a stored row for
backfills and verification.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, UTC
from decimal import Decimal
from typing import Any

CONTEXT_FIELDS = (
    "installation_id",
    "environment",
    "account_ref",
    "strategy_id",
    "strategy_version",
    "config_digest",
    "session_id",
    "session_date",
    "data_feed",
    "source_type",
)

_EVIDENCE_TS_FIELDS = ("observed_at", "available_at")


def norm_ts(v: Any) -> Any:
    """Normalise a timestamp (datetime or ISO string) to a UTC ISO 8601 string.

    Values that are not parseable timestamps are returned unchanged so the
    digest still reflects them.
    """
    if v is None:
        return None
    if isinstance(v, datetime):
        if v.tzinfo is None:
            return v.isoformat()
        return v.astimezone(UTC).isoformat()
    if isinstance(v, str):
        try:
            dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
        except (ValueError, TypeError):
            return v
        if dt.tzinfo is None:
            return v
        return dt.astimezone(UTC).isoformat()
    return v


def _load_json(v: Any, default: Any) -> Any:
    if v is None:
        return default
    if isinstance(v, (bytes, bytearray)):
        v = v.decode()
    if isinstance(v, str):
        try:
            return json.loads(v)
        except (ValueError, TypeError):
            return v
    return v


def _json_default(o: Any) -> Any:
    if isinstance(o, datetime):
        return norm_ts(o)
    if isinstance(o, Decimal):
        return str(o)
    return str(o)


def _sha256(doc: dict[str, Any]) -> str:
    data = json.dumps(doc, sort_keys=True, separators=(",", ":"), default=_json_default)
    return hashlib.sha256(data.encode()).hexdigest()


def _norm_evidence(evidence: Any) -> Any:
    if not isinstance(evidence, list):
        return evidence
    out = []
    for ev in evidence:
        if isinstance(ev, dict):
            ev = {k: (norm_ts(v) if k in _EVIDENCE_TS_FIELDS else v) for k, v in ev.items()}
        out.append(ev)
    return out


def _s(v: Any) -> str:
    return "" if v is None else str(v)


def intelligence_digest(row: dict[str, Any]) -> str:
    """Digest over every client-supplied intelligence field (flat row shape)."""
    doc = {
        "intelligence_id": _s(row.get("intelligence_id")),
        "producer_run_id": _s(row.get("producer_run_id")),
        "skill_name": _s(row.get("skill_name")),
        "skill_version": _s(row.get("skill_version")),
        "model_id": _s(row.get("model_id")),
        "context": {f: row.get(f) if f in ("session_id", "session_date") else _s(row.get(f)) for f in CONTEXT_FIELDS},
        "input_snapshot_ids": _load_json(row.get("input_snapshot_ids"), []),
        "as_of": norm_ts(row.get("as_of")),
        "valid_until": norm_ts(row.get("valid_until")),
        "status": _s(row.get("status")),
        "evidence": _norm_evidence(_load_json(row.get("evidence"), [])),
        "findings": _load_json(row.get("findings"), []),
        "metrics": _load_json(row.get("metrics"), {}),
        "typed_output": _load_json(row.get("typed_output"), None),
        "typed_output_type": _s(row.get("typed_output_type")),
        "summary": _s(row.get("summary")),
        "limitations": _load_json(row.get("limitations"), []),
        "supersedes_id": row.get("supersedes_id") or None,
    }
    return _sha256(doc)


def snapshot_digest(row: dict[str, Any]) -> str:
    """Digest over every client-supplied snapshot field except the producer's own
    ``content_digest`` (flat row shape).

    The producer digest is an opaque, domain-specific value (alt-backend uses a
    candidate-set digest that the ORB worker later matches against rankings), so
    it cannot be recomputed here. It is still part of the record identity: the
    caller passes it as ``producer_digest`` and it is folded into the hash.
    """
    doc = {
        "snapshot_id": _s(row.get("snapshot_id")),
        "snapshot_type": _s(row.get("snapshot_type")),
        "context": {f: row.get(f) if f in ("session_id", "session_date") else _s(row.get(f)) for f in CONTEXT_FIELDS},
        "quality": _s(row.get("quality")),
        "observed_at": norm_ts(row.get("observed_at")),
        "available_at": norm_ts(row.get("available_at")),
        "payload": _load_json(row.get("payload"), None),
        "limitations": _load_json(row.get("limitations"), []),
        "source_ref": _s(row.get("source_ref")),
        "producer_digest": _s(row.get("producer_digest")),
    }
    return _sha256(doc)


def experiment_digest(spec: dict[str, Any]) -> str:
    """Digest over a full experiment specification body."""
    spec = dict(_load_json(spec, {}) or {})
    if "created_at" in spec:
        spec["created_at"] = norm_ts(spec["created_at"])
    return _sha256(spec)


def experiment_result_digest(experiment_id: str, result: Any) -> str:
    """Digest over an experiment result document and its parent experiment id."""
    return _sha256({"experiment_id": _s(experiment_id), "result": _load_json(result, None)})


def resolve_snapshot_digests(row: dict[str, Any], client_digest: str | None) -> tuple[str, str]:
    """Return ``(canonical_digest, content_digest)`` for a snapshot row.

    - No client digest (or one equal to the server canonical digest): both
      values are the server canonical digest.
    - Otherwise the client digest is kept verbatim as ``content_digest`` (the
      producer's domain digest) and folded into the canonical digest, so a
      replay with a different producer digest is a conflict.
    """
    base = snapshot_digest({**row, "producer_digest": ""})
    client_digest = (client_digest or "").strip()
    if not client_digest or client_digest == base:
        return base, base
    return snapshot_digest({**row, "producer_digest": client_digest}), client_digest
