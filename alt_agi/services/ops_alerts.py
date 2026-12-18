"""Ops alert use cases (Alertmanager webhook, worker alerts, the UI list).

The storage / dedup / SSE logic lives in ``alt_agi.ops.alerts``; this module holds the
caller rules: which principals may post (``*_PRINCIPALS``), the environment a worker
alert is stamped with, and the 422s for unusable inputs.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from alt_agi.config.roles import Role, role_registry
from alt_agi.contracts.errors import ValidationFailed
from alt_agi.ops import alerts as alerts_mod
from alt_agi.ops.alerts import AlertmanagerWebhook, WorkerAlert
from alt_agi.services.principals import Principal, enforce_environment, require_named_principal
from alt_agi.storage.duckdb_database import get_duck


async def ingest_alertmanager(payload: AlertmanagerWebhook, principal: Principal) -> dict[str, Any]:
    require_named_principal(principal, role_registry().names(Role.MONITORING), "MONITORING_PRINCIPALS")
    return await alerts_mod.ingest_alertmanager(get_duck(), payload, received_by=principal.name)


def worker_alert_environment(principal: Principal, payload: WorkerAlert) -> str | None:
    """The account environment the alert is stored under.

    A worker restricted to paper may not raise alerts tagged for live (403); a restricted
    principal may not create environment-neutral alerts (visible to all) — its single
    allowed account environment is stamped, 422 ENVIRONMENT_REQUIRED if it has several."""
    env = alerts_mod._account_env(payload.environment)
    enforce_environment(principal, env)
    if principal.environments is None or env is not None:
        return env
    allowed = sorted(e for e in principal.environments if e in alerts_mod.ACCOUNT_ENVIRONMENTS)
    if len(allowed) != 1:
        raise ValidationFailed(
            detail={
                "error": "ENVIRONMENT_REQUIRED",
                "detail": f"environment must be one of {allowed} for this principal",
            },
        )
    return allowed[0]


async def ingest_worker_alert(payload: WorkerAlert, principal: Principal) -> dict[str, Any]:
    require_named_principal(principal, role_registry().names(Role.WORKER_ALERT), "WORKER_ALERT_PRINCIPALS")
    env = worker_alert_environment(principal, payload)
    try:
        return await alerts_mod.ingest_worker(get_duck(), payload, received_by=principal.name, environment=env)
    except ValueError as exc:
        raise ValidationFailed(detail=str(exc)) from None


async def list_alerts(
    principal: Principal, *, status: str, severity: str | None, since: datetime | None, limit: int
) -> dict[str, Any]:
    if since is not None and since.tzinfo is None:
        raise ValidationFailed(detail="since must be timezone-aware")
    severities = [s.strip().lower() for s in severity.split(",") if s.strip()] if severity else None
    return await alerts_mod.summary(
        get_duck(), environments=principal.environments, status=status, severities=severities, since=since, limit=limit
    )
