# Monitoring

alt-agi exposes a Prometheus metrics endpoint and structured JSON logs for aggregation with Loki. This guide covers scrape config, Grafana dashboard setup, alerting rules, and log aggregation.

---

## Prometheus scrape configuration

The metrics endpoint is at `GET /metrics`. By default it requires a token with `read` scope (give the scraper its own read-only entry in `ALT_AGI_API_TOKENS`). If the scraper cannot send a Bearer token and reaches alt-agi only over a trusted network, set `ALT_AGI_METRICS_PUBLIC=true` to expose it without auth.

```yaml
scrape_configs:
  - job_name: alt-agi
    static_configs:
      - targets: ['alt-agi:8090']
    metrics_path: /metrics
    scheme: http
    authorization:
      type: Bearer
      credentials: <your-api-token>
    scrape_interval: 15s
    scrape_timeout: 10s
```

For TLS deployments, change `scheme: https` and add your cert configuration.

---

## Available metrics

### HTTP metrics (from prometheus-fastapi-instrumentator)

| Metric | Type | Labels | Description |
|---|---|---|---|
| `http_requests_total` | Counter | `method`, `handler`, `status_code` | Total HTTP requests by endpoint and status |
| `http_request_duration_seconds` | Histogram | `method`, `handler` | Request latency histogram (p50, p95, p99) |
| `http_request_size_bytes` | Histogram | `method`, `handler` | Request body size distribution |
| `http_response_size_bytes` | Histogram | `method`, `handler` | Response body size distribution |

### Process metrics (default Python client)

| Metric | Type | Description |
|---|---|---|
| `process_cpu_seconds_total` | Counter | CPU time consumed |
| `process_resident_memory_bytes` | Gauge | RSS memory |
| `process_open_fds` | Gauge | Open file descriptors |

---

## Key Grafana dashboard panels

Build a dashboard with these panels to cover the most important operational signals:

**Row 1: Traffic**
- **Request rate by endpoint** — `rate(http_requests_total[5m])` grouped by `handler`
- **Error rate** — `rate(http_requests_total{status_code=~"5.."}[5m]) / rate(http_requests_total[5m])`
- **P95 latency by endpoint** — `histogram_quantile(0.95, rate(http_request_duration_seconds_bucket[5m]))` grouped by `handler`

**Row 2: Intelligence**
- **Intelligence publish rate** — `rate(http_requests_total{handler="/v1/intelligence",method="POST",status_code="201"}[5m])`
- **Skill coverage** — Pull from `GET /v1/intelligence/skill-coverage` via a JSON datasource or a custom metric
- **Pipeline run status** — Pull from `GET /v1/pipeline/status` via a JSON datasource

**Row 3: Health**
- **DuckDB table sizes** — Pull row counts from `GET /v1/db/stats` via a JSON datasource
- **Active SSE subscribers** — `GET /v1/session/events/stats`
- **Process memory** — `process_resident_memory_bytes`

---

## Alerting rules

Add these to your Prometheus rules file (`alerting_rules.yaml`):

```yaml
groups:
  - name: alt-agi
    rules:
      - alert: AltAgiDown
        expr: up{job="alt-agi"} == 0
        for: 1m
        labels:
          severity: critical
        annotations:
          summary: "alt-agi is down"
          description: "The alt-agi service has been unreachable for 1 minute."

      - alert: AltAgiHighErrorRate
        expr: >
          rate(http_requests_total{job="alt-agi",status_code=~"5.."}[5m])
          / rate(http_requests_total{job="alt-agi"}[5m]) > 0.05
        for: 2m
        labels:
          severity: warning
        annotations:
          summary: "alt-agi error rate above 5%"
          description: "More than 5% of requests are returning 5xx errors."

      - alert: AltAgiHighLatency
        expr: >
          histogram_quantile(0.95,
            rate(http_request_duration_seconds_bucket{job="alt-agi"}[5m])
          ) > 2.0
        for: 5m
        labels:
          severity: warning
        annotations:
          summary: "alt-agi P95 latency above 2 seconds"
          description: "95th percentile request latency has exceeded 2 seconds."

      - alert: AltAgiMemoryHigh
        expr: process_resident_memory_bytes{job="alt-agi"} > 1073741824
        for: 5m
        labels:
          severity: warning
        annotations:
          summary: "alt-agi memory above 1GB"
          description: "Process is using more than 1GB RSS. Consider purging old records."
```

---

## Structured log aggregation with Loki

When `ALT_AGI_ENVIRONMENT=production`, alt-agi emits JSON logs via structlog. Each log line is a valid JSON object:

```json
{
  "event": "http_request",
  "request_id": "a3f9b2c1",
  "method": "POST",
  "path": "/v1/intelligence",
  "status": 201,
  "ms": 23,
  "level": "info",
  "timestamp": "2024-01-15T14:30:00.123456Z",
  "logger": "alt_agi.main"
}
```

### Promtail configuration

```yaml
server:
  http_listen_port: 9080
  grpc_listen_port: 0

positions:
  filename: /tmp/positions.yaml

clients:
  - url: http://loki:3100/loki/api/v1/push

scrape_configs:
  - job_name: alt-agi
    static_configs:
      - targets:
          - localhost
        labels:
          job: alt-agi
          __path__: /var/log/containers/alt-agi*.log
    pipeline_stages:
      - json:
          expressions:
            level: level
            request_id: request_id
            path: path
            status: status
            ms: ms
      - labels:
          level:
          path:
          status:
      - timestamp:
          source: timestamp
          format: RFC3339Nano
```

### Useful Loki queries

```
# All 5xx errors
{job="alt-agi"} | json | status >= 500

# Slow requests (>500ms)
{job="alt-agi"} | json | ms > 500

# Intelligence publishes
{job="alt-agi"} | json | path="/v1/intelligence" status=201

# Pipeline runs
{job="alt-agi"} | json | event="pipeline_run_complete"

# Errors with request IDs for correlation
{job="alt-agi"} | json level="error" | line_format "{{.request_id}} {{.event}}"
```

---

## Health check integration

For uptime monitoring (e.g., UptimeRobot, Better Uptime, Grafana Cloud Synthetic Monitoring):

| Check type | URL | Expected response |
|---|---|---|
| HTTP check | `GET /health/trading-ready` | Status 200, body contains `"ok"` |
| Keyword check | `GET /health` | Status 200, body contains `"connected"` |

The `/health/trading-ready` endpoint makes no database query and completes in <1ms, making it safe for high-frequency liveness probes.
