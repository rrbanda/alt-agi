"""Ops alerts: payload validation, worker message/fingerprint recovery, monitoring status."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from alt_agi.ops.alerts import (
    AlertmanagerWebhook, WorkerAlert, monitoring_status, worker_fingerprint, worker_message,
)


def _am(**over) -> dict:
    alert = {"status": "firing", "labels": {"alertname": "AltAgiDown", "severity": "critical"},
             "annotations": {"summary": "alt-agi down"}, "startsAt": "2026-12-17T14:00:00Z",
             "endsAt": "0001-01-01T00:00:00Z", "generatorURL": "http://prom", "fingerprint": "abc123"}
    alert.update(over)
    return {"version": "4", "groupKey": "{}:{alertname=\"AltAgiDown\"}", "status": "firing",
            "receiver": "alt-agi", "groupLabels": {}, "commonLabels": {}, "commonAnnotations": {},
            "externalURL": "http://am", "truncatedAlerts": 0, "alerts": [alert]}


def test_alertmanager_v4_parses_and_zero_end_time_is_none():
    p = AlertmanagerWebhook.model_validate(_am())
    assert p.alerts[0].endsAt is None
    assert p.alerts[0].startsAt == datetime(2026, 12, 17, 14, tzinfo=timezone.utc)


@pytest.mark.parametrize("bad", [
    {"version": "3"},
    {"status": "pending"},
    {"alerts": []},
])
def test_alertmanager_top_level_rejected(bad):
    body = _am()
    body.update(bad)
    with pytest.raises(ValidationError):
        AlertmanagerWebhook.model_validate(body)


@pytest.mark.parametrize("over", [
    {"labels": {"severity": "critical"}},          # no alertname
    {"labels": {"alertname": "X", "n": 1}},         # non-string label value
    {"startsAt": "2026-12-17T14:00:00"},            # naive timestamp
    {"fingerprint": ""},
    {"fingerprint": "a b"},
    {"status": "unknown"},
])
def test_alertmanager_alert_rejected(over):
    with pytest.raises(ValidationError):
        AlertmanagerWebhook.model_validate(_am(**over))


def test_alertmanager_extra_labels_and_unknown_keys_allowed():
    p = AlertmanagerWebhook.model_validate(
        {**_am(labels={"alertname": "X", "instance": "a:1", "job": "alt-agi"}), "newField": 1})
    assert p.alerts[0].labels["instance"] == "a:1"


def _worker_payload(event="session_crashed", message="worker loop died", severity="critical",
                    env="paper", **fields) -> dict:
    # Mirrors alt-backend app/alerting.py:notify exactly.
    detail = " ".join(f"{k}={v}" for k, v in sorted(fields.items()))
    text = f"[{severity.upper()}] altoguarda/{env} {event}: {message}"
    if detail:
        text += f" ({detail})"
    return {"text": text, "event": event, "severity": severity, "environment": env,
            **{k: str(v) for k, v in fields.items()}}


def test_worker_message_recovered_from_text():
    w = WorkerAlert.model_validate(_worker_payload(symbol="NVDA", attempts=3))
    fields = w.fields()
    assert fields == {"symbol": "NVDA", "attempts": "3"}
    assert worker_message(w, fields) == "worker loop died"


def test_worker_fingerprint_is_the_throttle_key_not_the_message():
    a = WorkerAlert.model_validate(_worker_payload(symbol="NVDA"))
    b = WorkerAlert.model_validate(_worker_payload(symbol="NVDA", message="different text 42"))
    c = WorkerAlert.model_validate(_worker_payload(symbol="AMD"))
    d = WorkerAlert.model_validate(_worker_payload(symbol="NVDA", env="live"))
    e = WorkerAlert.model_validate(_worker_payload(symbol="NVDA", severity="warning"))
    fp = [worker_fingerprint(x, x.fields()) for x in (a, b, c, d, e)]
    assert fp[0] == fp[1] and len({fp[0], fp[2], fp[3], fp[4]}) == 4
    assert fp[0].startswith("worker:")


def test_worker_payload_requires_text_and_event():
    with pytest.raises(ValidationError):
        WorkerAlert.model_validate({"event": "x"})
    with pytest.raises(ValidationError):
        WorkerAlert.model_validate({"text": "x"})
    with pytest.raises(ValueError):
        WorkerAlert.model_validate({"text": "x", "event": "e", "nested": {"a": 1}}).fields()


def test_monitoring_status():
    now = datetime(2026, 12, 17, 15, tzinfo=timezone.utc)
    assert monitoring_status(None, now)["status"] == "never"
    ok = monitoring_status(now - timedelta(seconds=60), now)
    assert ok["status"] == "ok" and ok["healthy"] is True
    stale = monitoring_status(now - timedelta(seconds=601), now)
    assert stale["status"] == "stale" and stale["healthy"] is False
