"""Schema migration 18: ops alerts — Alertmanager/worker alert state, notification log, monitoring heartbeat.

Formerly ``storage/ops_alerts.migration_18_ops_alerts``.

Frozen: copied verbatim from the code that introduced it; never edit — schema
changes are new migrations. Imports only the standard library, duckdb and
``alt_agi.storage.migrations._*`` helpers (tests/unit/test_migrations_frozen.py).
"""

from __future__ import annotations

import duckdb

VERSION = 18
DESCRIPTION = "ops alerts — Alertmanager/worker alert state, notification log, monitoring heartbeat"


def apply(conn: duckdb.DuckDBPyConnection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS ops_alerts (
            fingerprint        VARCHAR PRIMARY KEY,
            source             VARCHAR NOT NULL,      -- alertmanager | worker
            alertname          VARCHAR NOT NULL,
            severity           VARCHAR NOT NULL,
            status             VARCHAR NOT NULL,      -- firing | resolved
            environment        VARCHAR,               -- NULL = environment-neutral
            labels             JSON NOT NULL DEFAULT '{}',
            annotations        JSON NOT NULL DEFAULT '{}',
            summary            VARCHAR,
            starts_at          TIMESTAMPTZ,
            ends_at            TIMESTAMPTZ,           -- resolved: end; worker firing: auto-resolve time
            first_seen         TIMESTAMPTZ NOT NULL,
            last_seen          TIMESTAMPTZ NOT NULL,
            last_notified      TIMESTAMPTZ,           -- last state change (SSE ops_alert published)
            notification_count INTEGER NOT NULL DEFAULT 1,
            resolved_reason    VARCHAR                -- notified | ttl | stale (NULL while firing)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ops_alerts_status ON ops_alerts (status, last_seen)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS ops_alert_events (
            event_id     VARCHAR PRIMARY KEY,
            received_at  TIMESTAMPTZ NOT NULL,
            source       VARCHAR NOT NULL,
            fingerprint  VARCHAR NOT NULL,
            alertname    VARCHAR NOT NULL,
            severity     VARCHAR NOT NULL,
            status       VARCHAR NOT NULL,
            group_key    VARCHAR,
            received_by  VARCHAR NOT NULL,
            payload      JSON NOT NULL
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ops_alert_events_at ON ops_alert_events (received_at)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS ops_monitoring_heartbeat (
            source        VARCHAR PRIMARY KEY,
            heartbeat_at  TIMESTAMPTZ NOT NULL,
            received_by   VARCHAR NOT NULL
        )
    """)
