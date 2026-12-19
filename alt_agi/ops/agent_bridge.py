"""Ops alert → Hermes webhook bridge (event triggers for the agent tier).

Hermes owns the agent work: its webhook platform fires the event-only cron job
``altagi-alert-investigation`` (skill ``alert-investigation``) with the alert as per-run
context. Alertmanager cannot sign webhooks and Hermes requires a signature, so alt-agi —
which already receives every Alertmanager and worker alert — forwards the ones worth an
agent's time, signed the Hermes "generic V2" way:

    X-Webhook-Timestamp: <unix seconds>
    X-Webhook-Signature-V2: hex(HMAC-SHA256(secret, "<timestamp>.<body>"))

Forwarded: a newly firing (or changed-to-firing) alert whose severity is in
AGENT_ALERT_INVESTIGATION_SEVERITIES, once per fingerprint per ET day, at most
AGENT_ALERT_INVESTIGATIONS_PER_DAY per day. Fire-and-forget with a short timeout: a
Hermes outage never slows or fails alert ingestion. Off unless AGENT_WEBHOOK_URL and
AGENT_WEBHOOK_SECRET are set.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from alt_agi import observability
from alt_agi.config import settings
from alt_agi.runtime import get_runtime

logger = logging.getLogger(__name__)

ROUTE = "altagi-alert"
_TIMEOUT = 5.0
_ET = ZoneInfo("America/New_York")
_LABEL_KEYS = ("alertname", "severity", "environment", "job", "instance", "event", "symbol", "task", "skill")


@dataclass
class BridgeState:
    day: str = ""
    forwarded: set[str] = field(default_factory=set)
    tasks: set[asyncio.Task] = field(default_factory=set)


def _state() -> BridgeState:
    return get_runtime().slot(BridgeState)


def sign(secret: str, body: bytes, timestamp: str) -> str:
    return hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()


def event_body(alert: dict[str, Any]) -> dict[str, Any]:
    """The event Hermes renders into the job's per-run context (no payload dumps)."""
    raw_labels = alert.get("labels")
    labels: dict[str, Any] = raw_labels if isinstance(raw_labels, dict) else {}
    return {
        "event_type": "ops_alert",  # Hermes' route event filter reads it from the payload
        "fingerprint": alert.get("fingerprint"),
        "source": alert.get("source"),
        "alertname": alert.get("alertname"),
        "severity": alert.get("severity"),
        "environment": alert.get("environment"),
        "summary": str(alert.get("summary") or "")[:500],
        "starts_at": str(alert.get("starts_at") or ""),
        "labels": {k: str(labels[k])[:200] for k in _LABEL_KEYS if k in labels},
    }


def alert_team(alert: dict[str, Any]) -> str:
    """Which agent investigates: ``team=infra`` → alt-infra's HolmesGPT, ``team=domain`` → Hermes
    (alt-infra ops/TOPOLOGY.md). Unlabelled alerts stay domain (the pre-boundary behaviour)."""
    labels = alert.get("labels") or {}
    team = str(labels.get("team") or "domain").lower()
    return team if team in ("infra", "domain") else "domain"


def should_forward(alert: dict[str, Any], now: datetime | None = None) -> bool:
    """Firing, a configured severity, first time today for this fingerprint, under the cap."""
    if not (settings.AGENT_WEBHOOK_URL and settings.AGENT_WEBHOOK_SECRET.get_secret_value()):
        return False
    if alert.get("status") != "firing" or alert.get("severity") not in settings.alert_investigation_severities:
        return False
    if alert_team(alert) != "domain":  # infrastructure alerts are alt-infra HolmesGPT's, never Hermes'
        return False
    st = _state()
    day = (now or datetime.now(_ET)).astimezone(_ET).date().isoformat()
    if st.day != day:
        st.day, st.forwarded = day, set()
    fp = str(alert.get("fingerprint") or "")
    if not fp or fp in st.forwarded or len(st.forwarded) >= settings.AGENT_ALERT_INVESTIGATIONS_PER_DAY:
        return False
    st.forwarded.add(fp)
    return True


async def _post(body: dict[str, Any]) -> None:
    raw = json.dumps(body, separators=(",", ":"), default=str).encode()
    ts = str(int(time.time()))
    headers = {
        "Content-Type": "application/json",
        "X-Webhook-Timestamp": ts,
        "X-Webhook-Signature-V2": sign(settings.AGENT_WEBHOOK_SECRET.get_secret_value(), raw, ts),
    }
    url = f"{settings.AGENT_WEBHOOK_URL.rstrip('/')}/webhooks/{ROUTE}"
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            resp = await client.post(url, content=raw, headers=headers)
        ok = resp.status_code in (200, 202)
        if not ok:
            logger.warning(
                "agent bridge: Hermes webhook answered HTTP %d for %s", resp.status_code, body["fingerprint"]
            )
    except httpx.HTTPError as exc:
        ok = False
        logger.warning("agent bridge: Hermes webhook unreachable for %s: %s", body["fingerprint"], exc)
    observability.inc_metric(observability.AGENT_ALERT_FORWARDS, outcome="sent" if ok else "failed")


def maybe_forward(alert: dict[str, Any]) -> bool:
    """Schedule the forward of ``alert`` when it qualifies (never raises, never blocks)."""
    try:
        if not should_forward(alert):
            return False
        task = asyncio.get_running_loop().create_task(_post(event_body(alert)))
    except Exception as exc:  # noqa: BLE001 — alert ingestion must never fail because of the bridge
        logger.warning("agent bridge: not forwarded: %s", exc)
        return False
    st = _state()
    st.tasks.add(task)
    task.add_done_callback(st.tasks.discard)
    return True
