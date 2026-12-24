"""Stored value verdicts (spec 0021): a lever / gate report is computed once per evidence state and then read.

``evidence_key`` hashes the report kind, scope, every evidence part (snapshot ids and their recorded times, or
any fingerprint) and the method version + config. Same evidence → same key → the stored report; a new session's
records change the key. ``stored_or_compute`` works on any mapping (tests) or the DuckDB store
(``storage/repos/value_evidence.py``). Pure.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, MutableMapping
from dataclasses import asdict, is_dataclass
from typing import Any

METHOD = "value-evidence/1"


def _part(p: Any) -> Any:
    if isinstance(p, list | tuple):
        return [_part(x) for x in p]
    if isinstance(p, dict) and "snapshot_id" in p:
        return [p.get("snapshot_id"), str(p.get("recorded_at"))]
    if is_dataclass(p) and not isinstance(p, type):
        return asdict(p)
    return p


def evidence_key(kind: str, environment: str | None, strategy_id: str | None, *parts: Any) -> str:
    body = json.dumps([METHOD, kind, environment, strategy_id, [_part(p) for p in parts]], sort_keys=True, default=str)
    return hashlib.sha256(body.encode()).hexdigest()


def stored_or_compute(
    store: MutableMapping[str, dict[str, Any]], key: str, compute: Callable[[], dict[str, Any]]
) -> dict[str, Any]:
    found = store.get(key)
    if found is not None:
        return found
    report = compute()
    store[key] = report
    return report
