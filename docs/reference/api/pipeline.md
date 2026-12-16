---
title: Pipeline API
description: Monitor and manually trigger the autonomous skill pipeline.
---

# Pipeline

The pipeline runs the three-skill deterministic chain (market-regime → catalyst-research → opportunity-ranking) on a polling loop. These endpoints let you inspect its state and trigger runs manually.

> [!NOTE]
> The pipeline is disabled by default. Set `ALT_AGI_PIPELINE_ENABLED=true` to enable. See [Pipeline Setup](../../guides/pipeline-setup.md).

---

## `GET /v1/pipeline/status`

Current pipeline state, circuit breaker config, and the most recent run result.

**Auth required:** Yes

**Response:**

```json
{
  "enabled": true,
  "running": false,
  "last_run_at": "2024-01-15T09:35:28Z",
  "last_run_status": "success",
  "poll_interval_seconds": 30,
  "max_runtime_seconds": 90,
  "installation_id": "pipeline-runner-01"
}
```

**Example:**

```bash
curl http://localhost:8090/v1/pipeline/status \
  -H "Authorization: Bearer $TOKEN"
```

---

## `POST /v1/pipeline/trigger`

Manually trigger the skill chain for a specific session date. Idempotent — safe to call multiple times.

**Auth required:** Yes

**Request body:**

```json
{
  "session_date": "2024-01-15",
  "strategy_id": "ALT-ORB-01"
}
```

**Response:**

```json
{
  "triggered": true,
  "snapshots_found": 1,
  "message": "Pipeline triggered — check /v1/pipeline/status"
}
```

**Example:**

```bash
curl -X POST http://localhost:8090/v1/pipeline/trigger \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"session_date": "2024-01-15", "strategy_id": "ALT-ORB-01"}'
```

---

## `GET /v1/pipeline/runs`

Full run history (last 100 runs, in-memory — cleared on restart).

**Auth required:** Yes

**Query parameters:**

| Parameter | Type | Default | Description |
|---|---|---|---|
| `limit` | integer | `20` | Runs to return, most recent first. |

**Response:**

```json
{
  "runs": [
    {
      "run_id": "run-20240115-093530",
      "status": "success",
      "started_at": "2024-01-15T09:35:30Z",
      "elapsed_seconds": 23.4,
      "steps": {
        "market_regime": {"status": "ok", "elapsed_seconds": 4.1},
        "catalyst_research": {"status": "ok", "elapsed_seconds": 12.3},
        "opportunity_ranking": {
          "status": "ok",
          "elapsed_seconds": 7.0,
          "completeness": "COMPLETE"
        }
      }
    }
  ]
}
```

---

## Next steps

- [Pipeline Setup Guide](../../guides/pipeline-setup.md) — enable, configure LLM enhancement, tune circuit breaker
- [Session Dashboard](session.md) — `GET /v1/session/today` combines pipeline status with skill coverage
- [Monitoring Guide](../../deployment/monitoring.md) — Prometheus metrics for pipeline run duration
