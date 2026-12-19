"""Ops alerts: Alertmanager webhook v4 + worker (Slack-compatible) alerts → DuckDB + SSE.

Two inbound paths, both stored in ``ops_alerts`` (current state per fingerprint) and the
``ops_alert_events`` notification log (storage/ops_alerts.py):

- **Alertmanager** (``POST /v1/ops/alerts/webhook``, MONITORING_PRINCIPALS): webhook
  payload version "4". Each alert is upserted by its Alertmanager fingerprint; the
  ``Watchdog`` alert (always firing by design) only refreshes the monitoring heartbeat.
- **Worker** (``POST /v1/ops/alerts/worker``, WORKER_ALERT_PRINCIPALS): the exact JSON that
  alt-backend ``app/alerting.py:notify`` posts — ``text``, ``event``, ``severity``,
  ``environment`` plus every extra keyword field stringified (e.g. ``symbol``).
  Fingerprint = sha256(source, event key = event:severity:symbol:environment, the
  sender's throttle key); the latest message is the summary. A worker alert is firing and
  auto-resolves ``WORKER_ALERT_TTL_MINUTES`` after its last notification unless repeated
  (a repeat inside that window is deduplicated and extends it).

Environment: alerts are ops data and environment-neutral by default (visible to every
read principal). An alert that names an account environment — the worker's
``environment`` field, or an Alertmanager ``environment`` label — of ``paper`` / ``live``
carries it, and principals with an ``environments`` list only see neutral alerts and
alerts in their environments (GET and the ``ops_alert`` SSE event).
"""

from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timedelta, UTC
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from alt_agi import events as event_bus
from alt_agi import observability
from alt_agi.config import settings
from alt_agi.ops import agent_bridge
from alt_agi.storage.ops_alerts import OpsAlertRepo

logger = logging.getLogger(__name__)

ACCOUNT_ENVIRONMENTS = ("paper", "live")
WATCHDOG = "Watchdog"
# A firing Alertmanager alert not re-notified within this many repeat_intervals is
# resolved as stale (its resolve notification was lost).
ALERTMANAGER_STALE_FACTOR = 3
_KNOWN_SEVERITIES = ("critical", "warning", "info")
_MAX_STR = 4096


def _now() -> datetime:
    return datetime.now(UTC)


def _clip(v: str | None, n: int = _MAX_STR) -> str | None:
    return v[:n] if isinstance(v, str) else v


def _severity(raw: str | None) -> str:
    s = (raw or "").strip().lower()[:32]
    return s or "unknown"


def _account_env(raw: Any) -> str | None:
    s = str(raw or "").strip().lower()
    return s if s in ACCOUNT_ENVIRONMENTS else None


# ── Alertmanager webhook v4 ──────────────────────────────────────────────────

_ZERO_TIME_YEAR = 1970  # Alertmanager sends 0001-01-01T00:00:00Z for "no end"


class AlertmanagerAlert(BaseModel):
    model_config = ConfigDict(extra="ignore")
    status: Literal["firing", "resolved"]
    labels: dict[str, str] = Field(..., max_length=128)
    annotations: dict[str, str] = Field(default_factory=dict, max_length=128)
    startsAt: datetime
    endsAt: datetime | None = None
    generatorURL: str = Field("", max_length=_MAX_STR)
    fingerprint: str = Field(..., min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$")

    @field_validator("labels")
    @classmethod
    def _alertname(cls, v: dict[str, str]) -> dict[str, str]:
        if not (v.get("alertname") or "").strip():
            raise ValueError("labels.alertname is required")
        return v

    @field_validator("labels", "annotations")
    @classmethod
    def _bounded_values(cls, v: dict[str, str]) -> dict[str, str]:
        """Bound every key/value (only the 2 MiB body cap applied before)."""
        for k, val in v.items():
            if len(k) > 256 or len(val) > _MAX_STR:
                raise ValueError(f"label/annotation {k[:64]!r} exceeds the size limit")
        return v

    @field_validator("startsAt", "endsAt")
    @classmethod
    def _tz(cls, v: datetime | None) -> datetime | None:
        if v is None:
            return None
        if v.tzinfo is None:
            raise ValueError("timestamps must be timezone-aware")
        return None if v.year < _ZERO_TIME_YEAR else v.astimezone(UTC)


class AlertmanagerWebhook(BaseModel):
    """Alertmanager webhook_config payload (version "4"). Unknown top-level/alert keys are
    ignored (forward compatible); every known field is type-checked."""

    model_config = ConfigDict(extra="ignore")
    version: Literal["4"]
    groupKey: str = Field(..., max_length=_MAX_STR)
    truncatedAlerts: int = Field(0, ge=0)
    status: Literal["firing", "resolved"]
    receiver: str = Field("", max_length=256)
    groupLabels: dict[str, str] = Field(default_factory=dict)
    commonLabels: dict[str, str] = Field(default_factory=dict)
    commonAnnotations: dict[str, str] = Field(default_factory=dict)
    externalURL: str = Field("", max_length=_MAX_STR)
    alerts: list[AlertmanagerAlert] = Field(..., min_length=1, max_length=1000)


# ── Worker (alt-backend app/alerting.py) ─────────────────────────────────────


class WorkerAlert(BaseModel):
    """alt-backend ``notify(event, message, severity="critical", **fields)`` payload:
    ``{"text", "event", "severity", "environment", **{k: str(v) for k, v in fields}}``."""

    model_config = ConfigDict(extra="allow")
    text: str = Field(..., min_length=1, max_length=_MAX_STR)
    event: str = Field(..., min_length=1, max_length=128)
    severity: str = Field("critical", min_length=1, max_length=32)
    environment: str | None = Field(None, max_length=64)

    @field_validator("*", mode="before")
    @classmethod
    def _strip(cls, v: Any) -> Any:
        return v.strip() if isinstance(v, str) else v

    def fields(self) -> dict[str, str]:
        extra = self.model_extra or {}
        out: dict[str, str] = {}
        for k, v in extra.items():
            if not isinstance(v, (str, int, float, bool)) or len(str(k)) > 64:
                raise ValueError(f"worker alert field {k!r} must be a scalar")
            out[str(k)] = str(v)[:512]
        if len(out) > 32:
            raise ValueError("too many worker alert fields (max 32)")
        return out


def worker_message(alert: WorkerAlert, fields: dict[str, str]) -> str:
    """The ``message`` argument of notify(), recovered from ``text`` (the sender formats
    ``[SEV] altoguarda/<env> <event>: <message> (<k=v ...>)``); falls back to ``text``."""
    text = alert.text
    prefix = f"[{alert.severity.upper()}] altoguarda/{alert.environment or 'paper'} {alert.event}: "
    if text.startswith(prefix):
        text = text[len(prefix) :]
    detail = " ".join(f"{k}={v}" for k, v in sorted(fields.items()))
    if detail and text.endswith(f" ({detail})"):
        text = text[: -len(f" ({detail})")]
    return text or alert.text


def worker_fingerprint(alert: WorkerAlert, fields: dict[str, str], environment: str | None = None) -> str:
    """sha256(source, event key) where the event key mirrors the sender's throttle key
    (event:severity:symbol) plus the environment, so paper and live never collide. The
    (variable) message is not part of it: the latest message is kept as the summary."""
    env = environment if environment is not None else (alert.environment or "")
    key = f"{alert.event}:{_severity(alert.severity)}:{fields.get('symbol', '')}:{env}"
    return "worker:" + hashlib.sha256(f"worker\x00{key}".encode()).hexdigest()


# ── Ingest ───────────────────────────────────────────────────────────────────


def _sse(alert: dict[str, Any]) -> None:
    data = {
        k: alert.get(k)
        for k in (
            "fingerprint",
            "source",
            "alertname",
            "severity",
            "status",
            "summary",
            "starts_at",
            "ends_at",
            "last_seen",
            "resolved_reason",
        )
    }
    if alert.get("environment"):
        data["environment"] = alert["environment"]  # filtered for env-restricted subscribers
    event_bus.publish_nowait("ops_alert", data)


async def ingest_alertmanager(db, payload: AlertmanagerWebhook, *, received_by: str) -> dict[str, Any]:
    repo = OpsAlertRepo(db)
    now = _now()
    rows: list[dict[str, Any]] = []
    heartbeats = 0
    for a in payload.alerts:
        raw = a.model_dump(mode="json")
        if a.labels["alertname"] == WATCHDOG:
            if a.status == "firing":
                heartbeats += 1
            await repo.record_heartbeat(
                source="alertmanager",
                received_by=received_by,
                now=now,
                payload=raw,
                group_key=payload.groupKey,
                beat=a.status == "firing",
            )
            continue
        rows.append(
            {
                "fingerprint": f"alertmanager:{a.fingerprint}",
                "source": "alertmanager",
                "alertname": _clip(a.labels["alertname"], 256),
                "severity": _severity(a.labels.get("severity")),
                "status": a.status,
                "environment": _account_env(a.labels.get("environment")),
                "labels": a.labels,
                "annotations": a.annotations,
                "summary": _clip(
                    a.annotations.get("summary") or a.annotations.get("description") or a.labels["alertname"]
                ),
                "starts_at": a.startsAt,
                "ends_at": a.endsAt if a.status == "resolved" else None,
                "payload": raw,
            }
        )
    results = await repo.upsert(rows, received_by=received_by, group_key=payload.groupKey, now=now) if rows else []
    for r in results:
        if r["changed"]:
            _sse(r["alert"])
            agent_bridge.maybe_forward(r["alert"])
    await refresh(db)
    return {
        "received": len(payload.alerts),
        "stored": len(results),
        "heartbeats": heartbeats,
        "changed": sum(1 for r in results if r["changed"]),
        "replays": sum(1 for r in results if r["replay"]),
        "ignored_out_of_order": sum(1 for r in results if r["ignored"]),
    }


async def ingest_worker(
    db, payload: WorkerAlert, *, received_by: str, environment: str | None = None
) -> dict[str, Any]:
    """``environment``: the account environment to record (the endpoint resolves it from
    the payload and the principal's environments list); defaults to the payload's."""
    fields = payload.fields()
    message = worker_message(payload, fields)
    env = environment if environment is not None else _account_env(payload.environment)
    fp = worker_fingerprint(payload, fields, env or payload.environment or "")
    now = _now()
    ttl = timedelta(minutes=settings.WORKER_ALERT_TTL_MINUTES)
    labels: dict[str, Any] = {"event": payload.event, "severity": _severity(payload.severity), **fields}
    labels["team"] = "infra" if received_by in settings.infra_worker_alert_principals else "domain"
    if env or payload.environment:
        labels["environment"] = env or payload.environment
    row = {
        "fingerprint": fp,
        "source": "worker",
        "alertname": payload.event,
        "severity": _severity(payload.severity),
        "status": "firing",
        "environment": env,
        "labels": labels,
        "annotations": {"message": message},
        "summary": payload.text,
        "starts_at": now,
        "ends_at": now + ttl,
        "payload": payload.model_dump(mode="json"),
    }
    [result] = await OpsAlertRepo(db).upsert(
        [row], received_by=received_by, group_key=None, now=now, refresh_window=ttl
    )
    if result["changed"]:
        _sse(result["alert"])
        agent_bridge.maybe_forward(result["alert"])
    await refresh(db)
    return {
        "fingerprint": fp,
        "status": result["alert"]["status"],
        "deduplicated": result["duplicate"],
        "auto_resolves_at": result["alert"]["ends_at"],
    }


# ── State / monitoring ───────────────────────────────────────────────────────


def monitoring_status(heartbeat: datetime | None, now: datetime | None = None) -> dict[str, Any]:
    now = now or _now()
    stale_after = settings.MONITORING_HEARTBEAT_STALE_SECONDS
    if heartbeat is None:
        return {
            "heartbeat_at": None,
            "age_seconds": None,
            "healthy": False,
            "status": "never",
            "stale_after_seconds": stale_after,
        }
    age = max((now - heartbeat).total_seconds(), 0.0)
    healthy = age <= stale_after
    return {
        "heartbeat_at": heartbeat.astimezone(UTC).isoformat(),
        "age_seconds": round(age, 1),
        "healthy": healthy,
        "status": "ok" if healthy else "stale",
        "stale_after_seconds": stale_after,
    }


async def refresh(db) -> None:
    """Resolve expired worker alerts and stale Alertmanager alerts (SSE per alert) and
    refresh the Prometheus gauges. Runs in the 60 s monitor loop and after each ingest —
    never on read paths."""
    repo = OpsAlertRepo(db)
    now = _now()
    stale_after = timedelta(seconds=ALERTMANAGER_STALE_FACTOR * settings.ALERTMANAGER_REPEAT_INTERVAL_SECONDS)
    for alert in [
        *await repo.expire_worker_alerts(now),
        *await repo.expire_stale_alertmanager_alerts(now, stale_after),
    ]:
        _sse(alert)
    try:
        counts = await repo.firing_counts()
        observability.OPS_ALERTS_FIRING.clear()
        for sev in _KNOWN_SEVERITIES:
            observability.OPS_ALERTS_FIRING.labels(severity=sev).set(0)
        for sev, n in counts.items():
            observability.OPS_ALERTS_FIRING.labels(severity=sev).set(n)
        hb = await repo.heartbeat()
        observability.set_monitoring_heartbeat(hb.timestamp() if hb else None)
    except Exception as exc:  # metrics must never break ingestion
        logger.warning("ops alerts: gauge refresh failed: %s", exc)


async def summary(
    db,
    *,
    environments: frozenset[str] | None,
    status: str = "firing",
    severities: list[str] | None = None,
    since: datetime | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    repo = OpsAlertRepo(db)
    alerts = await repo.list(status=status, severities=severities, since=since, limit=limit, environments=environments)
    counts = await repo.firing_counts(environments)
    return {
        "monitoring": monitoring_status(await repo.heartbeat()),
        "alerts": alerts,
        "counts": {"firing_by_severity": counts, "firing_total": sum(counts.values()), "returned": len(alerts)},
    }
