"""Operational endpoints — GET /v1/ops/freshness, ops alerts (/v1/ops/alerts*)."""
from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query

from alt_agi.api.auth import Principal, enforce_environment, require_named_principal, require_token
from alt_agi.api.ratelimit import ops_alerts_limit
from alt_agi.config import settings
from alt_agi.ops import alerts as alerts_mod
from alt_agi.ops.alerts import AlertmanagerWebhook, WorkerAlert
from alt_agi.ops.freshness import compute_freshness
from alt_agi.storage.duckdb_database import get_duck

router = APIRouter(prefix="/v1/ops", tags=["ops"])


@router.get("/freshness")
async def freshness(
    session_date: str | None = Query(None, description="YYYY-MM-DD ET; default = today's ET session"),
    _auth=Depends(require_token),
) -> dict:
    """Which expected premarket records exist for the session and whether they met their deadlines.

    Deadlines (ET): premarket regime 08:55, event calendar 09:00, premarket scan and
    late re-scan 09:28, eligibility 09:28, ranking within 5 min of each CANDIDATES
    snapshot. Status per check: OK | LATE | DEGRADED | MISSING | PENDING |
    NOT_EXPECTED (ranking without a snapshot) | NOT_A_SESSION (weekend/holiday).
    """
    if session_date is not None:
        try:
            date.fromisoformat(session_date)
        except ValueError:
            raise HTTPException(status_code=422, detail="session_date must be YYYY-MM-DD") from None
    return await compute_freshness(get_duck(), session_date)


# ── Ops alerts ────────────────────────────────────────────────────────────────

@router.post("/alerts/webhook", dependencies=[Depends(ops_alerts_limit)])
async def alertmanager_webhook(payload: AlertmanagerWebhook,
                               principal: Principal = Depends(require_token)) -> dict:
    """Alertmanager webhook receiver (``webhook_configs``, payload version "4").

    Only ALT_AGI_MONITORING_PRINCIPALS (a role principal confined to this endpoint and
    GET /metrics; configure ``http_config.authorization.credentials`` in Alertmanager).
    Each alert is upserted by fingerprint into the current alert state and appended to
    the notification log; ``alertname=Watchdog`` refreshes the monitoring heartbeat
    instead of being stored as a problem. State changes are pushed as ``ops_alert`` SSE
    events on /v1/session/stream.
    """
    require_named_principal(principal, settings.monitoring_principals, "MONITORING_PRINCIPALS")
    return await alerts_mod.ingest_alertmanager(get_duck(), payload, received_by=principal.name)


@router.post("/alerts/worker", dependencies=[Depends(ops_alerts_limit)])
async def worker_alert(payload: WorkerAlert, principal: Principal = Depends(require_token)) -> dict:
    """Worker alert (alt-backend ``app/alerting.py`` Slack-compatible JSON:
    ``text``, ``event``, ``severity``, ``environment`` + stringified extra fields such as
    ``symbol``). Read scope at the policy layer; only ALT_AGI_WORKER_ALERT_PRINCIPALS
    may call it. A principal with an ``environments`` list must name one of them
    (omitted/neutral → its single allowed environment is stamped, 422 if it has several).

    Fingerprint = sha256(source, event:severity:symbol:environment); latest message = summary. The alert is firing and
    auto-resolves ALT_AGI_WORKER_ALERT_TTL_MINUTES after its last notification; a repeat
    inside that window is deduplicated (``deduplicated: true``) and extends it.

    alt-backend's sender (app/alerting.py) sends ``Authorization: Bearer <its alt-agi token>``
    when the webhook is alt-agi itself (same origin); requests without a bearer get 401.
    """
    require_named_principal(principal, settings.worker_alert_principals, "WORKER_ALERT_PRINCIPALS")
    env = alerts_mod._account_env(payload.environment)
    # A worker restricted to paper may not raise alerts tagged for live (and vice versa).
    enforce_environment(principal, env)
    if principal.environments is not None and env is None:
        # A restricted principal may not create environment-neutral alerts (visible to all).
        allowed = sorted(e for e in principal.environments if e in alerts_mod.ACCOUNT_ENVIRONMENTS)
        if len(allowed) != 1:
            raise HTTPException(status_code=422, detail={
                "error": "ENVIRONMENT_REQUIRED",
                "detail": f"environment must be one of {allowed} for this principal"})
        env = allowed[0]
    try:
        return await alerts_mod.ingest_worker(get_duck(), payload, received_by=principal.name,
                                              environment=env)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


@router.get("/alerts", dependencies=[Depends(ops_alerts_limit)])
async def list_alerts(
    status: Literal["firing", "resolved", "all"] = Query("firing"),
    severity: str | None = Query(None, description="Comma-separated severities, e.g. critical,warning"),
    since: datetime | None = Query(None, description="ISO-8601 tz-aware; alerts last seen at/after"),
    limit: int = Query(100, ge=1, le=1000),
    principal: Principal = Depends(require_token),
) -> dict:
    """Stored ops alerts + monitoring heartbeat for the UI.

    ``monitoring.status``: ok (Watchdog heartbeat within
    ALT_AGI_MONITORING_HEARTBEAT_STALE_SECONDS) | stale | never. ``counts`` are firing
    alerts by severity (independent of the filters). Alerts are environment-neutral ops
    data; an alert tagged with an account environment (paper/live) is only returned to
    principals allowed that environment.
    """
    if since is not None and since.tzinfo is None:
        raise HTTPException(status_code=422, detail="since must be timezone-aware")
    severities = [s.strip().lower() for s in severity.split(",") if s.strip()] if severity else None
    return await alerts_mod.summary(get_duck(), environments=principal.environments, status=status,
                                    severities=severities, since=since, limit=limit)
