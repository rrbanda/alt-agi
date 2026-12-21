# Monitoring

alt-agi exposes Prometheus metrics on `GET /metrics` and writes structured JSON logs. The
endpoint needs a token with `read` scope (the `monitoring` role principal in production), unless
`ALT_AGI_METRICS_PUBLIC=true`. Scrape targets, Prometheus/Alertmanager configuration, dashboards
and log shipping are operations and live in rrbanda/alt-infra.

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

The rules live in `deploy/alerts/alt-agi.rules.yml` and ship in the image. Operations
(rrbanda/alt-infra) load them from the **pinned** image, never from a hand copy:

```bash
python -m alt_agi export-alert-rules /etc/prometheus/rules   # writes alt-agi.rules.yml
promtool check rules /etc/prometheus/rules/alt-agi.rules.yml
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
| `AltAgiAgentFindingsUnreviewed` | oldest open agent finding older than 7 days (value cannot be shown without reviews) |

Agent-tier metrics (the tier is mandatory and advisory — none of these affect trading):
`altagi_agent_runs_total{status}`, `altagi_agent_tokens_total`,
`altagi_agent_gateway_up`, `altagi_agent_tier_required`, `altagi_agent_findings_total{status}`,
`altagi_agent_findings_oldest_open_age_seconds`, `altagi_agent_scheduled_run_missing{skill}`,
`altagi_agent_scheduled_run_failed{skill}`. See [Agent value measurement](../concepts/agent-value.md).

Freshness gauges are only 1 on trading days, and record-missing alerts also require
`altagi_pipeline_enabled == 1`, so shadow/disabled deployments and holidays stay quiet.
Prometheus reserves the `job` label for the scrape target, so per-task metrics use `task`.

---

## Health endpoints

| Endpoint | Auth | Use |
|---|---|---|
| `GET /health` | none | Cheap liveness: `SELECT 1` bounded to 2 s |
| `GET /health/trading-ready` | read | Deep trading-readiness check for autonomous paper execution |

## Scheduled agent runs (alt-agi schedule and Hermes cron)

`altagi_agent_scheduled_run_missing{skill}` / `altagi_agent_scheduled_run_failed{skill}` cover
both alt-agi's own `AGENT_SCHEDULE` slots and the runs **Hermes cron** is expected to start (the
non-event jobs of `agent-profiles/hermes/altagi/cron-jobs.yaml` that fire today, on NYSE trading
days). A Hermes-cron skill is *missing* when no harness run for today exists 30 minutes after its
scheduled time, and *failed* when its latest harness run finished unverified. Event-only jobs
(`alert-investigation`) are never expected. Office jobs (@chief's, spec 0009) match only the harness
runs of their own `subject`, and their gauges carry the **job name** as the `skill` label value
(e.g. `skill="altagi-chief-brief"`), so two jobs of one office skill never mask each other; every
other job keeps its skill as the label. To find an office job's runs, take its skill from
`cron-jobs.yaml` and its subject from the chief schedule in `roles.yaml`, then read
`GET /v1/agent/runs?skill=<skill>&session_date=<today>` for the run whose `args.subject` matches (e.g.
`altagi-chief-wrap` → skill `chief-brief`, subject `wrap`); both alerts' descriptions say so (spec 0012).

