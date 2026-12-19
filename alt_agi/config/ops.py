"""Ops group: alert lifecycle (Alertmanager webhook, worker alerts)."""

from __future__ import annotations

from pydantic import BaseModel, Field


class OpsSettings(BaseModel):
    # Ops alerts (POST /v1/ops/alerts/{webhook,worker}, GET /v1/ops/alerts). Who may post is
    # MONITORING_PRINCIPALS / WORKER_ALERT_PRINCIPALS (auth group).
    ALERT_EVENT_RETENTION_DAYS: int = Field(default=30, ge=0)  # ops_alert_events rows (every notification); 0 = keep
    ALERT_RESOLVED_RETENTION_DAYS: int = Field(default=30, ge=0)  # resolved ops_alerts rows; 0 = keep
    WORKER_ALERT_TTL_MINUTES: int = Field(default=60, ge=1)  # worker alert auto-resolves unless repeated
    # Worker-alert senders whose alerts are INFRASTRUCTURE (team=infra: alt-infra's HolmesGPT
    # investigates them, never Hermes); every other worker alert is team=domain.
    INFRA_WORKER_ALERT_PRINCIPALS: str = "db-maintenance"
    MONITORING_HEARTBEAT_STALE_SECONDS: int = Field(default=600, ge=1)  # Watchdog heartbeat stale after
    # Alertmanager route repeat_interval: a firing alert not re-notified within 3x this is
    # resolved as "stale" (lost resolve notification).
    ALERTMANAGER_REPEAT_INTERVAL_SECONDS: int = Field(default=4 * 3600, ge=60)

    @property
    def infra_worker_alert_principals(self) -> frozenset[str]:
        return frozenset(n.strip() for n in (self.INFRA_WORKER_ALERT_PRINCIPALS or "").split(",") if n.strip())
