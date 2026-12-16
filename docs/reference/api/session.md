---
title: Session API
description: Aggregated session dashboard and real-time SSE event stream.
---

# Session

Session endpoints provide a single-call dashboard view and a real-time Server-Sent Events stream. Use these to build monitoring UIs without issuing multiple parallel requests.

---

## `GET /v1/session/today`

Single-call session dashboard. Combines skill coverage, pipeline status, and DB stats into one response — replaces 6 separate calls for a UI.

**Auth required:** Yes

**Query parameters:**

| Parameter | Type | Required | Description |
|---|---|---|---|
| `strategy_id` | string | Yes | Strategy to summarize. |
| `environment` | string | No | `paper` or `live`. |

**Response:**

```json
{
  "session_date": "2024-01-15",
  "readiness": {
    "ranking_ready": true,
    "skills_complete": 3
  },
  "skills": {
    "market-regime": {"has_record": true, "last_published": "2024-01-15T09:35:28Z"},
    "catalyst-research": {"has_record": true, "last_published": "2024-01-15T09:37:41Z"},
    "opportunity-ranking": {"has_record": true, "last_published": "2024-01-15T09:38:02Z"}
  },
  "pipeline": {
    "enabled": true,
    "total_runs": 1,
    "last_run_status": "success"
  },
  "db": {
    "intelligence_records": 142,
    "has_alerts": false
  }
}
```

**Example:**

```bash
curl "http://localhost:8090/v1/session/today?strategy_id=ALT-ORB-01&environment=paper" \
  -H "Authorization: Bearer $TOKEN"
```

---

## `GET /v1/session/stream`

Server-Sent Events (SSE) push stream. Subscribe once — events are pushed as intelligence is published, pipeline steps complete, or heartbeats fire.

**Auth required:** Yes

**Required header:** `Accept: text/event-stream`

**Event types:**

| Event | Fired when |
|---|---|
| `intelligence_published` | A new intelligence record is stored |
| `intelligence_superseded` | A record is superseded by a newer one |
| `pipeline_started` | Pipeline begins a run |
| `pipeline_step_started` | A skill step begins |
| `pipeline_step_complete` | A skill step completes |
| `pipeline_complete` | Full pipeline run finishes |
| `pipeline_error` | A step or circuit breaker fails |
| `heartbeat` | Every 15 seconds (keep-alive) |

**Reconnection:** Pass `Last-Event-ID` header on reconnect to replay up to 50 buffered events.

**Browser example:**

```javascript
const es = new EventSource(
  'http://localhost:8090/v1/session/stream?strategy_id=ALT-ORB-01',
  { headers: { Authorization: 'Bearer ' + token } }
);

es.addEventListener('intelligence_published', (e) => {
  const data = JSON.parse(e.data);
  updateSkillCard(data.skill_name, data.typed_output_type);
});

es.addEventListener('pipeline_complete', (e) => {
  refreshDashboard();
});
```

**Python example:**

```python
import httpx

with httpx.stream("GET", f"{base}/v1/session/stream",
                  params={"strategy_id": "ALT-ORB-01"},
                  headers={"Authorization": f"Bearer {token}",
                           "Accept": "text/event-stream"}) as r:
    for line in r.iter_lines():
        if line.startswith("data:"):
            print(line[5:])
```

---

## `GET /v1/session/events/stats`

Active SSE subscribers and ring buffer state.

**Auth required:** Yes

**Response:**

```json
{
  "active_subscribers": 2,
  "max_subscribers": 100,
  "history_size": 12,
  "history_max": 50
}
```

---

## `GET /v1/session/history`

Intelligence coverage for past N sessions — which skills fired on which dates.

**Auth required:** Yes

**Query parameters:** `strategy_id`, `environment`, `days` (default `30`).

---

## `GET /v1/session/dates`

List of session dates that have at least one intelligence record. Use to populate a date picker.

**Auth required:** Yes

**Query parameters:** `strategy_id`, `environment`, `limit` (default `30`).

**Response:**

```json
{
  "dates": ["2024-01-15", "2024-01-12", "2024-01-11"],
  "total": 3
}
```

---

## Next steps

- [Dashboard Integration Guide](../../guides/dashboard-integration.md) — SSE setup, timeseries charting, skill coverage widget
- [Pipeline API](pipeline.md) — trigger runs and inspect run history
