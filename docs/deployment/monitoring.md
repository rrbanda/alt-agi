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

## Domain metrics, freshness and premarket alerts

Besides HTTP/process metrics, alt-agi exports trading-intelligence health on `/metrics`:

| Metric | Labels | Meaning |
|---|---|---|
| `altagi_expected_record_missing` | `type` | 1 = expected record absent past its ET deadline on a trading day |
| `altagi_expected_record_late` | `type` | 1 = first COMPLETE record arrived after the deadline, or only INSUFFICIENT_DATA exists |
| `altagi_record_age_seconds` | `type` | age of the newest record for today's session (-1 = none) |
| `altagi_trading_session_today` | | 1 on NYSE trading days (ET date) |
| `altagi_freshness_last_evaluation_timestamp_seconds` | | last run of the freshness monitor (every 60s, in-process) |
| `altagi_pipeline_enabled` | | 1 while the pipeline loop runs |
| `altagi_pipeline_consecutive_errors` | | snapshot skill-chain runs failed since the last complete run |
| `altagi_pipeline_last_success_timestamp_seconds` | | last complete snapshot skill chain |
| `altagi_pipeline_transport_mismatches_total` | `method`, `route` | `ALT_AGI_PIPELINE_TRANSPORT=both` only: pipeline calls whose in-process result differed from the authoritative HTTP result (must stay 0 before switching to `inprocess`) |
| `altagi_pipeline_job_last_success_timestamp_seconds` / `altagi_pipeline_job_consecutive_failures` | `task` | premarket tasks: `premarket_scan`, `premarket_regime` (a non-COMPLETE regime counts as a failure; retried every 2 min until 09:28), `event_calendar`, `eligibility`, `eligibility_halt_refresh` (5-min regular-session halt re-check), `snapshot_chain` |
| `altagi_provider_requests_total` | `provider`, `outcome` | upstream calls (`fed_calendar`, `fed_fomc_page`, `bls_schedule`, `bea_schedule`, `census_calendar`, `nasdaq_earnings`, `nasdaq_splits`, `nasdaq_halts`, `yfinance_events`) |
| `altagi_db_table_rows` / `altagi_db_row_threshold` | `table` | DuckDB row counts vs `ALT_AGI_DB_ALERT_ROW_THRESHOLD` |
| `altagi_kill_switch_halted` | | 1 when the persisted kill switch halts trading |
| `altagi_backup_last_success_timestamp_seconds` / `altagi_backup_last_scheduled_timestamp_seconds` / `altagi_backup_configured` | | newest completed backup (manifest `created_at`) vs most recent scheduled slot (trading days at `ALT_AGI_BACKUP_SCHEDULE_TIME_ET`) |

`type` values and deadlines (ET): `premarket_regime` 08:55, `event_calendar` 09:00,
`premarket_scan` 09:28, `premarket_rescan_late` 09:28, `eligibility` 09:28,
`ranking_session` 09:45 (any deterministic CandidateRanking for the session — fires even when no
CANDIDATES snapshot was imported), `ranking` 5 minutes after each CANDIDATES snapshot. The same evaluation is available as JSON:

```bash
curl -s -H "Authorization: Bearer $READ_TOKEN" "http://localhost:8090/v1/ops/freshness" | jq '.overall, .checks[] | {check, status, age_seconds}'
# status: OK | LATE | DEGRADED | MISSING | PENDING | NOT_EXPECTED | NOT_A_SESSION
```

### Alert rules file

Ready-to-load rules live in [`deploy/alerts/alt-agi.rules.yml`](../../deploy/alerts/alt-agi.rules.yml):

```yaml
# prometheus.yml
rule_files:
  - /etc/prometheus/rules/alt-agi.rules.yml
```

```bash
promtool check rules deploy/alerts/alt-agi.rules.yml
```

| Alert | Fires when |
|---|---|
| `AltAgiPipelineErrorStreak` | ≥3 consecutive snapshot-chain errors/timeouts |
| `AltAgiPipelineJobFailing` | a premarket task failed ≥6 polls in a row (~3 min) |
| `AltAgiPremarketScanMissing` / `AltAgiLateRescanMissing` | no scan / no late re-scan by 09:28 ET on a trading day (pipeline enabled) |
| `AltAgiPremarketRegimeMissing` | no premarket regime by 08:55 ET |
| `AltAgiEventCalendarMissing` | no EventCalendar by 09:00 ET |
| `AltAgiRankingMissingAfterSnapshot` | no CandidateRanking 5 min after a CANDIDATES snapshot |
| `AltAgiSessionRankingMissing` | no CandidateRanking for the session by 09:45 ET (e.g. the CANDIDATES import never succeeded) |
| `AltAgiPremarketRecordDegraded` | a premarket record arrived late or only as INSUFFICIENT_DATA (info) |
| `AltAgiFreshnessMonitorStale` | freshness monitor not evaluated for 5 min (missing alerts would be blind) |
| `AltAgiProviderDown` | a public-data provider had errors and no successes for 1h |
| `AltAgiDbRowThreshold` | any table above `ALT_AGI_DB_ALERT_ROW_THRESHOLD` for 10 min |
| `AltAgiKillSwitchHalted` | kill switch halted (immediately) |
| `AltAgiBackupStale` | newest backup >26h old **and** the most recent scheduled slot has no backup after it (weekends/holidays never fire) |
| `AltAgiBackupNeverCompleted` | backups enabled but none completed for 26h |
| `AltAgiAgentScheduledRunMissing` | a scheduled agent run has not started 30 min after its `AGENT_SCHEDULE` slot (trading days) |
| `AltAgiAgentScheduledRunFailed` | today's scheduled agent run finished without a verified completion |
| `AltAgiAgentGatewayDown` | agent gateway `GET /v1/models` failing for 15 min (critical; alt-agi itself stays healthy) |
| `AltAgiAgentBudgetExhausted` | today's agent token budget cannot fit one more run |
| `AltAgiAgentFindingsUnreviewed` | oldest open agent finding older than 7 days (value cannot be shown without reviews) |

Agent-tier metrics (the tier is mandatory and advisory — none of these affect trading):
`altagi_agent_runs_total{status}`, `altagi_agent_tokens_total`,
`altagi_agent_runs_over_token_cap_total`, `altagi_agent_budget_skips_total{trigger}`,
`altagi_agent_budget_remaining_tokens`, `altagi_agent_budget_exhausted`,
`altagi_agent_gateway_up`, `altagi_agent_tier_required`, `altagi_agent_findings_total{status}`,
`altagi_agent_findings_oldest_open_age_seconds`, `altagi_agent_scheduled_run_missing{skill}`,
`altagi_agent_scheduled_run_failed{skill}`. See [Agent value measurement](../concepts/agent-value.md).

Freshness gauges are only 1 on trading days, and record-missing alerts also require
`altagi_pipeline_enabled == 1`, so shadow/disabled deployments and holidays stay quiet.
Prometheus reserves the `job` label for the scrape target, so per-task metrics use `task`.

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
