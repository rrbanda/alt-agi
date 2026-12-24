"""Versioned schema migrations — one frozen, self-contained module per version.

``m0001_base_schema`` holds the version-1 DDL every database starts from; each
``mNNNN_<name>`` module defines ``VERSION``, ``DESCRIPTION`` and an idempotent
``apply(conn)`` (IF NOT EXISTS, backfill only NULLs) so a crash between DDL and the version
bump is safe. ``storage.duckdb_database.apply_schema`` runs them in order inside a
transaction each. Version 5 is intentionally unused.

Rules (tests/unit/test_migrations_frozen.py): a migration module imports only the
standard library, duckdb and ``alt_agi.storage.migrations._*`` (frozen helpers) — never
live feature code — and is never edited once released; a schema change is a new module
appended to ``MIGRATIONS``.

Not in the chain: the ops tables (risk_halt_state, risk_halt_events, admin_audit_log)
are created by ``storage.ops_store.init_ops_schema`` on every connect (CREATE IF NOT
EXISTS). Folding them into a migration would bump schema_version on every existing file
(visible in /health, and an older build would then refuse to open the file), so they stay
outside the versioned chain.
"""

from __future__ import annotations

from collections.abc import Callable

import duckdb

from alt_agi.storage.migrations import (
    m0002_content_digests,
    m0003_produced_by,
    m0004_market_wide_and_pit,
    m0006_extractor_runs,
    m0007_agent_runs,
    m0008_market_wide_event_risk,
    m0009_agent_evidence,
    m0010_agent_findings,
    m0011_snapshot_session_date,
    m0012_agent_findings_rebuild,
    m0013_agent_finding_issues,
    m0014_experiment_loop,
    m0015_ambiguity_mode_verdicts,
    m0016_forward_confirmation,
    m0017_snapshot_produced_by,
    m0018_ops_alerts,
    m0019_agent_learning,
    m0020_persona_profiles,
    m0021_strategy_live_criteria,
    m0022_persons,
    m0023_person_changes,
    m0024_product_signals,
    m0025_strategy_lab,
    m0026_value_evidence,
)
from alt_agi.storage.migrations.m0001_base_schema import SCHEMA as BASE_SCHEMA

MODULES = (
    m0002_content_digests,
    m0003_produced_by,
    m0004_market_wide_and_pit,
    m0006_extractor_runs,
    m0007_agent_runs,
    m0008_market_wide_event_risk,
    m0009_agent_evidence,
    m0010_agent_findings,
    m0011_snapshot_session_date,
    m0012_agent_findings_rebuild,
    m0013_agent_finding_issues,
    m0014_experiment_loop,
    m0015_ambiguity_mode_verdicts,
    m0016_forward_confirmation,
    m0017_snapshot_produced_by,
    m0018_ops_alerts,
    m0019_agent_learning,
    m0020_persona_profiles,
    m0021_strategy_live_criteria,
    m0022_persons,
    m0023_person_changes,
    m0024_product_signals,
    m0025_strategy_lab,
    m0026_value_evidence,
)

# Ordered (version, description, apply).
MIGRATIONS: list[tuple[int, str, Callable[[duckdb.DuckDBPyConnection], None]]] = [
    (m.VERSION, m.DESCRIPTION, m.apply) for m in MODULES
]

__all__ = ["BASE_SCHEMA", "MIGRATIONS", "MODULES"]
