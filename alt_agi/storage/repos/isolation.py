"""Shared read predicates: environment isolation, strategy scoping (market-wide public
records) and point-in-time (bitemporal) relations.

Every function returns SQL composed only from fixed internal fragments (column names,
aliases, placeholder lists) plus the values to bind — never caller data in the SQL text.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from alt_agi.contracts.core import MARKET_WIDE_TYPED_OUTPUT_TYPES, NON_OPERATIONAL_SOURCE_TYPES, SourceType

# ── Environment isolation ─────────────────────────────────────────────────────

# OPERATIONAL_SOURCE_TYPES / NON_OPERATIONAL_SOURCE_TYPES: contracts.core.
# Source types bound to a specific trading environment.
ENVIRONMENT_BOUND_SOURCE_TYPES = {SourceType.LIVE_ACTUAL.value: "live", SourceType.PAPER_ACTUAL.value: "paper"}
# Real account observations — never deleted by the scheduled (automatic) purge.
ACTUAL_SOURCE_TYPES = tuple(sorted(ENVIRONMENT_BOUND_SOURCE_TYPES))

# ── Market-wide (strategy-neutral) public records ─────────────────────────────
# MARKET_WIDE_STRATEGY_ID / MARKET_WIDE_TYPED_OUTPUT_TYPES (contracts.core): one
# market regime / premarket scan per session, shared by every strategy. Reads
# filtered by any strategy_id also return them (strategy_clause).


def is_market_wide(source_type: str | None, typed_output_type: str | None) -> bool:
    """True for PUBLIC_OBSERVATION records of a market-wide typed output type."""
    return source_type == SourceType.PUBLIC_OBSERVATION.value and typed_output_type in MARKET_WIDE_TYPED_OUTPUT_TYPES


def strategy_clause(strategy_id: str, alias: str = "") -> tuple[str, list[Any]]:
    """Strategy filter that also matches market-wide public records.

    A record matches when it belongs to ``strategy_id`` or it is a PUBLIC_OBSERVATION
    record of a market-wide typed output type (stamped ``__market__``, or a
    pre-migration row stamped with a concrete strategy). A ``__market__`` row of any
    other type (rejected on write since v8) is NOT shared with other strategies.
    """
    a = f"{alias}." if alias else ""
    types = sorted(MARKET_WIDE_TYPED_OUTPUT_TYPES)
    sql = (
        f"({a}strategy_id=? OR ({a}source_type='PUBLIC_OBSERVATION' AND "
        f"{a}typed_output_type IN ({','.join('?' * len(types))})))"
    )
    return sql, [strategy_id, *types]


# ── Point-in-time (bitemporal) reads ──────────────────────────────────────────


def pit_relation(table: str, known_at: datetime | None) -> tuple[str, str, list[Any]]:
    """``WITH`` prefix and relation name for reading ``table`` as known at ``known_at``.

    known_at is transaction time (server ``recorded_at``), not producer time:
    - only rows with recorded_at <= known_at exist;
    - source_type is the one in force at known_at: a quarantine logged after
      known_at is undone (original_source_type from quarantine_log), so a record
      quarantined later is still visible as it was then.
    Returns (cte_prefix, relation_name, params); ("", table, []) when known_at is
    None (current-state read, unchanged).
    """
    if known_at is None:
        return "", table, []
    id_col, rtype = {"intelligence": ("intelligence_id", "intelligence"), "snapshots": ("snapshot_id", "snapshot")}[
        table
    ]
    name = f"pit_{table}"
    # S608: relation name from a fixed internal mapping; values bound.
    cte = (
        f"WITH {name} AS ("  # noqa: S608
        f"SELECT t.* REPLACE (CASE WHEN q.first_at IS NOT NULL AND q.first_at > ? "
        f"AND q.orig IS NOT NULL THEN q.orig ELSE t.source_type END AS source_type) "
        f"FROM {table} t LEFT JOIN ("
        f"SELECT record_id, MIN(quarantined_at) AS first_at, "
        f"arg_min(original_source_type, quarantined_at) AS orig "
        f"FROM quarantine_log WHERE record_type=? GROUP BY record_id"
        f") q ON q.record_id = t.{id_col} "
        f"WHERE t.recorded_at <= ?) "
    )
    return cte, name, [known_at, rtype, known_at]


def isolation_clause(environment: str | None, exclude_fixtures: bool = True, alias: str = "") -> tuple[str, list[Any]]:
    """SQL predicate implementing source-type / environment isolation.

    - PUBLIC_OBSERVATION: always visible (no account scope).
    - LIVE_ACTUAL: only when environment == "live" (and the row was written for live).
    - PAPER_ACTUAL: only when environment == "paper" (and the row was written for paper).
    - Research / fixture types: only when exclude_fixtures is False (scoped to the
      requested environment's rows when one is given).
    - environment omitted: account-scoped types are never returned (fail closed).
    """
    a = f"{alias}." if alias else ""
    parts = [f"{a}source_type='PUBLIC_OBSERVATION'"]
    params: list[Any] = []
    for st, env in ENVIRONMENT_BOUND_SOURCE_TYPES.items():
        if environment == env:
            parts.append(f"({a}source_type=? AND {a}environment=?)")
            params += [st, env]
    if not exclude_fixtures:
        excluded = sorted(NON_OPERATIONAL_SOURCE_TYPES)
        clause = f"{a}source_type IN ({','.join('?' * len(excluded))})"
        params += excluded
        if environment:
            clause = f"({clause} AND {a}environment=?)"
            params.append(environment)
        parts.append(clause)
    return "(" + " OR ".join(parts) + ")", params


def isolation_description(environment: str | None, exclude_fixtures: bool = True) -> dict[str, Any]:
    """Human/machine-readable description of the isolation applied to a read."""
    allowed = [SourceType.PUBLIC_OBSERVATION.value]
    for st, env in ENVIRONMENT_BOUND_SOURCE_TYPES.items():
        if environment == env:
            allowed.append(st)
    if not exclude_fixtures:
        allowed += sorted(NON_OPERATIONAL_SOURCE_TYPES)
    desc: dict[str, Any] = {
        "environment": environment,
        "source_types": allowed,
        "public_only": environment not in ENVIRONMENT_BOUND_SOURCE_TYPES.values(),
    }
    if not environment:
        desc["note"] = (
            "environment not specified: only PUBLIC_OBSERVATION records returned (fail closed). "
            "Pass environment=paper or environment=live for account-scoped records."
        )
    elif environment not in ENVIRONMENT_BOUND_SOURCE_TYPES.values():
        desc["note"] = (
            f"environment={environment!r} is not a trading environment (paper|live): "
            "only PUBLIC_OBSERVATION records returned."
        )
    return desc
