---
title: Configuration
description: All environment variables for alt-agi with defaults, types, and when to set them.
---

# Configuration Reference

All settings use the `ALT_AGI_` prefix and can be set via environment variables or a `.env` file in the working directory. Settings are loaded at startup by `pydantic-settings` and are immutable for the lifetime of the process.

---

## Environment-specific behavior

| `ENVIRONMENT` value | Auth required | Log format | Recommended DB |
|---|---|---|---|
| `test` | No | Console | `:memory:` |
| `fixture` | No | Console | `:memory:` |
| `development` | Yes (if `API_TOKEN` set) | Console | File path OK |
| `production` | **Yes — raises if empty** | JSON (structlog) | Persistent file on named volume |

**Production startup validation:** If `ENVIRONMENT=production` and `API_TOKEN` is empty, the process raises `RuntimeError` and refuses to start. If `CORS_ORIGINS` is `*` or empty in production, a warning is logged on startup.

---

## Core

| Variable | Type | Default | Description | When to set |
|---|---|---|---|---|
| `ALT_AGI_ENVIRONMENT` | `str` | `development` | Runtime environment. Controls auth enforcement, log format, startup validation. | Always set explicitly in production. |
| `ALT_AGI_HOST` | `str` | `0.0.0.0` | Bind address for uvicorn. | Rarely changed; `127.0.0.1` for local-only. |
| `ALT_AGI_PORT` | `int` | `8090` | Listen port. | Change if 8090 conflicts with another service. |
| `ALT_AGI_DB_PATH` | `str` | `/data/intelligence.duckdb` | Absolute path to the DuckDB file. Use `:memory:` for tests. | Always set in production to point to a named volume mount. |
| `ALT_AGI_API_TOKENS` | `str` (JSON) | `""` | Scoped tokens: `[{"name","token_sha256"|"token","scopes":["read"|"write"|"admin"],"environments":["paper"]}]`. Scopes nest: admin includes write, write includes read. `environments` is optional: absent = unrestricted; a list restricts the account environments the principal may query (`environment=` outside the list → 403), fetch by id, or write (PUBLIC_OBSERVATION is always allowed; LIVE_ACTUAL needs `live`). | **Preferred in production.** One entry per consumer; `hermes` and `alt-ui` → `["paper"]`. |
| `ALT_AGI_API_TOKEN` | `str` | `""` | **Deprecated.** One shared token with full (admin) access. Still works and logs a warning at startup. Auth is skipped only in `test`/`fixture`. | Only during migration to `API_TOKENS`. |
| `ALT_AGI_PIPELINE_API_TOKEN` | `str` | `""` | Plaintext token (write scope) the in-process pipeline uses to call the API. Falls back to `API_TOKEN`. Production with `PIPELINE_ENABLED=true` refuses to start unless it authenticates to a write-scoped principal listed in `ALT_AGI_DETERMINISTIC_PRODUCERS`. | Set when you use `API_TOKENS` and `PIPELINE_ENABLED=true`. |
| `ALT_AGI_METRICS_PUBLIC` | `bool` | `false` | Serve `/metrics` without auth (otherwise read scope is required). | Only for a scraper on a trusted network. |
| `ALT_AGI_DOCS_ENABLED` | `bool` | `true` | Serve `/docs`, `/redoc`, `/openapi.json`. | Set `false` on internet-reachable hosts. |
| `ALT_AGI_API_URL` | `str` | `http://localhost:8090` | Base URL the service uses for self-referential links and pipeline callbacks. | Set to the external URL when behind a reverse proxy. |
| `ALT_AGI_CORS_ORIGINS` | `str` | `""` | Comma-separated origins allowed for browser requests. `*` = allow all (dev only; **production refuses to start**). Empty = block all cross-origin. | Set to your dashboard origin in production: `https://dashboard.example.com`. |

---

## External services

| Variable | Type | Default | Description | When to set |
|---|---|---|---|---|
| `ALT_AGI_BACKEND_BASE_URL` | `str` | `""` | Base URL of the alt-backend intelligence-export API (`:8000`). Empty disables the import endpoint (returns 503). | Set when you have an alt-backend instance and want to import trading observations. |
| `ALT_AGI_BACKEND_READ_TOKEN` | `str` | `""` | Bearer token for the alt-backend reader API. | Required when `BACKEND_BASE_URL` is set. |
| `ALT_AGI_HTTP_TIMEOUT_SECONDS` | `float` | `15.0` | Timeout for all outbound HTTP requests (Marketaux, SEC EDGAR, backend). | Increase if SEC EDGAR or backend is slow. |
| `ALT_AGI_MARKETAUX_API_TOKEN` | `str` | `""` | Marketaux financial news API key. The unprefixed `MARKETAUX_API_TOKEN` is also accepted. | Set to enable `GET /v1/market-data/news`. Without it, the endpoint returns empty results. |
| `ALT_AGI_SEC_EDGAR_USER_AGENT` | `str` | `""` | User-Agent string for SEC EDGAR requests (required by SEC policy, e.g. `"MyApp contact@example.com"`). The unprefixed name is also accepted. | Always set. Without it, SEC EDGAR may throttle or block requests. |
| `ALT_AGI_YAHOO_TIMEOUT_SECONDS` | `float` | `10.0` | Per-request timeout for yfinance `history()` calls. | Raise only if Yahoo is consistently slow. |

---

## Upstream-provider rate limits

These limits protect Yahoo, SEC and other providers from bursts that get the host IP banned. They are not meant to slow down normal use. Limits apply per authenticated principal, using a moving window.

| Variable | Type | Default | Description |
|---|---|---|---|
| `ALT_AGI_RATE_LIMIT_ENABLED` | `bool` | `true` | Master off switch. |
| `ALT_AGI_RATE_LIMIT_MARKET_DATA` | `str` | `300/minute` | All `/v1/market-data/*` endpoints (responses are cached upstream for 5 minutes). |
| `ALT_AGI_RATE_LIMIT_HEAVY_ANALYTICS` | `str` | `60/minute` | `POST /v1/analytics/performance` (GARCH fit). |
| `ALT_AGI_RATE_LIMIT_MCP` | `str` | `300/minute` | Requests to `/mcp` (agent tool calls), per principal. |

When a limit is exceeded the response is `429` with a `Retry-After` header.

---

## Backups

| Variable | Type | Default | Description |
|---|---|---|---|
| `ALT_AGI_BACKUP_DIR` | `str` | `/data/backups` | Where `POST /v1/db/backup` and the daily schedule write `alt-agi-<ts>` directories. |
| `ALT_AGI_BACKUP_RETENTION_COUNT` | `int` | `7` | Number of newest backups kept. |
| `ALT_AGI_BACKUP_SCHEDULE_ENABLED` | `bool` | `true` | Run a daily backup on NYSE trading days. |
| `ALT_AGI_BACKUP_SCHEDULE_TIME_ET` | `str` | `16:30` | US/Eastern time for the daily backup. |

See [Backup and restore](../deployment/backup-restore.md).

---

## Data retention

| Variable | Type | Default | Description | When to set |
|---|---|---|---|---|
| `ALT_AGI_INTEL_RETENTION_DAYS` | `int` | `90` | Intelligence records older than this are eligible for purge via `POST /v1/db/purge`. | Lower to reduce disk use; raise to extend history. |
| `ALT_AGI_SNAPSHOT_RETENTION_DAYS` | `int` | `90` | Snapshots older than this are eligible for purge. | Same as intel retention in most deployments. |
| `ALT_AGI_FIXTURE_RETENTION_DAYS` | `int` | `7` | `SYNTHETIC_FIXTURE` and `QUARANTINED_FIXTURE` records older than this are purged. | Leave at default; fixture data is cheap and short-lived. |
| `ALT_AGI_DB_ALERT_ROW_THRESHOLD` | `int` | `100000` | Log a `WARNING` when any single table exceeds this row count. | Lower for small deployments; raise for high-frequency systems. |

---

## Pipeline

| Variable | Type | Default | Description | When to set |
|---|---|---|---|---|
| `ALT_AGI_PIPELINE_ENABLED` | `bool` | `false` | Enable the autonomous skill pipeline background task. | Set `true` to run the deterministic pipeline automatically at session open. |
| `ALT_AGI_PIPELINE_POLL_INTERVAL_SECONDS` | `int` | `30` | How often the pipeline checks for unprocessed session snapshots. | Rarely changed. Lower only if sub-30s intelligence latency is required. |
| `ALT_AGI_PIPELINE_MAX_RUNTIME_SECONDS` | `int` | `90` | Circuit breaker — abort a pipeline run that exceeds this duration. | Raise if analytics are slow; lower to fail fast. |
| `ALT_AGI_PIPELINE_INSTALLATION_ID` | `str` | `pipeline-runner-01` | `installation_id` stamped on all pipeline-published intelligence records. | Set to a unique ID per deployment so multi-node records are traceable. |
| `ALT_AGI_PIPELINE_ENVIRONMENTS` | `str` | `paper` | Comma list (`paper`, `live`) of environments whose CANDIDATES snapshots the pipeline polls. | Add `live` only when the pipeline principal's token may read live. |
| `ALT_AGI_PIPELINE_NEMOTRON_URL` | `str` | `""` | Base URL for Nemotron 3.5 Decision 8B model (catalyst classification). Empty = keyword fallback. | Set when you have a Nemotron inference endpoint available. |
| `ALT_AGI_PIPELINE_NEMOTRON_CONFIDENCE_THRESHOLD` | `float` | `0.75` | Minimum Nemotron confidence for its decision to override keyword classification. | Lower to prefer Nemotron; raise to prefer keyword matching. |

---

## LLM extractors (shadow features)

Schema-constrained classification of point-in-time text, recorded as `llm_*` shadow fields on catalyst items. Never changes deterministic status, `catalyst_type` or ranking boost. See [Extractors](../concepts/extractors.md).

| Variable | Type | Default | Description | When to set |
|---|---|---|---|---|
| `ALT_AGI_EXTRACTOR_ENABLED` | `bool` | `false` | Run extractors inside catalyst research. | Only after an evaluation report exists for the configured model + prompt hash. |
| `ALT_AGI_EXTRACTOR_PROVIDER` | `str` | `openai` | `openai` (any OpenAI-compatible endpoint) or `nemotron` (Decision model). | |
| `ALT_AGI_EXTRACTOR_URL` | `str` | `""` | Base URL (e.g. `https://host/v1`). `nemotron` falls back to `ALT_AGI_PIPELINE_NEMOTRON_URL`. | |
| `ALT_AGI_EXTRACTOR_API_KEY` | `str` | `""` | Bearer token for the endpoint. Never logged or recorded. | |
| `ALT_AGI_EXTRACTOR_MODEL` | `str` | `""` | Pinned model id/version. Avoid floating aliases. | |
| `ALT_AGI_EXTRACTOR_TIMEOUT` | `float` | `8.0` | Hard wall-clock timeout per call (seconds). | |
| `ALT_AGI_EXTRACTOR_RESPONSE_FORMAT` | `str` | `json_schema` | `json_schema` (strict), `json_object`, or `none` for endpoints without structured output. | |
| `ALT_AGI_EXTRACTOR_SEED` | `int` | `7` | Fixed seed sent where supported. | |
| `ALT_AGI_EXTRACTOR_MAX_TOKENS` | `int` | `600` | Reply token cap. | |
| `ALT_AGI_EXTRACTOR_BUDGET_SECONDS` | `float` | `20.0` | Total wall-clock per catalyst-research run (also capped by the pipeline deadline). | |
| `ALT_AGI_EXTRACTOR_MAX_CONCURRENCY` | `int` | `4` | Parallel extractor calls. | |
| `ALT_AGI_EXTRACTOR_PIPELINE_TASKS` | `str` | `catalyst_classification,dilution_detection` | Tasks run per symbol. | |
| `ALT_AGI_EXTRACTOR_CACHE_TTL_SECONDS` | `int` | `43200` | Reuse a valid result for byte-identical inputs. | |

---

## Agent tier

**Mandatory** (ON in every deployment; production refuses to start without it) and
**off the order path**. alt-agi runs the post-close `ALT_AGI_AGENT_SCHEDULE` on trading
days and accepts on-demand runs via `POST /v1/agent/runs` (admin), within a daily token
budget. See [Agent value measurement](../concepts/agent-value.md). The agent uses only alt-agi's typed MCP tools (`/mcp`)
and publishes advisory records that never supersede deterministic ones.

| Variable | Type | Default | Description | When to set |
|---|---|---|---|---|
| `ALT_AGI_AGENT_REQUIRED` | `bool` (optional) | unset (= true in production) | Refuse to start unless the agent tier is fully configured (URL, key, MCP, write-scoped agent principal, valid schedule, budgets). Non-production only warns. | `false` only to opt out explicitly (logged). |
| `ALT_AGI_AGENT_URL` | `str` | `""` | Agent gateway base URL (e.g. `http://hermes:8642`). | Required (production). |
| `ALT_AGI_AGENT_API_KEY` | `str` | `""` | Bearer for the gateway (Hermes `API_SERVER_KEY`). | Required (production). |
| `ALT_AGI_AGENT_MODEL` | `str` | `""` | Empty = the agent profile's configured model; a value is sent as the provider model id. | Rarely. |
| `ALT_AGI_AGENT_RUNS_PATH` | `str` | `/v1/runs` | Runs path on the gateway. | Rarely. |
| `ALT_AGI_AGENT_RUN_TIMEOUT_SECONDS` | `float` | `900` | Wall-clock budget per run; on expiry the run is stopped. | Long research runs. |
| `ALT_AGI_AGENT_SCHEDULE` | `str` | `session-debrief@16:15,regime-review@16:20,catalyst-review@16:25,pipeline-audit@16:30,strategy-optimization@16:40` | `skill@HH:MM` (ET) entries; each once per NYSE trading day, sequential, deduped via `agent_runs`. Times must be ≥ 16:00. | Add/remove skills. |
| `ALT_AGI_AGENT_SCHEDULE_STRATEGY_ID` | `str` | `ALT-ORB-01` | Strategy scheduled runs review (old name `AGENT_DEBRIEF_STRATEGY_ID` accepted). | |
| `ALT_AGI_AGENT_SCHEDULE_ENVIRONMENT` | `str` | `paper` | Account environment scheduled runs review (old name `AGENT_DEBRIEF_ENVIRONMENT` accepted). | |
| `ALT_AGI_AGENT_DAILY_TOKEN_BUDGET` | `int` | `0` | 0 = unlimited (default; owner decision: quality over cost). If >0: a run starts only if a full per-run cap still fits; otherwise on-demand → 429, scheduled → `skipped`. | Usage is always reported in `/v1/agent/value`. |
| `ALT_AGI_AGENT_MAX_TOKENS_PER_RUN` | `int` | `0` | 0 = no flag. If >0, runs above it are flagged `runtime.over_token_cap` for cost review (never stopped; verification unchanged). | |
| `ALT_AGI_AGENT_POLL_INTERVAL_SECONDS` | `int` | `60` | Agent loop interval (gateway probe, metrics, schedule). | |
| `ALT_AGI_AGENT_GATEWAY_PROBE_TTL_SECONDS` | `int` | `60` | Cache of the `GET {AGENT_URL}/v1/models` probe. | |
| `ALT_AGI_AGENT_GATEWAY_PROBE_TIMEOUT_SECONDS` | `float` | `5` | Probe timeout. | |
| `ALT_AGI_AGENT_PRINCIPALS` | `str` | `hermes` | Comma-separated principals treated as LLM agents: writes must cite an active run's `producer_run_id` and use advisory typed outputs. | Match the agent's `ALT_AGI_API_TOKENS` name. |
| `ALT_AGI_AGENT_AUTO_ESCALATE_SEVERITIES` | `str` | `blocker,high` | PIPELINE_AUDIT defect severities from verified runs that become eligible for a GitHub issue (`GET /v1/agent/findings/escalations`). Empty disables escalation. | |
| `ALT_AGI_AGENT_MAX_ESCALATIONS_PER_DAY` | `int` | `3` | Hard cap on auto-filed issues per ET day (issues already recorded today count), taken blocker-first then oldest; also at most one per (record_id, check) per day. `0` = none. | Lower while the audit is new. |
| `ALT_AGI_AGENT_AUTO_ESCALATE_ENVIRONMENTS` | `str` | `public` | Finding environments that may be escalated (the tracker may be a public repo). Add `paper`/`live` only for a private tracker. | |
| `ALT_AGI_ISSUE_FILER_PRINCIPALS` | `str` | `issue-filer` | Principals (write-scoped `ALT_AGI_API_TOKENS` names) that may read escalations and record filed issues / issue state (admin always; agent principals never). | Match the host filer's token name. |
| `ALT_AGI_AGENT_VALUE_START_DATE` | `str` | `""` | Start of the value assessment window (YYYY-MM-DD ET); empty = the first verified scheduled run (persisted in `metadata.agent_value_start_date` on first use; reset only by deleting that row or setting this). | When re-baselining. |
| `ALT_AGI_AGENT_VALUE_MIN_DAYS` | `int` | `28` | Trading days the verdict stays `COLLECTING`. | |
| `ALT_AGI_AGENT_VALUE_MIN_CONFIRMED` | `int` | `3` | Automatically confirmed defects + improved experiments needed for `VALUE_SHOWN` (with verified-run rate ≥ 0.8). | |
| `ALT_AGI_MCP_ENABLED` | `bool` (optional) | unset | Serve the MCP server at `/mcp`. Unset → served only when `ALT_AGI_AGENT_URL` is set (agent tier on); `true`/`false` forces it on/off. When off, `/mcp` returns 404. `false` is refused in production while the tier is required. | `true` only for an external agent without `AGENT_URL`. |
| `ALT_AGI_EXPERIMENT_RUNNER_PRINCIPALS` | `str` | `experiment-runner` | Principals allowed to publish the backtest catalog, claim experiments and post runner results/failures (403 for anyone else). Must not be agent principals or deterministic producers. | Match the runner's `ALT_AGI_API_TOKENS` name (`scopes: ["write"]`). |
| `ALT_AGI_EXPERIMENT_PROMOTER_PRINCIPALS` | `str` | `experiment-promoter` | Principals allowed to record promotion PRs and their merged/closed state. | Match the promoter's token name. |
| `ALT_AGI_EXPERIMENT_WINDOW_YEARS` / `_SPLIT_FRACTION` / `_MIN_REPLICATION_DAYS` | `int` / `float` / `int` | `3` / `0.7` / `250` | Pre-registered evaluation windows (primary = last N years, replication = earliest N years without overlap, 70/30 IS/OOS). Stamped per experiment at creation. | |
| `ALT_AGI_EXPERIMENT_MIN_TRADES` / `_MIN_OOS_TRADES` / `_MIN_DELTA_R` / `_MAX_P` / `_MAX_DD_WORSENING` / `_SHARPE_TOLERANCE` | numbers | `1000` / `300` / `0.02` / `0.05` / `0.02` / `0.05` | Verdict thresholds (see concepts/experiment-loop.md). Stamped per experiment at creation. | |
| `ALT_AGI_EXPERIMENT_CLAIM_TTL_HOURS` / `_MAX_ATTEMPTS` | `float` / `int` | `24` / `3` | Runner claim expiry and attempts before FAILED. | |
| `ALT_AGI_EXPERIMENT_MAX_QUEUED` / `_MAX_PER_RUN` | `int` | `3` / `1` | Agent guards: max QUEUED/RUNNING experiments (409 queue full) and runnable proposals per agent run. | |

---

## Logging

| Variable | Type | Default | Description | When to set |
|---|---|---|---|---|
| `ALT_AGI_LOG_LEVEL` | `str` | `INFO` | Minimum log level. One of `DEBUG`, `INFO`, `WARNING`, `ERROR`. | Set `DEBUG` during development. Keep `INFO` or `WARNING` in production. |

**Log format:** `ENVIRONMENT=production` activates JSON output via structlog (`JSONRenderer`). All other environments use human-readable `ConsoleRenderer`. JSON logs include `request_id`, `method`, `path`, `status`, `ms` on every request.

---

## Production `.env` template

Copy and fill in all required values before deploying:

```bash
# Required
ALT_AGI_ENVIRONMENT=production
ALT_AGI_API_TOKEN=<output of: openssl rand -hex 32>
ALT_AGI_DB_PATH=/data/intelligence.duckdb
ALT_AGI_CORS_ORIGINS=https://your-dashboard.example.com

# Recommended
ALT_AGI_LOG_LEVEL=INFO
ALT_AGI_SEC_EDGAR_USER_AGENT=YourApp contact@example.com
ALT_AGI_API_URL=https://agi.your-domain.example.com

# Optional — external data sources
# ALT_AGI_MARKETAUX_API_TOKEN=<your marketaux key>
# ALT_AGI_BACKEND_BASE_URL=http://alt-backend:8000
# ALT_AGI_BACKEND_READ_TOKEN=<your backend read token>

# Optional — pipeline
# ALT_AGI_PIPELINE_ENABLED=true
# ALT_AGI_PIPELINE_INSTALLATION_ID=prod-runner-01

# Optional — agent tier (requires a running agent gateway)
# ALT_AGI_AGENT_URL=http://agent:8642
# ALT_AGI_AGENT_API_KEY=<your agent gateway key>
# ALT_AGI_AGENT_MODEL=hermes-agent
```

> [!CAUTION]
> Never commit `ALT_AGI_API_TOKEN` or any secret to git. Use a `.env` file (add `.env` to `.gitignore`) or a secrets manager. Rotating a leaked token requires a service restart.

**Security:** Never commit `.env` to git. Add `.env` to `.gitignore`.

## Next steps

- [Production Deployment](../deployment/production.md) — Podman Compose runbook with TLS and volume setup
- [Error Codes](error-codes.md) — HTTP status codes and validation error formats
- [Monitoring](../deployment/monitoring.md) — Prometheus scrape config uses the API token for authentication
