"""DuckDB repository layer — compatibility facade.

The repositories live in ``alt_agi.storage.repos`` (one module per area); this module
re-exports their public names so existing imports keep working.

Key behaviors:
- Idempotent creation: same id + same server-computed content digest → 'exists'
- Conflicting creation: same id but different content → raises ConflictError (HTTP 409)
- Server-assigned recorded_at timestamps (UTC, native TIMESTAMPTZ; clock:
  ``alt_agi.storage.repos.common.now_utc``)
- Environment isolation on every operational read (see ``isolation_clause``)
- Historical audit queries ignore expiry but still honour environment isolation
"""

from __future__ import annotations

from alt_agi.contracts.core import MARKET_WIDE_TYPED_OUTPUT_TYPES, NON_OPERATIONAL_SOURCE_TYPES
from alt_agi.storage.repos.account_evidence import AccountEvidenceQueries, EvidenceWindow
from alt_agi.storage.repos.common import (
    ConflictError,
    insert_sql as _insert_sql,
    now_utc as _now_utc,
    row_to_dict as _row_to_dict,
    ts as _ts,
)
from alt_agi.storage.repos.experiments import ExperimentRepo
from alt_agi.storage.repos.intelligence import _INTEL_COLS, IntelligenceFilter, IntelligenceRepo
from alt_agi.storage.repos.isolation import (
    ACTUAL_SOURCE_TYPES,
    ENVIRONMENT_BOUND_SOURCE_TYPES,
    is_market_wide,
    isolation_clause,
    isolation_description,
    pit_relation,
    strategy_clause,
)
from alt_agi.storage.repos.purge import PurgeRepo
from alt_agi.storage.repos.snapshots import _SNAP_COLS, SnapshotRepo

__all__ = [
    "ACTUAL_SOURCE_TYPES",
    "ENVIRONMENT_BOUND_SOURCE_TYPES",
    "MARKET_WIDE_TYPED_OUTPUT_TYPES",
    "NON_OPERATIONAL_SOURCE_TYPES",
    "_INTEL_COLS",
    "_SNAP_COLS",
    "AccountEvidenceQueries",
    "ConflictError",
    "EvidenceWindow",
    "ExperimentRepo",
    "IntelligenceFilter",
    "IntelligenceRepo",
    "PurgeRepo",
    "SnapshotRepo",
    "_insert_sql",
    "_now_utc",
    "_row_to_dict",
    "_ts",
    "is_market_wide",
    "isolation_clause",
    "isolation_description",
    "pit_relation",
    "strategy_clause",
]
