"""Schema migration 12: agent_findings rebuilt: environment (from the producing run)
+ (kind, strategy, skill, hash) key.

Formerly ``storage/agent_findings.migration_12_rebuild_agent_findings``.

Frozen: copied verbatim from the code that introduced it; never edit — schema
changes are new migrations. Imports only the standard library, duckdb and
``alt_agi.storage.migrations._*`` helpers (tests/unit/test_migrations_frozen.py).
"""

from __future__ import annotations

import duckdb

VERSION = 12
DESCRIPTION = "agent_findings rebuilt: environment (from the producing run) + (kind, strategy, skill, hash) key"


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


_KEY_INDEX = (
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_findings_key "
    "ON agent_findings (kind, strategy_id, skill, statement_hash)"
)


def _create_indexes(conn: duckdb.DuckDBPyConnection) -> None:
    conn.execute(_KEY_INDEX)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_agent_findings_status ON agent_findings (status, created_at)")


def apply(conn: duckdb.DuckDBPyConnection) -> None:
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
