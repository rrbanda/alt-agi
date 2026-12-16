---
title: Dashboard Integration
description: How to build a real-time dashboard using SSE streaming, timeseries, and skill coverage endpoints.
---

# How to Build a Dashboard on alt-agi

This guide covers building a real-time dashboard (React, Svelte, Vue, or plain HTML) that shows intelligence state, skill coverage, session P&L, and historical charts — all from alt-agi's REST API and SSE stream.

**Prerequisites:** Service running with `ALT_AGI_CORS_ORIGINS` configured for your dashboard origin. See [Step 7](#step-7--cors-configuration) first if you haven't done that yet.

> [!NOTE]
> Set `ALT_AGI_CORS_ORIGINS` to your dashboard origin in production (e.g. `https://dashboard.example.com`). The default is empty, which blocks all cross-origin browser requests.

---

## Step 1 — The session dashboard endpoint

One call to get everything for a "session overview" panel:

```bash
curl -H "Authorization: Bearer $TOKEN" \
  "http://localhost:8090/v1/session/today?strategy_id=ALT-ORB-01"
```

Response shape (annotated):

```json
{
  "session_date": "2026-12-15",          // today's trading date
  "skills": {                            // per-skill status for today
    "market-regime": {
      "latest_record": { ... },          // most recent intelligence record
      "run_count_today": 2,
      "last_run_at": "2026-12-15T09:35:12Z"
    },
    "catalyst-research": { "latest_record": null, "run_count_today": 0 },
    "opportunity-ranking": { "latest_record": { ... }, "run_count_today": 1 }
  },
  "pipeline": {                          // autonomous pipeline state
    "enabled": true,
    "running": false,
    "last_run": { "started_at": "...", "status": "completed", "skills_run": 3 }
  },
  "db": {                                // database health
    "row_counts": { "intelligence": 142, "snapshots": 89 },
    "file_size_mb": 4.2
  }
}
```

Use this as the initial page load call. Subscribe to SSE (Step 2) for incremental updates.

---

## Step 2 — Real-time updates with SSE

alt-agi pushes events when intelligence is published, superseded, or when pipeline runs complete. Connect once; updates arrive without polling.

**JavaScript (browser):**

```javascript
// EventSource doesn't support custom headers in browsers.
// Pass the token as a query param instead.
const es = new EventSource(
  `http://localhost:8090/v1/session/stream?strategy_id=ALT-ORB-01&token=${API_TOKEN}`
);

es.addEventListener('intelligence_published', (e) => {
  const data = JSON.parse(e.data);
  // data: { intelligence_id, skill_name, typed_output_type, status,
  //         model_id, summary, session_date }
  console.log(`New ${data.typed_output_type} from ${data.skill_name}`);
  refreshSkillPanel(data.skill_name);
});

es.addEventListener('intelligence_superseded', (e) => {
  const data = JSON.parse(e.data);
  // data: { intelligence_id, supersedes_id, skill_name, model_id }
  // The LLM-enhanced record has arrived; deterministic record is now superseded
  markSuperseded(data.supersedes_id);
  highlightRecord(data.intelligence_id, 'llm-enhanced');
});

es.addEventListener('pipeline_run_complete', (e) => {
  const data = JSON.parse(e.data);
  // data: { status, skills_run, duration_seconds }
  updatePipelineStatus(data);
});

es.onerror = () => {
  // Reconnect with exponential backoff
  setTimeout(() => reconnectSSE(), 5000);
};
```

**Python (server-side consumer):**

```python
import httpx

with httpx.stream(
    "GET",
    "http://localhost:8090/v1/session/stream",
    headers={"Authorization": f"Bearer {TOKEN}"},
    params={"strategy_id": "ALT-ORB-01"},
    timeout=None,
) as resp:
    for line in resp.iter_lines():
        if line.startswith("data:"):
            payload = json.loads(line[5:].strip())
            handle_event(payload)
```

**Note:** The SSE ring buffer holds the last 50 events. A fresh connection replays them, so a dashboard that reconnects mid-session catches up automatically. Check active subscriber count at `GET /v1/session/events/stats`.

---

## Step 3 — Historical charts with timeseries

Plot regime direction, volatility, or any typed output field over time:

```bash
GET /v1/analytics/timeseries?strategy_id=ALT-ORB-01&skill=market-regime&days=90
```

Response: one point per trading session (deduplicated — latest record per date):

```json
{
  "points": [
    {
      "session_date": "2026-09-15",
      "typed_output_type": "MarketRegimeAssessment",
      "typed_output": { "direction": "BULLISH", "volatility": "NORMAL", ... },
      "model_id": "publishers/prelude-maas/models/glm-53-flash",
      "recorded_at": "2026-09-15T09:36:04Z"
    },
    ...
  ],
  "skill_name": "market-regime",
  "days": 90
}
```

**JavaScript — building a direction chart with Chart.js:**

```javascript
const resp = await fetch(
  `/v1/analytics/timeseries?strategy_id=${STRAT}&skill=market-regime&days=90`,
  { headers: { Authorization: `Bearer ${TOKEN}` } }
);
const { points } = await resp.json();

const directionToValue = { BULLISH: 1, NEUTRAL: 0, BEARISH: -1, UNKNOWN: null };

const chartData = {
  labels: points.map(p => p.session_date),
  datasets: [{
    label: 'Market Direction',
    data: points.map(p => directionToValue[p.typed_output?.direction]),
    borderColor: 'rgb(75, 192, 192)',
    tension: 0.1,
  }]
};
new Chart(document.getElementById('regime-chart'), { type: 'line', data: chartData });
```

**Tip:** Use `days=20` for a "last month" view, `days=90` for a quarter. Maximum is 365 days.

---

## Step 4 — Skill coverage widget

Show which skills fired today and their last run time:

```bash
GET /v1/intelligence/skill-coverage?strategy_id=ALT-ORB-01
```

Response:

```json
{
  "market-regime":       { "count": 12, "first_run": "2026-11-01T09:34Z", "last_run": "2026-12-15T09:36Z" },
  "catalyst-research":   { "count":  8, "first_run": "2026-11-03T09:37Z", "last_run": "2026-12-14T09:38Z" },
  "opportunity-ranking": { "count": 10, "first_run": "2026-11-01T09:40Z", "last_run": "2026-12-15T09:41Z" }
}
```

**React component example:**

```jsx
function SkillCoveragePanel({ strategyId, token }) {
  const [coverage, setCoverage] = useState({});

  useEffect(() => {
    fetch(`/v1/intelligence/skill-coverage?strategy_id=${strategyId}`, {
      headers: { Authorization: `Bearer ${token}` }
    })
    .then(r => r.json())
    .then(setCoverage);
  }, [strategyId]);

  const skills = ['market-regime', 'catalyst-research', 'opportunity-ranking'];

  return (
    <div className="skill-grid">
      {skills.map(skill => {
        const data = coverage[skill];
        return (
          <div key={skill} className={`skill-card ${data ? 'active' : 'missing'}`}>
            <h3>{skill}</h3>
            {data ? (
              <>
                <p>Runs: {data.count}</p>
                <p>Last: {new Date(data.last_run).toLocaleTimeString()}</p>
              </>
            ) : (
              <p className="warning">Not run this period</p>
            )}
          </div>
        );
      })}
    </div>
  );
}
```

---

## Step 5 — Performance and P&L tracking

Fetch performance evaluations for the strategy:

```bash
GET /v1/intelligence?typed_output_type=PerformanceEvaluation&strategy_id=ALT-ORB-01&limit=20
```

Each `typed_output` contains the performance metrics your skills published. For the full audit trail including superseded records:

```bash
GET /v1/intelligence/history?strategy_id=ALT-ORB-01&typed_output_type=PerformanceEvaluation&limit=50
```

**Note:** `GET /v1/intelligence` (the operational endpoint) excludes expired and superseded records by default. `GET /v1/intelligence/history` returns everything regardless of status — use it for audit dashboards.

---

## Step 6 — Bulk export for offline analysis

Download all intelligence records as JSONL for Jupyter notebooks, pandas analysis, or archival:

```bash
# Download last 30 days as JSONL (one record per line)
curl -H "Authorization: Bearer $TOKEN" \
  "http://localhost:8090/v1/intelligence/export?strategy_id=ALT-ORB-01&days=30&format=jsonl" \
  -o intelligence-30d.jsonl

# Or JSON format for smaller exports
curl -H "Authorization: Bearer $TOKEN" \
  "http://localhost:8090/v1/intelligence/export?strategy_id=ALT-ORB-01&days=7&format=json"
```

**Python — loading a JSONL export into pandas:**

```python
import pandas as pd
import json

records = []
with open("intelligence-30d.jsonl") as f:
    for line in f:
        records.append(json.loads(line))

df = pd.DataFrame(records)
df["session_date"] = pd.to_datetime(df["context"].apply(lambda c: c.get("session_date")))
df = df.sort_values("session_date")
```

The export excludes `SYNTHETIC_FIXTURE` and `QUARANTINED_FIXTURE` records. Maximum: 500 records per export (use multiple requests with `days` parameter to page through larger histories).

---

## Step 7 — CORS configuration

Browsers enforce CORS. Set `ALT_AGI_CORS_ORIGINS` to your dashboard's exact origin:

```bash
# Single origin
ALT_AGI_CORS_ORIGINS=https://dashboard.example.com

# Multiple origins (comma-separated)
ALT_AGI_CORS_ORIGINS=https://dashboard.example.com,http://localhost:3000

# Development only — open to all origins
ALT_AGI_CORS_ORIGINS=*
```

**Warning:** Never deploy `ALT_AGI_CORS_ORIGINS=*` in production when the token is stored in a browser. A wildcard CORS origin combined with browser token storage allows any site to call the API as the authenticated user. Set it to your dashboard's exact origin.

Restart the service after changing this env var — CORS is configured at startup.

---

## Step 8 — Prometheus metrics

Scrape metrics at `GET /metrics` (no auth required by default):

```yaml
# prometheus.yml
scrape_configs:
  - job_name: alt-agi
    static_configs:
      - targets: ['localhost:8090']
    metrics_path: /metrics
```

Key metrics:
- `http_requests_total{method, handler, status}` — request counts per endpoint
- `http_request_duration_seconds{method, handler}` — latency histogram
- `http_requests_in_progress{method, handler}` — in-flight requests

For a full Grafana setup see [Deployment: Monitoring](../deployment/monitoring.md).

---

## Generating API tokens for the dashboard

```bash
# Generate a read-only token for the dashboard (use a secrets manager in production)
export ALT_AGI_API_TOKEN=$(openssl rand -hex 32)

# Set it in the dashboard environment
echo "VITE_ALT_AGI_TOKEN=${ALT_AGI_API_TOKEN}" >> .env.local
```

There is currently one API token per service instance. All consumers (dashboard, strategy, agent harness) share the same token. Rotate via service restart with the new `ALT_AGI_API_TOKEN` value.

---

## Next steps

- [Session API](../reference/api/session.md) — full session, SSE, and timeseries endpoint reference
- [Monitoring](../deployment/monitoring.md) — Prometheus scrape config and Grafana dashboard panels
- [Configuration](../reference/configuration.md) — CORS origins and production token setup
