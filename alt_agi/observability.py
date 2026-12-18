"""alt-agi domain metrics for Prometheus (exported on GET /metrics).

prometheus-fastapi-instrumentator serves the default ``prometheus_client``
registry, so everything registered here appears on /metrics automatically.

Two kinds of metrics:

1. Push-style, updated by the code that observes the event:
   - ``altagi_provider_requests_total{provider,outcome}`` — every upstream call.
   - ``altagi_pipeline_job_last_success_timestamp_seconds{task}`` and
     ``altagi_pipeline_job_consecutive_failures{task}`` — premarket hooks. (``task``,
     not ``job``: Prometheus reserves ``job`` for the scrape target.)
   - freshness gauges (``altagi_record_age_seconds{type}``,
     ``altagi_expected_record_missing{type}``, ``altagi_expected_record_late{type}``,
     ``altagi_trading_session_today``) set by ``alt_agi.ops.freshness``.
   - ``altagi_db_table_rows{table}`` / ``altagi_db_row_threshold`` refreshed by the
     freshness monitor loop.

2. Read-at-scrape (custom collector), cheap in-memory reads only:
   - pipeline status from ``alt_agi.pipeline.runner`` (snapshot-chain last success,
     consecutive error streak, error total, enabled flag);
   - kill-switch state from the risk module's read-through cache;
   - newest backup timestamp from the backup directory manifests.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, time as dtime, timedelta, UTC
from typing import Any
from collections.abc import Iterable

from prometheus_client import REGISTRY, Counter, Gauge
from prometheus_client.core import GaugeMetricFamily

from alt_agi.runtime import get_runtime

logger = logging.getLogger(__name__)


def _get_or_create(cls, name: str, doc: str, labels: tuple[str, ...] = ()):
    """Idempotent metric creation (module reloads in tests must not raise)."""
    existing = REGISTRY._names_to_collectors.get(name)  # noqa: SLF001
    if existing is None and cls is Counter:
        existing = REGISTRY._names_to_collectors.get(f"{name}_total")  # noqa: SLF001
    if existing is not None:
        return existing
    return cls(name, doc, labels)


PROVIDER_REQUESTS = _get_or_create(
    Counter,
    "altagi_provider_requests",
    "Upstream public-data provider calls by outcome (ok|error)",
    ("provider", "outcome"),
)
JOB_LAST_SUCCESS = _get_or_create(
    Gauge,
    "altagi_pipeline_job_last_success_timestamp_seconds",
    "Unix time of the last successful run of a pipeline task",
    ("task",),
)
JOB_CONSECUTIVE_FAILURES = _get_or_create(
    Gauge,
    "altagi_pipeline_job_consecutive_failures",
    "Consecutive failed attempts of a pipeline task since its last success",
    ("task",),
)
RECORD_AGE = _get_or_create(
    Gauge,
    "altagi_record_age_seconds",
    "Age of the newest expected record for today's ET session (-1 = none)",
    ("type",),
)
RECORD_MISSING = _get_or_create(
    Gauge,
    "altagi_expected_record_missing",
    "1 when an expected record is past its deadline and absent on a trading day",
    ("type",),
)
RECORD_LATE = _get_or_create(
    Gauge,
    "altagi_expected_record_late",
    "1 when an expected record arrived after its deadline (or is DEGRADED)",
    ("type",),
)
TRADING_SESSION_TODAY = _get_or_create(
    Gauge,
    "altagi_trading_session_today",
    "1 when today's ET date is an NYSE trading day",
)
FRESHNESS_LAST_EVAL = _get_or_create(
    Gauge,
    "altagi_freshness_last_evaluation_timestamp_seconds",
    "Unix time the freshness evaluation last ran",
)
DB_TABLE_ROWS = _get_or_create(
    Gauge,
    "altagi_db_table_rows",
    "DuckDB row count per table (refreshed every minute)",
    ("table",),
)
DB_ROW_THRESHOLD = _get_or_create(
    Gauge,
    "altagi_db_row_threshold",
    "Configured ALT_AGI_DB_ALERT_ROW_THRESHOLD",
)
DB_FILE_SIZE = _get_or_create(
    Gauge,
    "altagi_db_file_size_bytes",
    "DuckDB file + WAL size in bytes (refreshed every minute)",
)
DB_VOLUME_SIZE = _get_or_create(
    Gauge,
    "altagi_db_volume_size_bytes",
    "Size of the DuckDB volume (ALT_AGI_DB_VOLUME_SIZE_BYTES, else the filesystem total)",
)
DB_VOLUME_FREE = _get_or_create(
    Gauge,
    "altagi_db_volume_free_bytes",
    "Free bytes on the filesystem holding the DuckDB file",
)
PURGE_DELETED = _get_or_create(
    Counter,
    "altagi_purge_deleted_rows",
    "Rows deleted by the scheduled retention purge",
    ("category",),
)
PURGE_RUNS = _get_or_create(
    Counter,
    "altagi_purge_runs",
    "Scheduled retention purge runs by outcome",
    ("outcome",),
)
PURGE_LAST_SUCCESS = _get_or_create(
    Gauge,
    "altagi_purge_last_success_timestamp_seconds",
    "Unix time the scheduled purge last succeeded",
)

# ── agent tier (advisory, off the order path) ────────────────────────────────
AGENT_GATEWAY_UP = _get_or_create(
    Gauge,
    "altagi_agent_gateway_up",
    "1 when the agent gateway answered GET /v1/models with 2xx on the last probe",
)
AGENT_TIER_REQUIRED = _get_or_create(
    Gauge,
    "altagi_agent_tier_required",
    "1 when the agent tier is mandatory (AGENT_REQUIRED)",
)
AGENT_GATEWAY_UP.set(0)
AGENT_RUNS = _get_or_create(
    Counter,
    "altagi_agent_runs",
    "Agent runs that reached a terminal status, by status (skipped = never submitted)",
    ("status",),
)
AGENT_TOKENS = _get_or_create(Counter, "altagi_agent_tokens", "LLM tokens used by finished agent runs")
BACKEND_DECISION_IMPORTS = _get_or_create(
    Counter,
    "altagi_backend_decision_imports",
    "Best-effort post-close DECISION (decision attribution) imports by outcome "
    "(stored, exists, empty, unavailable, error)",
    ("outcome",),
)
PIPELINE_TRANSPORT_MISMATCHES = _get_or_create(
    Counter,
    "altagi_pipeline_transport_mismatches",
    "PIPELINE_TRANSPORT=both: calls whose in-process result differed from the "
    "authoritative HTTP result, by method and route template",
    ("method", "route"),
)
AGENT_OVER_TOKEN_CAP = _get_or_create(
    Counter,
    "altagi_agent_runs_over_token_cap",
    "Agent runs whose usage exceeded AGENT_MAX_TOKENS_PER_RUN",
)
AGENT_BUDGET_SKIPS = _get_or_create(
    Counter,
    "altagi_agent_budget_skips",
    "Agent runs refused/skipped because the daily token budget could not fit one more run",
    ("trigger",),
)
AGENT_BUDGET_EXHAUSTED = _get_or_create(
    Gauge,
    "altagi_agent_budget_exhausted",
    "1 when today's remaining token budget cannot fit one more run (AGENT_MAX_TOKENS_PER_RUN)",
)
AGENT_FINDINGS = _get_or_create(
    Gauge,
    "altagi_agent_findings_total",
    "Agent findings (deduplicated) by review status (open|confirmed|rejected|actioned|duplicate)",
    ("status",),
)
AGENT_FINDINGS_OLDEST_OPEN_AGE = _get_or_create(
    Gauge,
    "altagi_agent_findings_oldest_open_age_seconds",
    "Age of the oldest unreviewed (open) agent finding; 0 when none",
)
AGENT_SCHEDULED_MISSING = _get_or_create(
    Gauge,
    "altagi_agent_scheduled_run_missing",
    "1 when a scheduled agent run has not started 30 min after its slot on a trading day",
    ("skill",),
)
AGENT_SCHEDULED_FAILED = _get_or_create(
    Gauge,
    "altagi_agent_scheduled_run_failed",
    "1 when today's scheduled agent run finished without a verified completion",
    ("skill",),
)
AGENT_VALUE_VERDICT = _get_or_create(
    Gauge,
    "altagi_agent_value_verdict",
    "1 for the current autonomous value verdict (COLLECTING|VALUE_SHOWN|NO_VALUE_YET), 0 for the others",
    ("verdict",),
)
AGENT_CONFIRMED_DEFECTS = _get_or_create(
    Gauge,
    "altagi_agent_confirmed_defects",
    "Agent defects confirmed automatically (auto-filed issue closed as completed) in the assessment window",
)
AGENT_ESCALATIONS_PENDING = _get_or_create(
    Gauge,
    "altagi_agent_escalations_pending",
    "Defect findings eligible for automatic escalation with no GitHub issue recorded yet",
)
AGENT_ESCALATIONS_OLDEST_PENDING_AGE = _get_or_create(
    Gauge,
    "altagi_agent_escalations_oldest_pending_age_seconds",
    "Age of the oldest eligible-but-unfiled escalation; 0 when none (issue filer not running?)",
)
AGENT_BUDGET_REMAINING = _get_or_create(
    Gauge,
    "altagi_agent_budget_remaining_tokens",
    "AGENT_DAILY_TOKEN_BUDGET minus tokens used by agent runs started today (ET)",
)

# ── ops alerts (POST /v1/ops/alerts/*) ───────────────────────────────────────
OPS_ALERTS_FIRING = _get_or_create(
    Gauge,
    "altagi_ops_alerts_firing",
    "Firing ops alerts stored in alt-agi (Alertmanager + worker; Watchdog excluded), by severity",
    ("severity",),
)


@dataclass
class JobHealthState:
    """Consecutive-failure counts per background job and the Watchdog heartbeat — the
    process state behind the job / heartbeat gauges (on ``alt_agi.runtime.AppRuntime``)."""

    failures: dict[str, int] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)
    monitoring_heartbeat_unix: float | None = None


def job_health() -> JobHealthState:
    return get_runtime().slot(JobHealthState)


def set_monitoring_heartbeat(ts: float | None) -> None:
    job_health().monitoring_heartbeat_unix = ts


def _monitoring_heartbeat_age() -> float:
    ts = job_health().monitoring_heartbeat_unix
    return -1.0 if ts is None else max(time.time() - ts, 0.0)


MONITORING_HEARTBEAT_AGE = _get_or_create(
    Gauge,
    "altagi_monitoring_heartbeat_age_seconds",
    "Seconds since the last Alertmanager Watchdog notification (-1 = never received)",
)
MONITORING_HEARTBEAT_AGE.set_function(_monitoring_heartbeat_age)


def inc_metric(metric, amount: float = 1, **labels: str) -> None:
    """Increment a counter without ever breaking the caller."""
    try:
        (metric.labels(**labels) if labels else metric).inc(amount)
    except Exception:
        pass


def record_provider_call(provider: str, *, ok: bool) -> None:
    try:
        PROVIDER_REQUESTS.labels(provider=provider, outcome="ok" if ok else "error").inc()
    except Exception:  # metrics must never break a data path
        pass


def mark_job_success(job: str) -> None:
    jh = job_health()
    with jh.lock:
        jh.failures[job] = 0
    JOB_LAST_SUCCESS.labels(task=job).set(time.time())
    JOB_CONSECUTIVE_FAILURES.labels(task=job).set(0)


def mark_job_failure(job: str) -> None:
    jh = job_health()
    with jh.lock:
        jh.failures[job] = jh.failures.get(job, 0) + 1
        n = jh.failures[job]
    JOB_CONSECUTIVE_FAILURES.labels(task=job).set(n)


def reset_job_failures(job: str) -> None:
    """Zero a job's consecutive-failure count (session boundary) without faking a success."""
    jh = job_health()
    with jh.lock:
        had = job in jh.failures
        jh.failures[job] = 0
    if had:
        JOB_CONSECUTIVE_FAILURES.labels(task=job).set(0)


def _iso_to_unix(value: Any) -> float | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


class _StateCollector:
    """Reads in-memory state at scrape time — no DB or network access."""

    def describe(self) -> Iterable:  # avoid collect() at registration time
        return []

    def collect(self) -> Iterable:
        yield from self._pipeline()
        yield from self._kill_switch()
        yield from self._backup()

    @staticmethod
    def _pipeline() -> Iterable:
        try:
            from alt_agi.pipeline import runner  # noqa: PLC0415

            status = runner.get_status()
            runs = list(runner.state().run_log)
        except Exception:
            return
        enabled = GaugeMetricFamily("altagi_pipeline_enabled", "1 when the pipeline loop is running")
        enabled.add_metric([], 1.0 if status.get("enabled") else 0.0)
        yield enabled

        errors = GaugeMetricFamily("altagi_pipeline_errors", "Pipeline errors since process start")
        errors.add_metric([], float(status.get("total_errors") or 0))
        yield errors

        # The error streak is per ET session: runs of an earlier session never count,
        # so a failing evening cannot keep the alert firing into the next premarket.
        try:
            from alt_agi.market_calendar import session_date_et  # noqa: PLC0415

            today = session_date_et()
        except Exception:
            today = None
        streak = 0
        last_ok: float | None = None
        counting = True
        for entry in reversed(runs):
            st = entry.get("status")
            if st == "complete":
                last_ok = _iso_to_unix(entry.get("completed_at"))
                break
            if counting and today is not None and entry.get("session_date") != today:
                counting = False
            if counting and st in ("error", "timeout"):
                streak += 1
        g = GaugeMetricFamily(
            "altagi_pipeline_consecutive_errors",
            "Snapshot skill-chain runs that failed (error/timeout) since the last complete run",
        )
        g.add_metric([], float(streak))
        yield g
        if last_ok is not None:
            ts = GaugeMetricFamily(
                "altagi_pipeline_last_success_timestamp_seconds",
                "Unix time the snapshot skill chain last completed",
            )
            ts.add_metric([], last_ok)
            yield ts

    @staticmethod
    def _kill_switch() -> Iterable:
        try:
            from alt_agi.services import risk  # noqa: PLC0415

            state = risk.cached_state()
        except Exception:
            return
        if not state:
            return
        g = GaugeMetricFamily("altagi_kill_switch_halted", "1 when the persisted kill switch halts trading")
        g.add_metric([], 0.0 if state.get("trading_allowed", True) else 1.0)
        yield g

    @staticmethod
    def _backup() -> Iterable:
        try:
            from alt_agi.config import settings  # noqa: PLC0415

            if not settings.BACKUP_SCHEDULE_ENABLED or settings.db_url == ":memory:":
                return
            newest = newest_backup_timestamp(settings.BACKUP_DIR)
        except Exception:
            return
        enabled = GaugeMetricFamily("altagi_backup_configured", "1 when scheduled backups are enabled")
        enabled.add_metric([], 1.0)
        yield enabled
        slot = last_scheduled_backup(datetime.now(UTC), settings.BACKUP_SCHEDULE_TIME_ET)
        if slot is not None:
            sg = GaugeMetricFamily(
                "altagi_backup_last_scheduled_timestamp_seconds",
                "Unix time of the most recent scheduled backup slot (trading days, BACKUP_SCHEDULE_TIME_ET)",
            )
            sg.add_metric([], slot)
            yield sg
        if newest is not None:
            g = GaugeMetricFamily(
                "altagi_backup_last_success_timestamp_seconds",
                "Unix time of the newest completed backup (manifest created_at)",
            )
            g.add_metric([], newest)
            yield g


def last_scheduled_backup(now: datetime, at_et: str) -> float | None:
    """Most recent past backup slot: ``at_et`` (HH:MM ET) on a trading day, at or before ``now``."""
    from alt_agi.market_calendar import ET, is_trading_day  # noqa: PLC0415

    try:
        hh, mm = (int(x) for x in at_et.split(":", 1))
    except ValueError:
        return None
    local = now.astimezone(ET)
    d = local.date()
    for _ in range(15):
        slot = datetime.combine(d, dtime(hh, mm), tzinfo=ET)
        if slot <= local and is_trading_day(d):
            return slot.timestamp()
        d -= timedelta(days=1)
    return None


def newest_backup_timestamp(backup_dir: str) -> float | None:
    """created_at of the newest completed backup — O(#dirs), no recursive size walk."""
    import json  # noqa: PLC0415
    from pathlib import Path  # noqa: PLC0415

    from alt_agi.storage.backup import _NAME_RE, MANIFEST  # noqa: PLC0415

    root = Path(backup_dir)
    if not root.is_dir():
        return None
    for d in sorted(
        (p for p in root.iterdir() if p.is_dir() and _NAME_RE.match(p.name)), key=lambda p: p.name, reverse=True
    ):
        try:
            ts = _iso_to_unix(json.loads((d / MANIFEST).read_text()).get("created_at"))
        except (OSError, ValueError):
            continue
        if ts is not None:
            return ts
    return None


_collector_registered = False


def register_state_collector() -> None:
    global _collector_registered
    if _collector_registered:
        return
    try:
        REGISTRY.register(_StateCollector())
    except ValueError:
        pass
    _collector_registered = True


register_state_collector()
