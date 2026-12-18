"""Schema migration 16: experiment_lifecycle corner sensitivity (v1.6) + forward confirmation / reversal (v1.7).

Formerly ``storage/experiment_loop.migration_forward_confirmation``.

Frozen: copied verbatim from the code that introduced it; never edit — schema
changes are new migrations. Imports only the standard library, duckdb and
``alt_agi.storage.migrations._*`` helpers (tests/unit/test_migrations_frozen.py).
"""

from __future__ import annotations

import json
from typing import Any

import duckdb

VERSION = 16
DESCRIPTION = "experiment_lifecycle corner sensitivity (v1.6) + forward confirmation / reversal (v1.7)"


def _j(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _dump(value: Any) -> str | None:
    return None if value is None else json.dumps(value, default=str, sort_keys=True)


def changed_params(variant: dict[str, Any] | None) -> dict[str, Any]:
    """The parameters a variant changes: its overrides, or a regime playbook's ``set``."""
    v = variant or {}
    pb = v.get("playbook")
    if isinstance(pb, dict) and isinstance(pb.get("set"), dict):
        return dict(pb["set"])
    return dict(v.get("overrides") or {})


def _catalog_by_version_sync(db, version: str | None) -> dict[str, Any] | None:
    r = db.execute(
        "SELECT catalog FROM experiment_catalogs WHERE catalog_version=? ORDER BY last_published_at DESC LIMIT 1",
        [version],
    ).fetchone()
    return _j(r[0]) if r else None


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


def apply(conn: duckdb.DuckDBPyConnection) -> None:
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
        cat = _catalog_by_version_sync(conn, version)
        fs = initial_forward_state(changed_params(_j(variant)), cat)
        fs.update({k: v for k, v in (_j(fstate) or {}).items() if k not in fs or v})
        conn.execute(
            "UPDATE experiment_lifecycle SET status='MONITORING', forward_state=?, "
            "promoted_at=coalesce(promoted_at, decided_at, updated_at) WHERE experiment_id=?",
            [_dump(fs), exp_id],
        )
