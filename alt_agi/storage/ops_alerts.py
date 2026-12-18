"""Ops alerts storage (migration 18): current alert state + notification log + heartbeat.

- ``ops_alerts`` — one row per alert fingerprint (``alertmanager:<fp>`` or
  ``worker:<sha256>``): the current state (firing|resolved) plus first/last seen.
- ``ops_alert_events`` — append-only log of every received notification (one row per
  alert entry). No code path updates its rows; the only delete is the retention purge
  (``ALERT_EVENT_RETENTION_DAYS``, ``purge_ops_alerts``).
- ``ops_monitoring_heartbeat`` — last Alertmanager ``Watchdog`` notification per source
  (the dead-man's switch: alerting itself is alive). Watchdog never becomes an alert row.

All methods run on the DuckDB writer thread via ``DuckDatabase.run_async``.
"""

from __future__ import annotations

import builtins

import json
import uuid
from datetime import datetime, timedelta, UTC
from typing import Any, cast

import duckdb

from alt_agi.storage.duckdb_database import DuckDatabase

OPS_ALERT_TABLES = ("ops_alerts", "ops_alert_events", "ops_monitoring_heartbeat")


def migration_18_ops_alerts(conn: duckdb.DuckDBPyConnection) -> None:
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


def _iso(v: Any) -> Any:
    return v.astimezone(UTC).isoformat() if isinstance(v, datetime) else v


def _loads(v: Any) -> Any:
    if isinstance(v, str):
        try:
            return json.loads(v)
        except ValueError:
            return v
    return v


_ALERT_COLS = (
    "fingerprint",
    "source",
    "alertname",
    "severity",
    "status",
    "environment",
    "labels",
    "annotations",
    "summary",
    "starts_at",
    "ends_at",
    "first_seen",
    "last_seen",
    "last_notified",
    "notification_count",
    "resolved_reason",
)


def _row(r: tuple) -> dict[str, Any]:
    d = {c: _iso(v) for c, v in zip(_ALERT_COLS, r)}
    d["labels"] = _loads(d["labels"]) or {}
    d["annotations"] = _loads(d["annotations"]) or {}
    return d


class OpsAlertRepo:
    def __init__(self, db: DuckDatabase) -> None:
        self._db = db

    async def upsert(
        self,
        alerts: list[dict[str, Any]],
        *,
        received_by: str,
        group_key: str | None,
        now: datetime,
        refresh_window: timedelta | None = None,
    ) -> list[dict[str, Any]]:
        """Apply notifications atomically; return one result per alert:
        ``{"alert": <row>, "changed": bool, "duplicate": bool}`` — changed = new, status flip or severity change
        (the caller publishes SSE only for those).

        Each input dict: fingerprint, source, alertname, severity, status, environment,
        labels, annotations, summary, starts_at, ends_at, payload.
        ``refresh_window`` (worker alerts): a repeat of a still-firing alert within the
        window is a duplicate — last_seen/ends_at are extended, nothing else changes.
        """

        def _do() -> list[dict[str, Any]]:
            conn = self._db._db
            out: list[dict[str, Any]] = []
            conn.execute("BEGIN")
            try:
                for a in alerts:
                    cur = conn.execute(
                        "SELECT status, severity, starts_at, ends_at, annotations FROM ops_alerts WHERE fingerprint = ?",
                        [a["fingerprint"]],
                    ).fetchone()
                    labels = json.dumps(a.get("labels") or {})
                    annotations = json.dumps(a.get("annotations") or {})
                    duplicate = ignored = replay = False
                    if cur is not None and refresh_window is None:
                        prev_status, _, prev_starts, prev_ends, prev_ann = cur
                        # Exact idempotent replay (Alertmanager repeat_interval re-send): same
                        # occurrence AND same annotations — changed annotations are an update.
                        replay = (
                            prev_status == a["status"]
                            and prev_starts == a.get("starts_at")
                            and prev_ends == a.get("ends_at")
                            and (_loads(prev_ann) or {}) == (a.get("annotations") or {})
                        )
                        # Out-of-order delivery: a firing notification for an occurrence that
                        # already resolved (startsAt <= stored endsAt) must not re-open it.
                        ignored = (
                            prev_status == "resolved"
                            and a["status"] == "firing"
                            and prev_ends is not None
                            and a.get("starts_at") is not None
                            and a["starts_at"] <= prev_ends
                        )
                    if not replay:
                        conn.execute(
                            "INSERT INTO ops_alert_events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            [
                                str(uuid.uuid4()),
                                now,
                                a["source"],
                                a["fingerprint"],
                                a["alertname"],
                                a["severity"],
                                a["status"],
                                group_key,
                                received_by,
                                json.dumps(a.get("payload") or {}, default=str)[:16384],
                            ],
                        )
                    if cur is None:
                        changed = True
                        # S608: column names from internal constants; values bound.
                        conn.execute(
                            f"INSERT INTO ops_alerts ({', '.join(_ALERT_COLS)}) "  # noqa: S608
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)",
                            [
                                a["fingerprint"],
                                a["source"],
                                a["alertname"],
                                a["severity"],
                                a["status"],
                                a.get("environment"),
                                labels,
                                annotations,
                                a.get("summary"),
                                a.get("starts_at"),
                                a.get("ends_at"),
                                now,
                                now,
                                now,
                                "notified" if a["status"] == "resolved" else None,
                            ],
                        )
                    elif ignored:
                        changed = False
                    elif replay:
                        changed = False
                        # Still seen: keeps the staleness sweep from resolving a live alert.
                        conn.execute(
                            "UPDATE ops_alerts SET last_seen = ?, "
                            "notification_count = notification_count + 1 WHERE fingerprint = ?",
                            [now, a["fingerprint"]],
                        )
                    else:
                        prev_status, prev_sev, _, prev_ends, _ = cur
                        duplicate = (
                            refresh_window is not None
                            and prev_status == "firing"
                            and a["status"] == "firing"
                            and prev_ends is not None
                            and prev_ends > now
                        )
                        # Re-fire after resolution (or, for TTL alerts, after the TTL lapsed
                        # but before the sweeper resolved it) restarts the alert.
                        refire = (
                            a["status"] == "firing"
                            and not duplicate
                            and (prev_status == "resolved" or refresh_window is not None)
                        )
                        changed = (not duplicate) and (
                            refire or prev_status != a["status"] or prev_sev != a["severity"]
                        )
                        take_start = refresh_window is None or refire
                        conn.execute(
                            "UPDATE ops_alerts SET severity = ?, status = ?, environment = ?, labels = ?, "
                            "annotations = ?, summary = ?, "
                            "starts_at = CASE WHEN ? OR starts_at IS NULL THEN ? ELSE starts_at END, "
                            "ends_at = ?, last_seen = ?, "
                            "last_notified = CASE WHEN ? THEN ? ELSE last_notified END, "
                            "notification_count = notification_count + 1, resolved_reason = ? "
                            "WHERE fingerprint = ?",
                            [
                                a["severity"],
                                a["status"],
                                a.get("environment"),
                                labels,
                                annotations,
                                a.get("summary"),
                                take_start,
                                a.get("starts_at"),
                                a.get("ends_at"),
                                now,
                                changed,
                                now,
                                "notified" if a["status"] == "resolved" else None,
                                a["fingerprint"],
                            ],
                        )
                    # S608: column names from internal constants; values bound.
                    row = conn.execute(
                        f"SELECT {', '.join(_ALERT_COLS)} FROM ops_alerts WHERE fingerprint = ?",  # noqa: S608
                        [a["fingerprint"]],
                    ).fetchone()
                    out.append(
                        {
                            "alert": _row(cast(tuple, row)),
                            "changed": changed,
                            "duplicate": duplicate,
                            "ignored": ignored,
                            "replay": replay,
                        }
                    )
                conn.execute("COMMIT")
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            return out

        return await self._db.run_async(_do)

    async def record_heartbeat(
        self,
        *,
        source: str,
        received_by: str,
        now: datetime,
        payload: dict[str, Any],
        group_key: str | None,
        beat: bool = True,
    ) -> None:
        """Log a Watchdog notification; ``beat`` (firing) also refreshes the heartbeat."""

        def _do() -> None:
            conn = self._db._db
            conn.execute("BEGIN")
            try:
                conn.execute(
                    "INSERT INTO ops_alert_events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [
                        str(uuid.uuid4()),
                        now,
                        source,
                        payload.get("fingerprint") or "watchdog",
                        "Watchdog",
                        "none",
                        payload.get("status") or "firing",
                        group_key,
                        received_by,
                        json.dumps(payload, default=str)[:16384],
                    ],
                )
                if beat:
                    conn.execute(
                        "INSERT OR REPLACE INTO ops_monitoring_heartbeat VALUES (?, ?, ?)", [source, now, received_by]
                    )
                conn.execute("COMMIT")
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
                raise

        await self._db.run_async(_do)

    async def heartbeat(self) -> datetime | None:
        def _do() -> datetime | None:
            row = self._db._db.execute("SELECT max(heartbeat_at) FROM ops_monitoring_heartbeat").fetchone()
            return row[0] if row else None

        return await self._db.run_async(_do)

    async def expire_worker_alerts(self, now: datetime) -> list[dict[str, Any]]:
        """Resolve firing worker alerts whose TTL (ends_at) has passed; returns the rows."""

        def _do() -> list[dict[str, Any]]:
            conn = self._db._db
            # S608: column names from internal constants; values bound.
            rows = conn.execute(
                f"UPDATE ops_alerts SET status = 'resolved', resolved_reason = 'ttl', last_notified = ? "  # noqa: S608
                "WHERE source = 'worker' AND status = 'firing' AND ends_at IS NOT NULL AND ends_at <= ? "
                f"RETURNING {', '.join(_ALERT_COLS)}",
                [now, now],
            ).fetchall()
            return [_row(r) for r in rows]

        return await self._db.run_async(_do)

    async def expire_stale_alertmanager_alerts(self, now: datetime, stale_after: timedelta) -> list[dict[str, Any]]:
        """Resolve firing Alertmanager alerts not re-notified within ``stale_after`` (a lost
        resolve notification must not leave an alert firing forever)."""
        cutoff = now - stale_after

        def _do() -> list[dict[str, Any]]:
            # S608: column names from internal constants; values bound.
            rows = self._db._db.execute(
                "UPDATE ops_alerts SET status = 'resolved', resolved_reason = 'stale', ends_at = ?, "  # noqa: S608
                "last_notified = ? WHERE source = 'alertmanager' AND status = 'firing' AND last_seen < ? "
                f"RETURNING {', '.join(_ALERT_COLS)}",
                [now, now, cutoff],
            ).fetchall()
            return [_row(r) for r in rows]

        return await self._db.run_async(_do)

    async def list(
        self,
        *,
        status: str = "firing",
        severities: builtins.list[str] | None = None,
        since: datetime | None = None,
        limit: int = 100,
        environments: frozenset[str] | None = None,
    ) -> builtins.list[dict[str, Any]]:
        where, params = self._filters(status, severities, since, environments)
        # S608: column names from internal constants; values bound.
        sql = (
            f"SELECT {', '.join(_ALERT_COLS)} FROM ops_alerts {where} "  # noqa: S608
            "ORDER BY (status = 'firing') DESC, last_seen DESC, fingerprint LIMIT ?"
        )

        def _do() -> list[dict[str, Any]]:
            return [_row(r) for r in self._db._db.execute(sql, [*params, limit]).fetchall()]

        return await self._db.run_async(_do)

    async def firing_counts(self, environments: frozenset[str] | None = None) -> dict[str, int]:
        where, params = self._filters("firing", None, None, environments)

        def _do() -> dict[str, int]:
            # S608: composed from fixed internal SQL fragments; every value is bound.
            rows = self._db._db.execute(
                f"SELECT severity, count(*) FROM ops_alerts {where} GROUP BY severity ORDER BY severity",  # noqa: S608
                params,
            ).fetchall()
            return {r[0]: int(r[1]) for r in rows}

        return await self._db.run_async(_do)

    @staticmethod
    def _filters(
        status: str, severities: builtins.list[str] | None, since: datetime | None, environments: frozenset[str] | None
    ) -> tuple[str, builtins.list[Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if status in ("firing", "resolved"):
            clauses.append("status = ?")
            params.append(status)
        if severities:
            clauses.append(f"severity IN ({', '.join('?' for _ in severities)})")
            params.extend(severities)
        if since is not None:
            clauses.append("last_seen >= ?")
            params.append(since)
        if environments is not None:
            # Environment-restricted principals: neutral alerts + their own environments.
            allowed = sorted(environments | {"public"})
            clauses.append(f"(environment IS NULL OR environment IN ({', '.join('?' for _ in allowed)}))")
            params.extend(allowed)
        return ("WHERE " + " AND ".join(clauses)) if clauses else "", params

    async def purge(
        self,
        *,
        event_retention_days: int | None,
        resolved_retention_days: int | None,
        dry_run: bool,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Delete notification-log rows and resolved alerts older than their windows
        (None disables a category). Firing alerts and the heartbeat are never purged."""
        now = now or datetime.now(UTC)
        ev_cut = now - timedelta(days=event_retention_days) if event_retention_days else None
        res_cut = now - timedelta(days=resolved_retention_days) if resolved_retention_days else None
        res_pred = "status = 'resolved' AND COALESCE(ends_at, last_seen) < ? AND last_seen < ?"

        def _do() -> dict[str, Any]:
            conn = self._db._db
            n_ev = (
                int(
                    cast(
                        tuple,
                        conn.execute(
                            "SELECT count(*) FROM ops_alert_events WHERE received_at < ?", [ev_cut]
                        ).fetchone(),
                    )[0]
                )
                if ev_cut
                else 0
            )
            n_res = (
                int(
                    cast(
                        tuple,
                        # S608: composed from fixed internal SQL fragments; every value is bound.
                        conn.execute(
                            f"SELECT count(*) FROM ops_alerts WHERE {res_pred}",  # noqa: S608
                            [res_cut, res_cut],
                        ).fetchone(),
                    )[0]
                )
                if res_cut
                else 0
            )
            total = n_ev + n_res
            disabled = [c for c, cut in (("ops_alert_events", ev_cut), ("ops_alerts_resolved", res_cut)) if cut is None]
            if dry_run:
                return {
                    "dry_run": True,
                    "ops_alert_events_eligible": n_ev,
                    "ops_alerts_resolved_eligible": n_res,
                    "total_eligible": total,
                    "deleted": 0,
                    "disabled_categories": disabled,
                }
            conn.execute("BEGIN")
            try:
                if ev_cut:
                    conn.execute("DELETE FROM ops_alert_events WHERE received_at < ?", [ev_cut])
                if res_cut:
                    # S608: composed from fixed internal SQL fragments; every value is bound.
                    conn.execute(f"DELETE FROM ops_alerts WHERE {res_pred}", [res_cut, res_cut])  # noqa: S608
                conn.execute("COMMIT")
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            return {
                "dry_run": False,
                "ops_alert_events_deleted": n_ev,
                "ops_alerts_resolved_deleted": n_res,
                "total_deleted": total,
                "disabled_categories": disabled,
            }

        return await self._db.run_async(_do)
