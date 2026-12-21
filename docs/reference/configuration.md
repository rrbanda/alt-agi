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

**Production startup validation** (`main.py::_validate_startup_config`): the process refuses to start with no token (`API_TOKENS` / `API_TOKEN`), a known default/placeholder token, `CORS_ORIGINS="*"`, a pipeline token that is not a write-scoped deterministic producer (when `PIPELINE_ENABLED=true`), misconfigured role principals (runner / promoter / issue filer / monitoring overlapping agent principals, deterministic producers or CANDIDATES producers, or not holding exactly `["write"]`; worker-alert principals that are agent or role principals), or — while the agent tier is required — an incomplete agent tier. Empty `CORS_ORIGINS` only logs an info line.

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

| `ALT_AGI_MAX_REQUEST_BODY_BYTES` | `int` | `2097152` | Request body cap (413 above) for every request, `/mcp` included. | Rarely. |
| `ALT_AGI_MAX_LARGE_REQUEST_BODY_BYTES` | `int` | `33554432` | Cap for bulk endpoints: `POST /v1/snapshots`, `POST /v1/intelligence`, `PUT /v1/experiments/catalog`, `POST /v1/experiments/{id}/runner-result` and `/results`. | Raise only if runner results with many corners exceed 32 MB. |
| `ALT_AGI_CANDIDATE_SNAPSHOT_PRODUCERS` | `str` | `pipeline` | Principals whose CANDIDATES snapshots the pipeline ranks (plus the pipeline principal and admin principals; `anonymous-test` only when auth is off and `legacy-api-token` only when `ALT_AGI_API_TOKEN` is set, whether listed or not; never role or agent principals). Others' snapshots are stored but never ranked. | Add the principal of any other trusted CANDIDATES producer. |
| `ALT_AGI_TRADE_SNAPSHOT_PRODUCERS` | `str` | `orb-worker` | Principals whose TRADE_OUTCOME / DECISION / SIGNALS snapshots are trusted account evidence (plus the pipeline principal and admins; `anonymous-test` / `legacy-api-token` gated as above; never role or agent principals); others get 403 `UNTRUSTED_SNAPSHOT_PRODUCER`. | The ORB worker principal. |

---

## External services

| Variable | Type | Default | Description | When to set |
|---|---|---|---|---|
| `ALT_AGI_BACKEND_BASE_URL` | `str` | `""` | Base URL of the alt-backend intelligence-export API (`:8000`). Empty disables the import endpoint (returns 503). | Set when you have an alt-backend instance and want to import trading observations. |
| `ALT_AGI_BACKEND_READ_TOKEN` | `str` | `""` | Bearer token for the alt-backend reader API. | Required when `BACKEND_BASE_URL` is set. |
| `ALT_AGI_HTTP_TIMEOUT_SECONDS` | `float` | `15.0` | Timeout for all outbound HTTP requests (Marketaux, SEC EDGAR, backend). | Increase if SEC EDGAR or backend is slow. |
| `ALT_AGI_MARKETAUX_API_TOKEN` | `str` | `""` | Marketaux financial news API key (the primary news provider; entity tags + relevance). The unprefixed `MARKETAUX_API_TOKEN` is also accepted. | Recommended: without it news comes from the Yahoo headline RSS fallback (headlines only) and catalyst research classifies from SEC filings alone. |
| `ALT_AGI_SEC_EDGAR_USER_AGENT` | `str` | `""` | User-Agent string for SEC EDGAR requests (required by SEC policy, e.g. `"MyApp contact@example.com"`). The unprefixed name is also accepted. | Always set. Without it, SEC EDGAR may throttle or block requests. |
| `ALT_AGI_BLS_USER_AGENT` | `str` | `""` | Contact User-Agent for the BLS release-schedule iCal (CPI / PPI / employment dates in `EventCalendar`). Falls back to `SEC_EDGAR_USER_AGENT`; both empty → BLS source skipped. | Set in production. |
| `ALT_AGI_POLYMARKET_MARKETS` | `str` | `""` | JSON list of fixed markets `[{"event_type": "FOMC_DECISION"\|"CPI", "date": "YYYY-MM-DD", "slug": "<gamma slug>"}]` → log-only `EventCalendar.event_odds`. Empty = disabled (no requests, no search). | Only to collect odds history. |
| `ALT_AGI_YAHOO_TIMEOUT_SECONDS` | `float` | `10.0` | Per-request timeout for yfinance `history()` calls. | Raise only if Yahoo is consistently slow. |
| `ALT_AGI_NEWS_FALLBACK_ENABLED` | `bool` | `true` | When Marketaux is not configured or fails, `GET /v1/market-data/news` reads the Yahoo headline RSS per symbol (relevance-filtered), and catalyst research records `news_shadow_*` features from it (never the decision). `false` = Marketaux only. | |

---

## Upstream-provider rate limits

These limits protect Yahoo, SEC and other providers from bursts that get the host IP banned. They are not meant to slow down normal use. Limits apply per authenticated principal, using a moving window.

| Variable | Type | Default | Description |
|---|---|---|---|
| `ALT_AGI_RATE_LIMIT_ENABLED` | `bool` | `true` | Master off switch. |
| `ALT_AGI_RATE_LIMIT_MARKET_DATA` | `str` | `300/minute` | All `/v1/market-data/*` endpoints (responses are cached upstream for 5 minutes). |
| `ALT_AGI_RATE_LIMIT_HEAVY_ANALYTICS` | `str` | `60/minute` | `POST /v1/analytics/performance` (GARCH fit). |
| `ALT_AGI_RATE_LIMIT_MCP` | `str` | `300/minute` | Requests to `/mcp` (agent tool calls), per principal. |
| `ALT_AGI_RATE_LIMIT_OPS_ALERTS` | `str` | `300/minute` | `/v1/ops/alerts*` (webhook, worker, list), per principal. |
| `ALT_AGI_RATE_LIMIT_COPILOT` | `str` | `10/hour` | Accepted `POST /v1/copilot/requests` per principal (each starts an LLM agent run). |
| `ALT_AGI_CATALYST_VETO_SYMBOL_BUDGET` | `int` | `300` | `GET /v1/market-data/catalyst-vetoes`: symbols (not requests) per principal per window; 429 beyond. |
| `ALT_AGI_CATALYST_VETO_BUDGET_WINDOW_SECONDS` | `int` | `60` | Window of the catalyst-veto symbol budget. |

When a limit is exceeded the response is `429` with a `Retry-After` header.

---

## Backups

| Variable | Type | Default | Description |
|---|---|---|---|
| `ALT_AGI_BACKUP_DIR` | `str` | `/data/backups` | Where `POST /v1/db/backup` and the daily schedule write `alt-agi-<ts>` directories. |
| `ALT_AGI_BACKUP_RETENTION_COUNT` | `int` | `7` | Number of newest backups kept. |
| `ALT_AGI_BACKUP_SCHEDULE_ENABLED` | `bool` | `true` | Run a daily backup on NYSE trading days. |
| `ALT_AGI_BACKUP_SCHEDULE_TIME_ET` | `str` | `16:30` | US/Eastern time for the daily backup. |
| `ALT_AGI_PURGE_SCHEDULE_ENABLED` | `bool` | `true` | Run the retention purge (`dry_run=false`, configured `*_RETENTION_DAYS`) once per NYSE trading day. It runs only after a backup completed today (ET) and never deletes PAPER_ACTUAL / LIVE_ACTUAL rows. |
| `ALT_AGI_PURGE_SCHEDULE_TIME_ET` | `str` | `16:45` | US/Eastern time (HH:MM) of the scheduled purge; keep it after the backup. |

See [Backup and restore](../deployment/backup-restore.md).

---

## Data retention

| Variable | Type | Default | Description | When to set |
|---|---|---|---|---|
| `ALT_AGI_INTEL_RETENTION_DAYS` | `int` | `90` | Intelligence records older than this are eligible for purge via `POST /v1/db/purge`. | Lower to reduce disk use; raise to extend history. |
| `ALT_AGI_SNAPSHOT_RETENTION_DAYS` | `int` | `90` | Snapshots older than this are eligible for purge. | Same as intel retention in most deployments. |
| `ALT_AGI_FIXTURE_RETENTION_DAYS` | `int` | `7` | `SYNTHETIC_FIXTURE` and `QUARANTINED_FIXTURE` records older than this are purged. | Leave at default; fixture data is cheap and short-lived. |
| `ALT_AGI_AGENT_AUDIT_RETENTION_DAYS` | `int` | `90` | Finished `agent_runs` (with their `agent_evidence`) and historical `extractor_runs` older than this are purged; runs cited by open/escalated findings are kept. `0` disables. | |
| `ALT_AGI_ALERT_EVENT_RETENTION_DAYS` | `int` | `30` | `ops_alert_events` (every alert notification) older than this are purged. `0` = keep. | |
| `ALT_AGI_ALERT_RESOLVED_RETENTION_DAYS` | `int` | `30` | Resolved `ops_alerts` older than this are purged (firing alerts and the heartbeat never). `0` = keep. | |
| `ALT_AGI_DB_VOLUME_SIZE_BYTES` | `int` | `0` | Size of the volume holding `DB_PATH` for `altagi_db_volume_size_bytes` and the "DB file > 80% of volume" alert. `0` = the filesystem's total size. | Set when the DB volume is a quota on a larger filesystem. |
| `ALT_AGI_DB_ALERT_ROW_THRESHOLD` | `int` | `100000` | Log a `WARNING` when any single table exceeds this row count. | Lower for small deployments; raise for high-frequency systems. |

---

## Pipeline

| Variable | Type | Default | Description | When to set |
|---|---|---|---|---|
| `ALT_AGI_PIPELINE_ENABLED` | `bool` | `false` | Enable the autonomous skill pipeline background task. | Set `true` to run the deterministic pipeline automatically at session open. |
| `ALT_AGI_PIPELINE_POLL_INTERVAL_SECONDS` | `int` | `30` | How often the pipeline checks for unprocessed session snapshots. | Rarely changed. Lower only if sub-30s intelligence latency is required. |
| `ALT_AGI_PIPELINE_MAX_RUNTIME_SECONDS` | `int` | `90` | Circuit breaker — abort a pipeline run that exceeds this duration. | Raise if analytics are slow; lower to fail fast. |
| `ALT_AGI_PIPELINE_INSTALLATION_ID` | `str` | `pipeline-runner-01` | `installation_id` stamped on all pipeline-published intelligence records. | Set to a unique ID per deployment so multi-node records are traceable. |
| `ALT_AGI_PIPELINE_EXECUTOR_WORKERS` | `int` | `4` | Dedicated thread pool for pipeline skill execution (hung provider calls never block API handlers). | Rarely. |
| `ALT_AGI_PIPELINE_TRANSPORT` | `http \| inprocess \| both` | `http` | How the pipeline reaches alt-agi's own use cases. `http`: REST over `ALT_AGI_API_URL` with the pipeline token. `inprocess`: the same services called directly as the principal the pipeline token authenticates to (same validation, provenance, isolation, supersession, digests, scope and rate-limit rules; no network hop). `both`: shadow — HTTP stays authoritative, reads/analytics are mirrored in-process and publishes are preflighted in-process (never written twice); differences are logged and counted in `altagi_pipeline_transport_mismatches_total`. | Run `both` for a few sessions; switch to `inprocess` once the mismatch counter stays 0. |
| `ALT_AGI_PIPELINE_ENVIRONMENTS` | `str` | `paper` | Comma list (`paper`, `live`) of environments whose CANDIDATES snapshots the pipeline polls. | Add `live` only when the pipeline principal's token may read live. |

---

## Retired settings (accepted and ignored)

alt-agi makes no direct LLM calls: LLM work runs in the agent harness (Hermes; catalyst
judgment is the `catalyst-review` skill). The former shadow LLM extractor settings
(`ALT_AGI_EXTRACTOR_*`) and the Nemotron Decision catalyst classifier settings
(`ALT_AGI_PIPELINE_NEMOTRON_URL`, `ALT_AGI_PIPELINE_NEMOTRON_CONFIDENCE_THRESHOLD`) were
removed, as were `ALT_AGI_AGENT_DAILY_TOKEN_BUDGET` / `ALT_AGI_AGENT_MAX_TOKENS_PER_RUN`.
They are still accepted so existing deployments keep starting; startup logs a note when
one is set (`alt_agi/config/retired.py`). Historical `extractor_runs` rows are kept and
aged out by the `agent_audit` purge category.

---

## Agent tier

**Mandatory** (ON in every deployment; production refuses to start without it) and
**off the order path**. alt-agi runs the post-close `ALT_AGI_AGENT_SCHEDULE` on trading
days and accepts on-demand runs via `POST /v1/agent/runs` (admin); there is no token
budget (usage is reported). See [Agent value measurement](../concepts/agent-value.md). The agent uses only alt-agi's typed MCP tools (`/mcp`)
and publishes advisory records that never supersede deterministic ones.

| Variable | Type | Default | Description | When to set |
|---|---|---|---|---|
| `ALT_AGI_AGENT_REQUIRED` | `bool` (optional) | unset (= true in production) | Refuse to start unless the agent tier is fully configured (URL, key, MCP, write-scoped agent principal, valid schedule). Non-production only warns. | `false` only to opt out explicitly (logged). |
| `ALT_AGI_AGENT_URL` | `str` | `""` | Agent gateway base URL (e.g. `http://hermes:8642`). | Required (production). |
| `ALT_AGI_AGENT_API_KEY` | `str` | `""` | Bearer for the gateway (Hermes `API_SERVER_KEY`). | Required (production). |
| `ALT_AGI_AGENT_MODEL` | `str` | `""` | Empty = the agent profile's configured model; a value is sent as the provider model id. | Rarely. |
| `ALT_AGI_AGENT_RUNS_PATH` | `str` | `/v1/runs` | Runs path on the gateway. | Rarely. |
| `ALT_AGI_AGENT_RUN_TIMEOUT_SECONDS` | `float` | `900` | Wall-clock budget per run; on expiry the run is stopped. | Long research runs. |
| `ALT_AGI_AGENT_SCHEDULE` | `str` | `session-debrief@16:15,regime-review@16:20,catalyst-review@16:25,pipeline-audit@16:30,strategy-optimization@16:40` | `skill@HH:MM` (ET) entries; each once per NYSE trading day, sequential, deduped via `agent_runs`. Times must be ≥ 16:00. | Add/remove skills. |
| `ALT_AGI_AGENT_SCHEDULE_STRATEGY_ID` | `str` | `ALT-ORB-01` | Strategy scheduled runs review (old name `AGENT_DEBRIEF_STRATEGY_ID` accepted). | |
| `ALT_AGI_AGENT_SCHEDULE_ENVIRONMENT` | `str` | `paper` | Account environment scheduled runs review (old name `AGENT_DEBRIEF_ENVIRONMENT` accepted). | |
| `ALT_AGI_AGENT_POLL_INTERVAL_SECONDS` | `int` | `60` | Agent loop interval (gateway probe, metrics, schedule). | |
| `ALT_AGI_AGENT_GATEWAY_PROBE_TTL_SECONDS` | `int` | `60` | Cache of the `GET {AGENT_URL}/v1/models` probe. | |
| `ALT_AGI_AGENT_GATEWAY_PROBE_TIMEOUT_SECONDS` | `float` | `5` | Probe timeout. | |
| `ALT_AGI_AGENT_PRINCIPALS` | `str` | `hermes,hermes-public,hermes-chat` | Comma-separated principals treated as LLM agents: writes must cite an active run's `producer_run_id` and use advisory typed outputs. | Match the agent's `ALT_AGI_API_TOKENS` name. |
| `ALT_AGI_AGENT_AUTO_ESCALATE_SEVERITIES` | `str` | `blocker,high` | PIPELINE_AUDIT defect severities from verified runs that become eligible for a GitHub issue (`GET /v1/agent/findings/escalations`). Empty disables escalation. | |
| `ALT_AGI_AGENT_MAX_ESCALATIONS_PER_DAY` | `int` | `3` | Hard cap on auto-filed issues per ET day (issues already recorded today count), taken blocker-first then oldest; also at most one per (record_id, check) per day. `0` = none. | Lower while the audit is new. |
| `ALT_AGI_AGENT_AUTO_ESCALATE_ENVIRONMENTS` | `str` | `public` | Finding environments that may be escalated (the tracker may be a public repo). Add `paper`/`live` only for a private tracker. | |
| `ALT_AGI_EVIDENCE_MAX_PAYLOAD_BYTES` | `int` | `262144` | Kept payload per evidence-ledger entry (256 KB); larger reads are recorded digest-only (citable, not referenceable). | |
| `ALT_AGI_EVIDENCE_MAX_ENTRIES_PER_RUN` | `int` | `2000` | Evidence entries per run that keep their payload. | |
| `ALT_AGI_EVIDENCE_MAX_RUN_PAYLOAD_BYTES` | `int` | `10000000` | Total kept evidence payload per run (10 MB). | |
| `ALT_AGI_ISSUE_FILER_PRINCIPALS` | `str` | `issue-filer` | Principals (write-scoped `ALT_AGI_API_TOKENS` names) that may read escalations and record filed issues / issue state (admin always; agent principals never). | Match the host filer's token name. |
| `ALT_AGI_AGENT_VALUE_START_DATE` | `str` | `""` | Start of the value assessment window (YYYY-MM-DD ET); empty = the first verified scheduled run (persisted in `metadata.agent_value_start_date` on first use; reset only by deleting that row or setting this). | When re-baselining. |
| `ALT_AGI_AGENT_VALUE_MIN_DAYS` | `int` | `28` | Trading days the verdict stays `COLLECTING`. | |
| `ALT_AGI_AGENT_VALUE_MIN_CONFIRMED` | `int` | `3` | Automatically confirmed defects + improved experiments needed for `VALUE_SHOWN` (with verified-run rate ≥ 0.8). | |
| `ALT_AGI_MCP_ENABLED` | `bool` (optional) | unset | Serve the MCP server at `/mcp`. Unset → served only when `ALT_AGI_AGENT_URL` is set (agent tier on); `true`/`false` forces it on/off. When off, `/mcp` returns 404. `false` is refused in production while the tier is required. | `true` only for an external agent without `AGENT_URL`. |
| `ALT_AGI_EXPERIMENT_RUNNER_PRINCIPALS` | `str` | `experiment-runner` | Principals allowed to publish the backtest catalog, claim experiments and post runner results/failures (403 for anyone else). Must not be agent principals or deterministic producers. | Match the runner's `ALT_AGI_API_TOKENS` name (`scopes: ["write"]`). |
| `ALT_AGI_EXPERIMENT_PROMOTER_PRINCIPALS` | `str` | `experiment-promoter` | Principals allowed to record promotion PRs and their merged/closed state. | Match the promoter's token name. |
| `ALT_AGI_EXPERIMENT_WINDOW_YEARS` | `int` | `3` | Primary window = the last N years of the catalog data window. Stamped per experiment at creation. | |
| `ALT_AGI_EXPERIMENT_SPLIT_FRACTION` | `float` | `0.7` | In-sample share of each window (by NYSE trading days); the rest is out-of-sample. | |
| `ALT_AGI_EXPERIMENT_MIN_REPLICATION_DAYS` | `int` | `250` | Minimum trading days of the replication window (earliest years, no overlap); fewer → never PROMOTABLE. | |
| `ALT_AGI_EXPERIMENT_MIN_TRADES` | `int` | `1000` | Trades per arm on the full window for IMPROVED / WORSE. | |
| `ALT_AGI_EXPERIMENT_MIN_OOS_TRADES` | `int` | `300` | Trades per arm out-of-sample for IMPROVED / WORSE. | |
| `ALT_AGI_EXPERIMENT_MIN_DELTA_R` | `float` | `0.02` | Minimum Δexpectancy (R per trade); \|Δ\| below it with enough trades is NO_EFFECT. | |
| `ALT_AGI_EXPERIMENT_MAX_P` | `float` | `0.05` | Paired-by-day t-test significance level. | |
| `ALT_AGI_EXPERIMENT_TRIAL_CORRECTION` | `str` | `bonferroni` | Multiple-testing correction of a primary IMPROVED verdict: `bonferroni` divides `EXPERIMENT_MAX_P` by the variants evaluated on the same primary window so far; `none` uses the plain level. WORSE, replication and forward checks always use `EXPERIMENT_MAX_P`. | Keep `bonferroni`. |
| `ALT_AGI_EXPERIMENT_MAX_DD_WORSENING` | `float` | `0.02` | Variant max drawdown may be at most this much worse than baseline. | |
| `ALT_AGI_EXPERIMENT_SHARPE_TOLERANCE` | `float` | `0.05` | Variant Sharpe must be ≥ baseline Sharpe − this. | |
| `ALT_AGI_EXPERIMENT_CLAIM_TTL_HOURS` | `float` | `24` | Runner claims expire after this (back to QUEUED, attempts + 1). | |
| `ALT_AGI_EXPERIMENT_MAX_ATTEMPTS` | `int` | `3` | Attempts before FAILED. | |
| `ALT_AGI_EXPERIMENT_MAX_QUEUED` | `int` | `3` | Agent guard: max QUEUED/RUNNING experiments (409 `EXPERIMENT_QUEUE_FULL`). | |
| `ALT_AGI_EXPERIMENT_MAX_PER_RUN` | `int` | `1` | Agent guard: runnable proposals per agent run (409 `EXPERIMENT_RUN_LIMIT`). | |
| `ALT_AGI_EXPERIMENT_MAX_DUPLICATE_NO_OPS` | `int` | `2` | Research no-ops justified only by a duplicate variant accepted per window (counted as low quality). | |
| `ALT_AGI_EXPERIMENT_DUPLICATE_NO_OP_WINDOW_DAYS` | `int` | `7` | Rolling window for the duplicate no-op cap. | |
| `ALT_AGI_EXPERIMENT_FORWARD_EVERY_DAYS` | `int` | `20` | Trading days between forward-confirmation claims for MONITORING (merged) experiments. | |
| `ALT_AGI_EXPERIMENT_FORWARD_CONFIRMED_EVERY_DAYS` | `int` | `60` | Forward cadence once FORWARD_CONFIRMED. | |
| `ALT_AGI_EXPERIMENT_FORWARD_MIN_DAYS` | `int` | `60` | Forward verdicts act (REVERSAL_PROPOSED / FORWARD_CONFIRMED) only after this many trading days; informational before. | |
| `ALT_AGI_EXPERIMENT_FORWARD_MIN_TRADES` | `int` | `200` | Forward trade minimum per arm (full window). | |
| `ALT_AGI_EXPERIMENT_FORWARD_MIN_OOS_TRADES` | `int` | `50` | Forward trade minimum per arm out-of-sample. | |

### Strategy Copilot

On-demand natural-language requests (`POST /v1/copilot/requests`, [Strategy Copilot](../concepts/strategy-copilot.md)). Needs the agent tier (`ALT_AGI_AGENT_URL`); the single active agent run applies as for any run.

| Variable | Type | Default | Description | Production |
|---|---|---|---|---|
| `ALT_AGI_COPILOT_PRINCIPALS` | `str` | `alt-ui` | Comma list of human / UI principals (write scope) that may submit requests; admin-scoped principals may too. Agent principals, deterministic producers and role principals are always refused (and refused at startup if listed). | The UI's token name. |
| `ALT_AGI_COPILOT_BLACKOUT_ET` | `str` | `16:00-17:30` | `HH:MM-HH:MM` ET window on NYSE trading days in which new requests get 409 `COPILOT_SCHEDULE_WINDOW` (+ `Retry-After`) so the post-close agent cycle keeps the agent slot. Starts at the close on early-close days; never ends before the last `AGENT_SCHEDULE` slot + 30 min. Empty disables. | |
| `ALT_AGI_COPILOT_MAX_TEXT_CHARS` | `int` | `2000` | Longer request text → 422 `COPILOT_TEXT_TOO_LONG` (1–10000). | |
| `ALT_AGI_COPILOT_RUN_TIMEOUT_SECONDS` | `float` | `600` | Wall clock per copilot run (capped by `ALT_AGI_AGENT_RUN_TIMEOUT_SECONDS`); on expiry the run is stopped. | |
| `ALT_AGI_COPILOT_MAX_PROPOSALS` | `int` | `3` | Runnable experiments one copilot run may create (1–3; replaces `EXPERIMENT_MAX_PER_RUN` for that run; the `EXPERIMENT_MAX_QUEUED` queue cap still applies). | |

### Agent event triggers

Newly firing ops alerts are forwarded to the Hermes webhook route `altagi-alert`, which fires the event-only cron job `altagi-alert-investigation` ([Agent learning](../concepts/agent-learning.md) covers the run lifecycle; `alt_agi/ops/agent_bridge.py`).

| Variable | Type | Default | Description | Production |
|---|---|---|---|---|
| `ALT_AGI_AGENT_WEBHOOK_URL` | `str` | `""` | Hermes webhook listener base URL (e.g. `http://hermes:8644`); events go to `/webhooks/altagi-alert`. Empty = no forwarding. | |
| `ALT_AGI_AGENT_WEBHOOK_SECRET` | `str` (secret) | `""` | HMAC secret shared with Hermes (`WEBHOOK_SECRET`); signs each event the Hermes generic V2 way. | Required with the URL. |
| `ALT_AGI_AGENT_ALERT_INVESTIGATION_SEVERITIES` | `str` | `critical` | Comma list of alert severities worth an agent investigation. | |
| `ALT_AGI_AGENT_ALERT_INVESTIGATIONS_PER_DAY` | `int` | `3` | Daily cap of forwarded alerts (once per fingerprint per ET day). | |

### Hermes memory and profiles

Learning is Hermes' own (memory, background review, agent-authored skills) in two profiles: `altagi` (account, the `hermes` principal) and `altagi-public` (the public-only `hermes-public` principal). See [Agent learning](../concepts/agent-learning.md).

| Variable | Type | Default | Description | Production |
|---|---|---|---|---|
| `ALT_AGI_AGENT_MEMORY_ENABLED` | `bool` | `true` | The Hermes profiles run with memory on: every run not begun by a public-profile principal counts as having seen non-public data (escalation redaction, proof-card hypothesis, leak guard). `false` = exposure from reads only. | Keep `true` while the profiles have memory on. |
| `ALT_AGI_AGENT_PUBLIC_PRINCIPALS` | `str` | `hermes-public` | Agent principals of the public-only profile; their `ALT_AGI_API_TOKENS` entry must have `environments: ["public"]` (reads without one are answered with public data only). | Issue the token with `["public"]`. |
| `ALT_AGI_AGENT_CHAT_PRINCIPALS` | `str` | `hermes-chat` | Agent principals of the chat surface (Hermes' Mattermost platform, the `altagi_chat*` MCP servers): their own run slot (a chat action never blocks a scheduled run); they may `begin_run` only `chat-action`, which no other principal may. Only names also in `ALT_AGI_AGENT_PRINCIPALS` count. Each write is approved by a human in the thread (Hermes `trust: untrusted`). | Issue the token with `["write"]` and `environments: ["paper"]`. |

---

## Ops alerts

`POST /v1/ops/alerts/webhook` (Alertmanager), `POST /v1/ops/alerts/worker` (alt-backend worker) and `GET /v1/ops/alerts`.

| Variable | Type | Default | Description | When to set |
| `ALT_AGI_CHIEF_PRINCIPALS` | `str` | `chief` | The agent office's @chief (specs 0003, 0009), its own class: **read-only everywhere** — every GET route and the pure `POST /v1/analytics/{market,ranking,portfolio,execution,performance}`; any other request → 403 `READ_ONLY_PRINCIPAL` whatever the token's scopes, except `POST /v1/intelligence` of its office skill's advisory output while it holds the office run it began (`begin_run` over `/mcp`, admitted in production). Token must hold exactly `["read"]` and an `environments` list with exactly one account environment (`paper` or `live`, optionally plus `public`) — the office run takes it; never an agent, role, copilot or worker principal or a snapshot / deterministic producer (production refuses to start). Its reads enter only its own office run's evidence ledger. No token named `chief` = nothing changes. | Issue the `chief` token (`ALT_AGI_CHIEF_TOKEN` in the deploy) with `["read"]` and e.g. `environments: ["paper", "public"]` before deploying spec 0009. |
| `ALT_AGI_CHAT_READER_PRINCIPALS` | `str` | `chief-chat,product-chat` | The office's read-only chat identities (spec 0011): `@chief`'s and `@product`'s Mattermost chat (`chat: read` in roles.yaml). Their own class, **read-only everywhere** like chief — every GET route and the pure analytics POSTs; any other request → 403 `READ_ONLY_PRINCIPAL` whatever the token's scopes, with no office write. They never hold or resolve to a run: their MCP reads enter no evidence ledger, their failed calls write no tool-failure row, and `begin_run` / `end_run` / `report_no_op` / `calc` refs and every write tool are refused. Production `/mcp` admits them. Token must hold exactly `["read"]` and an `environments` list with exactly one account environment (`paper` or `live`, optionally plus `public`); never an agent, chief, role, copilot or worker principal or a snapshot / deterministic producer (production refuses to start). A chat reader may be in `ALT_AGI_OWNER_PRINCIPALS` (then `chief-chat` reads the owner's pots in its environment). No token entry = that chat fails to authenticate; nothing else changes. | Issue `chief-chat` and `product-chat` tokens with `["read"]` and e.g. `environments: ["paper", "public"]` (`ALT_AGI_CHIEF_CHAT_TOKEN` / `ALT_AGI_PRODUCT_CHAT_TOKEN` in the Hermes pod — never chief's or hermes' token); add `chief-chat` to `ALT_AGI_OWNER_PRINCIPALS` (e.g. `alt-ui,hermes-chat,chief-chat`) with its account environment = the owner's pots'. |
| `ALT_AGI_HOLMESGPT_PRINCIPALS` | `str` | `holmesgpt` | Role principals for alt-infra's HolmesGPT (@sre), confined to ops facts: `GET /v1/session/today`, `/v1/ops/freshness`, `/v1/ops/alerts`, `/v1/pipeline/status`, `/v1/agent/status` and `GET /v1/briefing` as `role=sre` (kill switch, positions at risk, firing alerts, missed deliverables; any other role → 403). Over `/mcp` (admitted in production) only the `get_ops_status` and `get_briefing` (as sre) tools; it never runs. Token must hold exactly `["read"]`; never an agent principal or deterministic producer. | Issue the `holmesgpt` token with `["read"]` and `environments: ["paper"]`. |
|---|---|---|---|---|
| `ALT_AGI_MONITORING_PRINCIPALS` | `str` | `monitoring` | Role principals for Alertmanager / Prometheus, confined to `POST /v1/ops/alerts/webhook` and `GET /metrics`; token must hold exactly `["write"]`. | Match the Alertmanager token name. |
| `ALT_AGI_RUN_READER_PRINCIPALS` | `str` | `altinfra-bridge` | Role principals for alt-infra's Mattermost bridge, confined to `GET /v1/agent/runs[/{id}]` and `GET /v1/intelligence/{id}` (one record, never the collection routes); token must hold exactly `["read"]`; token `environments` apply. For alt-infra's bridge (`docs/concepts/agent-office.md`): it reads runs and records for Mattermost cards (planned, alt-infra I3/I5) and records each pot's channel with `PUT /v1/profiles/{id}/channel` (spec 0004). | Issue the token with `["read"]` and `environments: ["paper"]`. |
| `ALT_AGI_OWNER_PERSON_ID` | `str` | `""` | The install's owner (a single-owner install: one person runs their own Altoguarda on their Mac with their own accounts). When set, alt-agi creates or updates that person's record from the `OWNER_*` settings at every start (`services/persons.ensure_owner`); empty = persons are written by an admin. | Set it on every personal install, e.g. `sam`. |
| `ALT_AGI_OWNER_DISPLAY_NAME` | `str` | `""` | How the owner is named (defaults to the person id). | |
| `ALT_AGI_OWNER_PRINCIPALS` | `str` | `alt-ui,hermes-chat` | The logins that act for the owner: their UI principal and the Mattermost chat principal. Never an agent principal other than a chat principal, a role principal or a deterministic producer (production refuses to start). | Keep the default. |
| `ALT_AGI_OWNER_STRATEGIES` | `str` | `""` | Autonomous strategies the owner's alt-backend runs for them (ids from the strategy shelf), shown as their autonomous pots. | `ALT-ORB-01` when their alt-backend paper-trades it on their Alpaca account. |
| `ALT_AGI_OWNER_MATTERMOST_USER_IDS` | `str` | `""` | The owner's Mattermost user ids (where they are reached; never used to authorise). | Their Mattermost user id. |
| `ALT_AGI_WORKER_ALERT_PRINCIPALS` | `str` | `orb-worker` | The only principals that may `POST /v1/ops/alerts/worker` (read scope suffices; never agent or role principals). An environment-restricted sender gets its single environment stamped. | Match the worker's token name. |
| `ALT_AGI_WORKER_ALERT_TTL_MINUTES` | `int` | `60` | A worker alert auto-resolves this long after its last notification unless repeated (repeats inside it are deduplicated). | |
| `ALT_AGI_INFRA_WORKER_ALERT_PRINCIPALS` | `str` | `db-maintenance` | Worker-alert senders whose alerts are infrastructure (`team=infra`): alt-infra's HolmesGPT investigates them and they are never forwarded to Hermes. Other worker alerts are `team=domain`. | |
| `ALT_AGI_MONITORING_HEARTBEAT_STALE_SECONDS` | `int` | `600` | Alertmanager `Watchdog` heartbeat older than this → `monitoring.status=stale`. | |
| `ALT_AGI_ALERTMANAGER_REPEAT_INTERVAL_SECONDS` | `int` | `14400` | Alertmanager route `repeat_interval`; a firing alert not re-notified within 3× this is resolved `stale`. | Match your Alertmanager route. |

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
```

> [!CAUTION]
> Never commit `ALT_AGI_API_TOKEN` or any secret to git. Use a `.env` file (add `.env` to `.gitignore`) or a secrets manager. Rotating a leaked token requires a service restart.

**Security:** Never commit `.env` to git. Add `.env` to `.gitignore`.

## Next steps

- [Production Deployment](../deployment/production.md) — where production lives (rrbanda/alt-infra) and the runtime constraints
- [Error Codes](error-codes.md) — HTTP status codes and validation error formats
- [Monitoring](../deployment/monitoring.md) — Prometheus scrape config uses the API token for authentication
