# AGENTS.md — Altoguarda Intelligence Engine

> Read this file before making any changes to alt-agi.
> It describes the system accurately enough for a coding agent to regenerate it from scratch.
> Every list below was checked against the code at the commit that last touched this file
> (endpoints from the FastAPI OpenAPI spec + `api/auth.py::required_scope`, config from
> `Settings.model_fields`, migrations from `MIGRATIONS`, tools from `TOOL_NAMES`). When you change
> code that one of these lists mirrors, update the list in the same PR.

---

## What this system is and is not

**alt-agi** is a FastAPI REST service that provides typed, evidence-backed intelligence to any
algorithmic trading strategy across Paper and Live environments. It persists everything in an
embedded DuckDB database on a named Podman volume. Strategy and environment are runtime scope
parameters — the system is not tied to one strategy or execution mode (the reference consumer is the
alt-backend ALT-ORB-01 opening-range-breakout worker).

It is **not** a trading engine, broker client or agent harness. It never submits orders and never
changes the trading strategy itself (a passing experiment ends as an *open* alt-backend PR that a
human merges).

Two producer tiers:

- **Deterministic pipeline** (`alt_agi/pipeline/`, no LLM on the decision path) — premarket regime,
  premarket scan, event calendar, eligibility, catalysts and candidate ranking. These are the
  **decision of record** the worker reads.
- **Agent tier** (`alt_agi/agent_tier/`) — **mandatory (ON in every deployment) and off the order
  path**. A pluggable agent harness; the reference implementation is **Hermes** (NousResearch
  `hermes-agent` v1.0.5, pinned by digest, API server on :8642). It runs a post-close schedule
  (session-debrief, regime-review, catalyst-review, pipeline-audit, strategy-optimization) and
  on-demand skills. Its outputs are advisory (`AdvisoryAnalysis`, `ExecutionAnalysis`,
  experiments) and never supersede or replace deterministic records or affect sizing. Its purpose is
  to *prove* that agentic work adds value (findings → auto-filed issues, experiments → verdicts,
  measured by `GET /v1/agent/value`). The agent reaches alt-agi **only through the typed tools of
  alt-agi's own MCP server** (`/mcp`, streamable HTTP), authenticated with its own write-scoped
  principal.

---

## Repository structure

```
alt_agi/
├── main.py            # FastAPI app + lifespan: startup config validation (production refusals), DuckDatabase,
│                      # kill-switch restore, starts/stops the scheduler (app.state.runtime), MCP lifespan;
│                      # CORS, X-Request-ID, body-limit and admin-audit middleware; /metrics
├── config/            # Settings (pydantic-settings, ALT_AGI_* prefix, .env) — every field in the table below;
│                      # one flat Settings composed of grouped, validated sections (server, auth, storage, ops,
│                      # providers, extractors, pipeline, agent, experiments); secrets are SecretStr; roles.py is
│                      # the single principal → role registry (role lists, confinement, startup conflicts)
├── cli.py             # `alt-agi` click CLI: serve, health, skills, fixture-import, db-restore, extractor-eval
├── client.py          # IntelligenceClient — Python HTTP client used by the CLI
├── runtime.py         # AppRuntime — per-process mutable state as typed slots (get_runtime().slot(Cls));
│                      # modules use accessors (runner.state(), service.state(), events.bus(), ...), no globals
├── scheduler/         # ONE asyncio loop for every background job: core.py (Interval / DailyAtET triggers,
│                      # Retry, groups, idempotency keys, one run in flight per job), jobs.py (the job table:
│                      # backup, purge, ops.freshness_monitor, pipeline.poll, agent group)
├── events.py          # In-memory SSE event bus — 100 subscribers max, 100-event queues, 50-event replay ring
├── market_calendar.py # NYSE holidays + early closes (algorithmic): is_trading_day, next/previous_trading_day,
│                      # session_date_et, session_close_et, monthly_opex_date, is_quarterly_expiration_month
├── observability.py   # altagi_* Prometheus metrics (providers, freshness, pipeline, kill switch, backup, purge, DB, agent)
├── services/          # use cases (typed command + explicit principal → domain errors); never import api
│   ├── principals.py     # Principal, token parsing/authentication, roles, environment-access rule
│   ├── provenance.py     # write-side provenance rules (deterministic producers, agent principals, grounding)
│   ├── intelligence/     # validation, publish (PublishIntelligence), queries (list/history/export/premarket)
│   ├── snapshots.py      # snapshot validation + rows (also the pipeline auto-import), create/list/get
│   ├── backend_import.py # POST /v1/import/backend + store_backend_snapshots (post-close import)
│   ├── experiments/      # catalog, create, claim, evaluation, runner, promotions, results, queries
│   ├── copilot.py        # copilot request guards + read rules (COPILOT_ANSWER visibility)
│   ├── risk.py, quarantine.py, db_admin.py, ops_alerts.py
├── api/                  # thin HTTP adapters: parse → call a service → serialize (contracts.errors → HTTP
│   │                     # in api/errors.py only; dict bodies kept where typing would change the OpenAPI golden)
│   ├── auth.py           # HTTP side of auth: required_scope() policy, ROLE_ALLOWLISTS, require_token
│   ├── provenance.py     # re-export shim of services/provenance.py
│   ├── audit.py          # AdminAuditMiddleware + GET /v1/audit/admin (append-only admin_audit_log)
│   ├── bodylimit.py      # 413 above MAX_REQUEST_BODY_BYTES (2 MB) / MAX_LARGE_REQUEST_BODY_BYTES (32 MB)
│   ├── ratelimit.py      # per-principal limits: /v1/market-data/*, POST /v1/analytics/performance, /mcp, /v1/ops/alerts*,
│   │                     #   POST /v1/copilot/requests
│   ├── health.py         # GET /health (unauthenticated) and /health/trading-ready (deep readiness check)
│   ├── snapshots.py      # POST/GET /v1/snapshots, /{id}; trusted_candidate_producers filter
│   ├── intelligence.py   # POST/GET /v1/intelligence, /{id}, /history, /export, /skill-coverage, /generating; /v1/premarket-scan
│   ├── analytics.py      # POST /v1/analytics/{market,ranking,portfolio,execution,performance}; GET /v1/analytics/timeseries
│   ├── market_data.py    # GET /v1/market-data/{daily,intraday,regime-inputs,sec-filings,news,etf-flow,gap-scanner,
│   │                     #   sector-uptrend,earnings-calendar,economic-calendar}
│   ├── event_risk.py     # GET /v1/market-data/{event-calendar,eligibility}
│   ├── experiments.py    # /v1/experiments + the experiment loop (catalog, claim, runner-*, promotions, reversals, proof)
│   ├── agent_runs.py     # GET /v1/agent/runs[/{id}], /v1/agent/status, POST /v1/agent/runs (admin)
│   ├── copilot.py        # Strategy Copilot: POST /v1/copilot/requests, GET /v1/copilot/requests/{id}
│   ├── agent_value.py    # /v1/agent/findings[...], escalations + issue callbacks, /v1/agent/value
│   ├── extractors.py     # /v1/extractors/{runs,tasks} — LLM extractor provenance
│   ├── pipeline.py       # GET /v1/pipeline/{status,runs}, POST /v1/pipeline/trigger
│   ├── session.py        # GET /v1/session/{today,stream,events/stats,history,dates} — dashboard + SSE
│   ├── ops.py            # GET /v1/ops/freshness; ops alerts: POST /v1/ops/alerts/{webhook,worker}, GET /v1/ops/alerts
│   ├── risk.py           # persisted kill switch (/v1/risk/*), position sizing
│   ├── db_admin.py       # GET /v1/db/stats, POST /v1/db/{purge,checkpoint}
│   ├── backup.py         # POST /v1/db/backup, GET /v1/db/backups
│   ├── imports.py        # POST /v1/import/backend (provenance-verified, fail closed)
│   ├── quarantine.py     # POST /v1/quarantine/snapshots/{id}, GET /v1/quarantine/log
│   └── skills.py         # GET /v1/skills[/{name}] — repository metadata only
├── pipeline/
│   ├── runner.py         # scheduler job pipeline.poll (PIPELINE_ENABLED): time-windowed jobs, CANDIDATES polling, circuit
│   │                     # breaker, dedicated executor; deterministic only — never calls the agent harness
│   ├── deterministic.py  # DeterministicSkillRunner facade (same public methods): scope, clock (now/_now_utc),
│   │                     # transport (_get/_post), circuit breaker; re-exports the skills' helpers
│   ├── skills/           # one module per skill, fetch → compute (pure) → publish: regime, catalyst
│   │                     # (classifier: analytics/catalyst_classify), ranking (+ ranking_features), premarket, event_calendar,
│   │                     # eligibility, halts (HaltLiftTracker); common = ids, supersession, publish helpers
│   ├── transport.py      # ALT_AGI_PIPELINE_TRANSPORT: HttpTransport, ShadowTransport (both), api_get (runner reads)
│   ├── inprocess.py      # InProcessTransport: the pipeline's REST calls served by the services as the pipeline
│   │                     # principal (same auth/scope/rate-limit/validation/serialisation), thread → app loop bridge
│   └── event_risk.py     # build_event_calendar(), build_eligibility() — injectable providers
├── agent_tier/
│   ├── service.py        # start_run (one active run), AGENT_SCHEDULE scheduler (slots, bounded retries),
│   │                     # scheduler jobs, shutdown; re-exports the modules below
│   ├── catalog.py        # AGENT_SKILLS allowlist, inline SKILL.md text, run scope args, start errors
│   ├── execution.py      # one run: harness submit → verify → record; token accounting; stray/orphan stops
│   ├── verification.py   # _verify (what verified=true means) and the justified no-op outcome
│   ├── schedule.py       # AGENT_SCHEDULE parsing, slot retry constants, scheduled run args
│   ├── budget.py         # daily token budget / per-run cap state
│   ├── skill_outputs.py  # SKILL_SPECS: expected analysis_kind / typed outputs, scope (account|public), no-op rules
│   ├── evidence/         # grounding (package: entries, run_scope, exposure, claims, grounding, checks): render_evidence(), check_write(), run scope, number checks, claim environments
│   ├── scope.py          # write scope stamped from the active run, data scope, read-only-run refusal
│   ├── publishing.py     # advisory / execution / experiment request objects → REST bodies (evidence rendered)
│   ├── read_evidence.py  # evidence-ledger recording of agent reads; reference resolution
│   ├── read_queries.py   # typed read-tool requests → REST query params
│   ├── read_views.py     # payload trimming policy (summaries, trimmed bars/news, after-session marks)
│   ├── refs.py           # compute by reference ({ref, path} | {given}) against the evidence ledger
│   ├── safe_calc.py      # AST-whitelist arithmetic for the `calc` tool (no eval/exec)
│   ├── experiment_no_op.py # strategy-optimization no-op justification (queue full / no catalog / duplicate)
│   ├── copilot.py        # Strategy Copilot: request sanitising / run args, COPILOT_ANSWER checks
│   ├── post_close_import.py # shim → services/post_close_import.py (post-close backend import)
│   ├── escalation.py     # findings → GitHub issue title/body/labels (public-only, redaction, daily caps)
│   ├── value.py          # GET /v1/agent/value report + autonomous verdict + agent gauges
│   └── gateway.py        # cached GET {AGENT_URL}/v1/models probe
├── mcp_server/
│   ├── server.py         # facade: FastMCP instance + TOOL_NAMES; tools in read_tools.py / research_tools.py / write_tools.py
│   ├── core.py           # FastMCP instance, in-process REST calls, refusal → tool error, ledger run
│   ├── models.py         # typed tool inputs / outputs (schemas frozen by tests/golden)
│   ├── read_tools.py     # read tools — thin wrappers delegating to agent_tier read_*
│   ├── research_tools.py # read tools — value checks, calc, experiments, market data
│   ├── write_tools.py    # write tools — build agent_tier.publishing request objects
│   └── asgi.py           # /mcp: bearer auth + rate limit in front of the stateless streamable-HTTP transport
├── adapters/             # agent_harness (Hermes /v1/runs + SSE), backend (alt-backend export API), econ_calendar
│                         # (Fed/BLS/BEA/Census), nasdaq_public (earnings, splits, halts RSS), yahoo_finance,
│                         # yahoo_events, sec_edgar, marketaux, tickertrace, tradingview_screener (vendored),
│                         # polymarket (log-only odds), nemotron_decision, public_http (fetch + TTL cache),
│                         # data_errors (typed provider errors), fixture
├── extractors/           # optional schema-constrained LLM classification of 8-K/headline text, recorded as SHADOW
│                         # features on catalyst items (never changes status/boost); extractor_runs provenance
├── analytics/            # pure deterministic math: technical, market, performance, portfolio, execution, ranking,
│                         # research, risk (position sizing, halt signals), experiment_eval (verdicts, paired t-test),
│                         # proof_card (experiment proof card: readiness, digest, PR-body markdown)
│                         # intel_gate_value (does the intelligence gate help? verdict + seeded bootstrap)
│                         # catalyst_classify (keyword / 8-K item catalyst classifier + optional Nemotron)
├── contracts/
│   ├── core.py           # Pydantic v2 models (see "Models")
│   ├── advisory.py       # AdvisoryAnalysis (advisory_only: true; checks/defects for PIPELINE_AUDIT)
│   ├── experiments.py    # experiment-loop contracts (catalog, variant, plan, runner result, corners, fidelity)
│   ├── proof_card.py     # ExperimentProofCard (GET /v1/experiments/{id}/proof)
│   └── export_schemas.py # regenerates contracts/v1/*.json + index.json
├── storage/
│   ├── duckdb_database.py    # DuckDatabase: single-writer executor, apply_schema(), MIGRATIONS (from migrations/)
│   ├── migrations/           # one frozen, self-contained module per schema version (m0001 base DDL … m0018);
│   │                         # imports only stdlib/duckdb/migrations._* (tests/unit/test_migrations_frozen.py)
│   ├── repos/                # ALL SQL lives under storage/ (guard: tests/unit/test_storage_boundary.py):
│   │                         # isolation.py (isolation_clause, strategy_clause, pit_relation), common.py
│   │                         # (ConflictError, now_utc, insert_once, in_transaction), snapshots / intelligence /
│   │                         # experiments / purge / quarantine repos, extractor_runs, freshness, agent_value,
│   │                         # agent_records, account_evidence (query objects for agent_tier / analytics / ops)
│   ├── duckdb_repositories.py # re-export facade over repos/ (existing imports keep working)
│   ├── digests.py            # canonical SHA-256 content digests (idempotency / conflict detection)
│   ├── ops_store.py          # kill-switch state + append-only risk_halt_events / admin_audit_log
│   ├── agent_runs.py         # agent_runs ledger
│   ├── evidence_ledger.py    # agent_evidence (per-run evidence ledger)
│   ├── agent_findings.py     # agent_findings + agent_finding_issues
│   ├── experiment_loop.py    # experiment_catalogs + experiment_lifecycle
│   ├── experiment_forward.py # v1.7 forward-window claims (ForwardClaims mixin of ExperimentLoopRepo)
│   ├── experiment_loop_support.py # lifecycle JSON codecs + ExperimentRules (plan rules injected by services)
│   ├── experiments_eval.py   # experiment_outcome_counts(db) — value-report hook
│   ├── ops_alerts.py         # ops_alerts, ops_alert_events, ops_monitoring_heartbeat
│   ├── backup.py             # EXPORT DATABASE backups, offline restore, daily schedule
│   ├── migrate_sqlite.py / verify_migration.py  # legacy one-way SQLite → DuckDB migration
└── ops/
    ├── freshness.py      # expected-record freshness + 60 s monitor loop (gauges, stale-alert sweep)
    ├── alerts.py         # ops alerts: Alertmanager webhook v4 + worker alerts → DuckDB + SSE
    └── purge.py          # retention purge (manual + daily scheduled)

contracts/v1/              # 25 exported JSON Schemas + index.json (SHA-256 per schema); contracts/agent-harness-api.yaml
skills/                    # 10 agent skills (SKILL.md, MCP tools only) + _shared/context.md (see "Agent skills")
agent-profiles/hermes/altagi/config.yaml  # Hermes profile: MCP connection, disabled toolsets, no skill discovery
scripts/file_agent_issues.py  # HOST-side issue filer (gh CLI) for auto-escalated findings
scripts/smoke_test.sh, scripts/clean-start.sh
deploy/alerts/alt-agi.rules.yml  # Prometheus alert rules
docs/                      # mkdocs site (concepts, guides, deployment, reference)
postgres-init/             # PostgreSQL role init scripts for compose.dev.yaml fresh starts
vendor/                    # vendored tradingview-screener (on pytest's pythonpath)
tests/{unit,contract,integration,workflows,eval}  # default suite (in-memory DuckDB, fake Hermes in tests/fakes)
tests/agent/               # needs a live Hermes gateway; not in the default run
```

---

## Configuration — every `Settings` field with its default

All variables use the `ALT_AGI_` prefix (environment or `.env`). Booleans accept `true/false`.

| Variable | Default | Notes |
|---|---|---|
| **Core** | | |
| `ALT_AGI_ENVIRONMENT` | `development` | `test`/`fixture` skip auth (anonymous admin); `production` enables the startup refusals below and JSON logs |
| `ALT_AGI_HOST` / `ALT_AGI_PORT` | `0.0.0.0` / `8090` | |
| `ALT_AGI_DB_PATH` | `/data/intelligence.duckdb` | `:memory:` for tests; relative paths made absolute |
| `ALT_AGI_API_URL` | `http://localhost:8090` | base URL the in-process pipeline / MCP tools call |
| `ALT_AGI_LOG_LEVEL` | `INFO` | |
| `ALT_AGI_HTTP_TIMEOUT_SECONDS` | `15.0` | |
| `ALT_AGI_CORS_ORIGINS` | `""` | empty blocks CORS; comma list; `*` dev only (production refuses) |
| `ALT_AGI_DOCS_ENABLED` | `true` | `/docs`, `/redoc`, `/openapi.json` |
| `ALT_AGI_METRICS_PUBLIC` | `false` | `/metrics` needs read scope unless true |
| `ALT_AGI_MAX_REQUEST_BODY_BYTES` | `2097152` | 413 above (every request, `/mcp` included) |
| `ALT_AGI_MAX_LARGE_REQUEST_BODY_BYTES` | `33554432` | POST snapshots / intelligence, PUT experiment catalog, runner-result, results |
| **Auth & principals** | | |
| `ALT_AGI_API_TOKENS` | `""` | JSON list `[{"name", "token_sha256"\|"token", "scopes": [read\|write\|admin], "environments"?: [...]}]` |
| `ALT_AGI_API_TOKEN` | `""` | deprecated single admin token, principal `legacy-api-token` (startup warning) |
| `ALT_AGI_PIPELINE_API_TOKEN` | `""` | plaintext token the in-process pipeline uses (falls back to `API_TOKEN`) |
| `ALT_AGI_DETERMINISTIC_PRODUCERS` | `pipeline,legacy-api-token,anonymous-test` | |
| `ALT_AGI_CANDIDATE_SNAPSHOT_PRODUCERS` | `pipeline` | CANDIDATES producers the pipeline ranks (+ pipeline principal + admins; + `anonymous-test` only when auth is off, + `legacy-api-token` only when `API_TOKEN` is set; never role/agent principals) |
| `ALT_AGI_TRADE_SNAPSHOT_PRODUCERS` | `orb-worker` | TRADE_OUTCOME / DECISION / SIGNALS producers (+ pipeline principal + admins; + `anonymous-test` only when auth is off, + `legacy-api-token` only when `API_TOKEN` is set; never role/agent principals) |
| `ALT_AGI_CATALYST_VETO_SYMBOL_BUDGET` / `_BUDGET_WINDOW_SECONDS` | `300` / `60` | per-principal symbols per window on `/v1/market-data/catalyst-vetoes` (429 beyond) |
| `ALT_AGI_AGENT_PRINCIPALS` | `hermes` | |
| `ALT_AGI_ISSUE_FILER_PRINCIPALS` | `issue-filer` | |
| `ALT_AGI_EXPERIMENT_RUNNER_PRINCIPALS` | `experiment-runner` | |
| `ALT_AGI_EXPERIMENT_PROMOTER_PRINCIPALS` | `experiment-promoter` | |
| `ALT_AGI_MONITORING_PRINCIPALS` | `monitoring` | role principal for Alertmanager / Prometheus (webhook + `/metrics` only; exactly `["write"]`) |
| `ALT_AGI_WORKER_ALERT_PRINCIPALS` | `orb-worker` | only principals that may `POST /v1/ops/alerts/worker` (read scope suffices; never agent or role principals) |
| **Rate limits** (per principal, moving window) | | |
| `ALT_AGI_RATE_LIMIT_ENABLED` | `true` | |
| `ALT_AGI_RATE_LIMIT_MARKET_DATA` | `300/minute` | `/v1/market-data/*` |
| `ALT_AGI_RATE_LIMIT_HEAVY_ANALYTICS` | `60/minute` | `POST /v1/analytics/performance` |
| `ALT_AGI_RATE_LIMIT_MCP` | `300/minute` | `/mcp` |
| `ALT_AGI_RATE_LIMIT_OPS_ALERTS` | `300/minute` | `/v1/ops/alerts*` |
| `ALT_AGI_RATE_LIMIT_COPILOT` | `10/hour` | accepted `POST /v1/copilot/requests` (each starts an agent run) |
| **Data providers** | | |
| `ALT_AGI_BACKEND_BASE_URL` / `ALT_AGI_BACKEND_READ_TOKEN` | `""` / `""` | alt-backend export API; unset → import 503, no auto/post-close import |
| `ALT_AGI_MARKETAUX_API_TOKEN` | `""` | unprefixed `MARKETAUX_API_TOKEN` also accepted |
| `ALT_AGI_SEC_EDGAR_USER_AGENT` | `""` | unprefixed `SEC_EDGAR_USER_AGENT` also accepted; warning when unset |
| `ALT_AGI_BLS_USER_AGENT` | `""` | BLS iCal contact UA; falls back to SEC UA; empty → BLS source skipped |
| `ALT_AGI_POLYMARKET_MARKETS` | `""` | JSON list of fixed `{event_type, date, slug}` → log-only `EventCalendar.event_odds` |
| `ALT_AGI_YAHOO_TIMEOUT_SECONDS` | `10.0` | yfinance `history(timeout=)` |
| **Storage lifecycle** | | |
| `ALT_AGI_BACKUP_DIR` / `_RETENTION_COUNT` | `/data/backups` / `7` | |
| `ALT_AGI_BACKUP_SCHEDULE_ENABLED` / `_TIME_ET` | `true` / `16:30` | daily on NYSE trading days (not for `:memory:`) |
| `ALT_AGI_PURGE_SCHEDULE_ENABLED` / `_TIME_ET` | `true` / `16:45` | daily `dry_run=false` purge, only after a backup completed today |
| `ALT_AGI_INTEL_RETENTION_DAYS` | `90` | 0 disables the category |
| `ALT_AGI_SNAPSHOT_RETENTION_DAYS` | `90` | |
| `ALT_AGI_FIXTURE_RETENTION_DAYS` | `7` | SYNTHETIC_FIXTURE / QUARANTINED_FIXTURE |
| `ALT_AGI_AGENT_AUDIT_RETENTION_DAYS` | `90` | finished agent_runs (+ evidence), extractor_runs |
| `ALT_AGI_DB_ALERT_ROW_THRESHOLD` | `100000` | |
| `ALT_AGI_DB_VOLUME_SIZE_BYTES` | `0` | volume size for the >80% alert; 0 = filesystem total |
| **Ops alerts** | | |
| `ALT_AGI_ALERT_EVENT_RETENTION_DAYS` / `_RESOLVED_RETENTION_DAYS` | `30` / `30` | purge of `ops_alert_events` / resolved `ops_alerts`; 0 = keep |
| `ALT_AGI_WORKER_ALERT_TTL_MINUTES` | `60` | worker alert auto-resolves unless repeated (repeats inside it deduplicated) |
| `ALT_AGI_MONITORING_HEARTBEAT_STALE_SECONDS` | `600` | Watchdog heartbeat older than this → `monitoring.status=stale` |
| `ALT_AGI_ALERTMANAGER_REPEAT_INTERVAL_SECONDS` | `14400` | firing Alertmanager alert not re-notified within 3× → resolved `stale` |
| **Deterministic pipeline** | | |
| `ALT_AGI_PIPELINE_ENABLED` | `false` | explicit opt-in |
| `ALT_AGI_PIPELINE_POLL_INTERVAL_SECONDS` | `30` | |
| `ALT_AGI_PIPELINE_MAX_RUNTIME_SECONDS` | `90` | circuit breaker per CANDIDATES chain |
| `ALT_AGI_PIPELINE_INSTALLATION_ID` | `pipeline-runner-01` | |
| `ALT_AGI_PIPELINE_EXECUTOR_WORKERS` | `4` | dedicated thread pool |
| `ALT_AGI_PIPELINE_TRANSPORT` | `http` | how the pipeline calls alt-agi's own use cases: `http` (REST over `API_URL`), `inprocess` (services called directly as the pipeline principal, same rules), `both` (HTTP authoritative + in-process shadow comparison, `altagi_pipeline_transport_mismatches_total`) |
| `ALT_AGI_PIPELINE_ENVIRONMENTS` | `paper` | comma list of paper\|live polled for CANDIDATES (must fit the pipeline token's environments) |
| `ALT_AGI_PIPELINE_NEMOTRON_URL` | `""` | optional Nemotron Decision classifier; keyword fallback |
| `ALT_AGI_PIPELINE_NEMOTRON_CONFIDENCE_THRESHOLD` | `0.75` | |
| **LLM extractors** (shadow features only; `docs/concepts/extractors.md`) | | |
| `ALT_AGI_EXTRACTOR_ENABLED` | `false` | |
| `ALT_AGI_EXTRACTOR_PROVIDER` | `openai` | `openai` (any OpenAI-compatible endpoint) \| `nemotron` |
| `ALT_AGI_EXTRACTOR_URL` / `_API_KEY` / `_MODEL` | `""` / `""` / `""` | key never logged/recorded; pin the model version |
| `ALT_AGI_EXTRACTOR_TIMEOUT` | `8.0` | |
| `ALT_AGI_EXTRACTOR_RESPONSE_FORMAT` | `json_schema` | `json_schema` \| `json_object` \| `none` |
| `ALT_AGI_EXTRACTOR_SEED` | `7` | |
| `ALT_AGI_EXTRACTOR_MAX_TOKENS` | `600` | |
| `ALT_AGI_EXTRACTOR_BUDGET_SECONDS` | `20.0` | per catalyst-research run |
| `ALT_AGI_EXTRACTOR_MAX_CONCURRENCY` | `4` | |
| `ALT_AGI_EXTRACTOR_PIPELINE_TASKS` | `catalyst_classification,dilution_detection` | |
| `ALT_AGI_EXTRACTOR_CACHE_TTL_SECONDS` | `43200` | |
| **Agent tier** | | |
| `ALT_AGI_AGENT_REQUIRED` | unset | unset = true exactly when `ENVIRONMENT=production` |
| `ALT_AGI_AGENT_URL` | `""` | gateway base URL (e.g. `http://hermes:8642`); enables runs + schedule |
| `ALT_AGI_AGENT_API_KEY` | `""` | gateway bearer (= Hermes `API_SERVER_KEY`) |
| `ALT_AGI_AGENT_MODEL` | `""` | empty = the profile's model; records get `model_id="agent:<model>"` |
| `ALT_AGI_AGENT_RUNS_PATH` | `/v1/runs` | |
| `ALT_AGI_AGENT_RUN_TIMEOUT_SECONDS` | `900.0` | wall clock per run; on expiry the run is stopped |
| `ALT_AGI_AGENT_SCHEDULE` | `session-debrief@16:15,regime-review@16:20,catalyst-review@16:25,pipeline-audit@16:30,strategy-optimization@16:40` | ET; each time ≥ 16:00 and < 20:00; known skills with a SKILL.md; no duplicates |
| `ALT_AGI_AGENT_SCHEDULE_STRATEGY_ID` / `_ENVIRONMENT` | `ALT-ORB-01` / `paper` | old `AGENT_DEBRIEF_*` names accepted |
| `ALT_AGI_AGENT_POLL_INTERVAL_SECONDS` | `60` | agent loop (probe, metrics, schedule, import) |
| `ALT_AGI_AGENT_DAILY_TOKEN_BUDGET` | `0` | 0 = unlimited (owner decision: quality over cost); >0 skips runs once exhausted |
| `ALT_AGI_AGENT_MAX_TOKENS_PER_RUN` | `0` | >0 only flags `runtime.over_token_cap`; never stops a run |
| `ALT_AGI_AGENT_GATEWAY_PROBE_TTL_SECONDS` / `_TIMEOUT_SECONDS` | `60` / `5.0` | |
| `ALT_AGI_EVIDENCE_MAX_PAYLOAD_BYTES` | `262144` | kept payload per evidence entry |
| `ALT_AGI_EVIDENCE_MAX_ENTRIES_PER_RUN` | `2000` | |
| `ALT_AGI_EVIDENCE_MAX_RUN_PAYLOAD_BYTES` | `10000000` | total kept payload per run (10 MB) |
| `ALT_AGI_AGENT_AUTO_ESCALATE_SEVERITIES` | `blocker,high` | empty disables escalation |
| `ALT_AGI_AGENT_AUTO_ESCALATE_ENVIRONMENTS` | `public` | add paper/live only for a private tracker |
| `ALT_AGI_AGENT_MAX_ESCALATIONS_PER_DAY` | `3` | 0 = none |
| `ALT_AGI_AGENT_VALUE_START_DATE` | `""` | empty = first verified scheduled run (persisted in `metadata`) |
| `ALT_AGI_AGENT_VALUE_MIN_DAYS` / `_MIN_CONFIRMED` | `28` / `3` | |
| `ALT_AGI_MCP_ENABLED` | unset | unset → `/mcp` served iff `AGENT_URL` is set; off → 404 |
| **Experiment loop** (`docs/concepts/experiment-loop.md`) | | |
| `ALT_AGI_EXPERIMENT_WINDOW_YEARS` / `_SPLIT_FRACTION` / `_MIN_REPLICATION_DAYS` | `3` / `0.7` / `250` | stamped into each plan at creation |
| `ALT_AGI_EXPERIMENT_MIN_TRADES` / `_MIN_OOS_TRADES` | `1000` / `300` | |
| `ALT_AGI_EXPERIMENT_MIN_DELTA_R` / `_MAX_P` | `0.02` / `0.05` | |
| `ALT_AGI_EXPERIMENT_MAX_DD_WORSENING` / `_SHARPE_TOLERANCE` | `0.02` / `0.05` | |
| `ALT_AGI_EXPERIMENT_CLAIM_TTL_HOURS` / `_MAX_ATTEMPTS` | `24.0` / `3` | |
| `ALT_AGI_EXPERIMENT_MAX_QUEUED` / `_MAX_PER_RUN` | `3` / `1` | agent caps (409 queue full / run limit) |
| `ALT_AGI_EXPERIMENT_MAX_DUPLICATE_NO_OPS` / `_DUPLICATE_NO_OP_WINDOW_DAYS` | `2` / `7` | |
| `ALT_AGI_EXPERIMENT_FORWARD_EVERY_DAYS` / `_FORWARD_CONFIRMED_EVERY_DAYS` / `_FORWARD_MIN_DAYS` | `20` / `60` / `60` | |
| `ALT_AGI_EXPERIMENT_FORWARD_MIN_TRADES` / `_FORWARD_MIN_OOS_TRADES` | `200` / `50` | |
| **Strategy Copilot** (`docs/concepts/strategy-copilot.md`) | | |
| `ALT_AGI_COPILOT_PRINCIPALS` | `alt-ui` | human / UI principals (write) that may submit requests; admin principals may too; never agent / role / deterministic |
| `ALT_AGI_COPILOT_BLACKOUT_ET` | `16:00-17:30` | trading days: no new request (409 `COPILOT_SCHEDULE_WINDOW` + Retry-After); from the close on early-close days; ends ≥ last `AGENT_SCHEDULE` slot + 30 min; empty disables |
| `ALT_AGI_COPILOT_MAX_TEXT_CHARS` | `2000` | 422 above (1–10000) |
| `ALT_AGI_COPILOT_RUN_TIMEOUT_SECONDS` | `600` | per copilot run, capped by `AGENT_RUN_TIMEOUT_SECONDS` |
| `ALT_AGI_COPILOT_MAX_PROPOSALS` | `3` | runnable experiments per copilot run (1–3; replaces `EXPERIMENT_MAX_PER_RUN` for it) |

**Startup refusals in `production`** (`main.py::_validate_startup_config`): no token; a known
default/placeholder token (`KNOWN_DEFAULT_TOKENS`); CORS `*`; `PIPELINE_ENABLED=true` with a pipeline
token that does not authenticate to a write-scoped `DETERMINISTIC_PRODUCERS` principal; role principals
(runner, promoter, issue filer, monitoring) overlapping agent principals / deterministic producers /
CANDIDATES producers, or not holding exactly `["write"]`; `COPILOT_PRINCIPALS` overlapping agent / role
principals or deterministic producers; worker-alert principals that are agent or role
principals; and, while `agent_required`: missing `AGENT_URL`, missing or placeholder `AGENT_API_KEY`, MCP
disabled, empty/invalid `AGENT_SCHEDULE`, negative or inconsistent token budgets, no write-scoped agent
principal, an agent principal with admin scope, `AGENT_SCHEDULE_ENVIRONMENT` not paper/live or outside the
agent principal's environments. Non-production logs the same problems as warnings. Invalid
`API_TOKENS`, rate-limit strings or `PIPELINE_ENVIRONMENTS` fail startup everywhere.

---

## Security model

### Scopes and endpoint policy (`api/auth.py`)

Scopes are hierarchical: `admin` ⊇ `write` ⊇ `read`. Tokens are SHA-256 hashed and compared in
constant time against every configured digest. `required_scope(method, path)`:

- **read** — every GET/HEAD/OPTIONS, `POST /v1/analytics/*` (pure computations) and
  `POST /v1/ops/alerts/worker` (read at the policy layer; the endpoint requires a
  `WORKER_ALERT_PRINCIPALS` name — 403 `PRINCIPAL_NOT_ALLOWED` otherwise).
- **admin** — `POST /v1/db/{purge,checkpoint,backup}`, `/v1/pipeline/trigger`, `/v1/risk/{halt,reinstate}`,
  `POST /v1/agent/runs`, `/v1/quarantine/*`, `/v1/import/*`, `POST /v1/agent/findings/{id}/review`,
  `POST /v1/experiments/{id}/promotion`; GET `/v1/audit/*` and `/v1/db/backups`. Every admin request
  (allowed or denied) is written to `admin_audit_log`.
- **write + copilot check** — `POST /v1/copilot/requests`: a `COPILOT_PRINCIPALS` name or an admin
  principal; agent principals and deterministic producers → 403 `COPILOT_FORBIDDEN` (role principals
  are confined away: 403 `ROLE_PRINCIPAL_FORBIDDEN`). `GET /v1/copilot/requests/{id}` (read): the
  requester, a `COPILOT_PRINCIPALS` name or admin; never an agent principal.
- **write** — every other mutating request. `POST /v1/agent/findings/{id}/issue-filed|issue-state` are
  write at the policy layer plus an endpoint check (issue-filer principal or admin, never an agent;
  audited explicitly). The runner/promoter endpoints are write plus named-principal checks in
  `api/experiments.py` (403 for anyone else, admin included; an agent principal or deterministic
  producer gets 403 `ROLE_CONFLICT`).
- Unauthenticated: `GET /health` only (plus `/metrics` when `METRICS_PUBLIC=true`, and the docs).
  No tokens configured outside test/fixture → 503.

### Principals

- Principals come from `ALT_AGI_API_TOKENS` (`name`, `token_sha256`|`token` ≥ 16 chars, `scopes`,
  optional `environments`); the legacy `ALT_AGI_API_TOKEN` is the admin principal `legacy-api-token`.
  `produced_by` on intelligence (migration 3) and snapshots (migration 17) is the authenticated
  principal, never the body. Test/fixture environments use the anonymous admin `anonymous-test`.
- **Deterministic producers** (`DETERMINISTIC_PRODUCERS`) alone may claim `model_id=deterministic`
  (403) and write the operational typed outputs (`OPERATIONAL_TYPED_OUTPUTS`: MarketRegimeAssessment,
  CatalystAssessment, CandidateRanking, PremktScanResult, EventCalendar, EligibilityAssessment,
  TradeSignal, PositionSizeRecommendation — 403 for anyone else, admin included; correct a bad record
  by quarantining it). They may supersede records whose `produced_by` is NULL, `legacy-api-token` or
  another deterministic producer; everyone else only its own records (admin: any). An idempotent replay
  returns `created: false` before the ownership rule is evaluated.
- **Agent principals** (`AGENT_PRINCIPALS`, default `hermes`, write scope, never admin): writes must
  cite the producer_run_id of the **active** alt-agi agent run, may publish only
  `ADVISORY_TYPED_OUTPUTS` (AdvisoryAnalysis, ExecutionAnalysis, PerformanceEvaluation,
  ExperimentSpecification, ExperimentResult), never `POST /v1/snapshots` or `POST /v1/extractors/runs`
  (403 `AGENT_WRITE_FORBIDDEN`), and must be grounded in the run's evidence ledger (below). A non-agent
  principal may not cite an agent run id (`agr_…` or the active run) as producer_run_id (422). In
  production only agent principals may connect to `/mcp`.
- **Role principals** — `EXPERIMENT_RUNNER_PRINCIPALS` (alt-backend backtest runner),
  `EXPERIMENT_PROMOTER_PRINCIPALS` (host-side PR promoter), `ISSUE_FILER_PRINCIPALS` (host-side
  `scripts/file_agent_issues.py`), `MONITORING_PRINCIPALS` (Alertmanager / Prometheus) — are confined to `ROLE_ALLOWLISTS` whatever their scopes; anything
  else → 403 `ROLE_PRINCIPAL_FORBIDDEN`:
  - `experiment-runner`: `PUT /v1/experiments/catalog`, `POST /v1/experiments/claim`,
    `POST /v1/experiments/{id}/runner-result|runner-failure`, `GET /v1/experiments[/...]`
  - `experiment-promoter`: `GET /v1/experiments/{promotions|reversals|<id>|<id>/proof}`,
    `POST /v1/experiments/{id}/{promotion-pr|promotion-status|reversal-pr|reversal-status}`
  - `issue-filer`: `GET /v1/agent/findings[/escalations|/<id>]`,
    `POST /v1/agent/findings/{id}/{issue-filed|issue-state}`
  - `monitoring`: `POST /v1/ops/alerts/webhook`, `GET /metrics`
- **CANDIDATES snapshot producers**: the pipeline ranks only CANDIDATES snapshots whose `produced_by` is
  in `CANDIDATE_SNAPSHOT_PRODUCERS` ∪ the pipeline principal ∪ admin principals, minus role and agent
  principals (`provenance.candidate_snapshot_producers`); NULL `produced_by` is accepted only for rows
  recorded before migration 17 (cutoff in `metadata`). `GET /v1/snapshots?trusted_candidate_producers=true`
  applies this filter in SQL before `limit`. A leaked write token therefore cannot inject a watchlist.
- **Account-evidence snapshot producers**: TRADE_OUTCOME / DECISION / SIGNALS must be PAPER_ACTUAL or
  LIVE_ACTUAL (422) and come from `TRADE_SNAPSHOT_PRODUCERS` ∪ pipeline principal ∪ admins, minus role and
  agent principals (403 `UNTRUSTED_SNAPSHOT_PRODUCER`); SKIP_REPLAY must be SHADOW_SIMULATION from
  `EXPERIMENT_RUNNER_PRINCIPALS`. The lever / gate loaders and the post-close import dedupe re-apply the
  source + producer filter in SQL (`provenance.trusted_evidence_sql`; NULL `produced_by` = in-process or
  legacy, accepted). A leaked write token therefore cannot forge a lever/gate verdict or block an import.
- Runner and promoter principal sets must be disjoint (production refuses to start, dev warns).
- COPILOT_ANSWER intelligence is readable via `/v1/intelligence*` only by the requester, copilot
  principals or admin (never agents) — the `GET /v1/copilot/requests/{id}` rule.

### Environment access

A token entry with `environments` (e.g. `["paper"]`) gets 403 `ENVIRONMENT_FORBIDDEN` for any
`environment=` query outside the list (`public` always allowed; endpoints defaulting to `paper` check
explicitly), for `exclude_fixtures=false` without an `environment`, and for by-id reads / writes of a
record outside the list (PUBLIC_OBSERVATION always allowed; LIVE_ACTUAL never returned to a principal
whose list excludes `live`). Ops alerts are environment-neutral unless tagged `paper`/`live` (worker
`environment` field / Alertmanager `environment` label); tagged ones are only shown (GET, SSE,
`/v1/session/today`) to principals allowed that environment. `/v1/agent/runs`, `/v1/agent/findings` and `/v1/agent/value` filter by the
list too; SSE events carry `source_type`/`environment` and are filtered. No list = unrestricted.
Recommended: `hermes` → `["paper"]`, `alt-ui` → `["paper"]`, ORB worker and pipeline → their own environment.

### Provenance rules (`api/provenance.py`)

1. Writes with `model_id != "deterministic"` need a non-empty `producer_run_id` (422).
2. Agent principals must cite an active agent run (queued/running); the MCP server stamps it.
3. Agent principals publish advisory typed outputs only.
4. Operational typed outputs only from deterministic producers (403).
5. Agent principals never write snapshots or extractor runs (403).
6. Only agent principals may cite agent run ids.
7. **Evidence grounding + run scope** (`agent_tier/evidence/`): evidence is cited only by the
   server-minted ids of the run's own ledger; unknown / other-run ids, claims with empty
   `grounded_in`, `evidence[]` that differs from the server rendering, `reviewed_record_ids` that exist
   nowhere, experiments without supporting evidence / invalidation conditions / thesis challenge, and
   results without `evidence_ids` → 422. Every record must match its run: `skill_name`, an expected
   `analysis_kind` / typed output (`SKILL_SPECS`), `session_date`, `strategy_id`, and environment = the
   run's account environment, or `public` only for public-scope skills whose cited evidence is all
   public. Every number in a summary / claim must appear in the evidence that item cites (rounded to the
   written precision; formats and exclusions are listed in the `agent_tier/evidence` package docstring; `calc` results
   with agent-`given` inputs credit nothing); ExecutionAnalysis numbers must equal a cited
   `get_execution_analytics` output.

The hermes token is for alt-agi-started runs only: MCP calls carry no gateway run id, so attribution is
principal + the single active run. Reads outside an active run are not recorded; writes are refused.

Session dates are **US/Eastern NYSE trading days** (`market_calendar.py`), never UTC dates.

---

## Architecture

### Deterministic pipeline (`PIPELINE_ENABLED=true`) — the decision of record

The scheduler job `pipeline.poll` (`pipeline/runner.py::poll_job`) polls every `PIPELINE_POLL_INTERVAL_SECONDS` on NYSE trading days
and runs, in order, each job whose ET window is open (state is per process; failures retry next poll):

| Job | ET window | Output (skill → typed output) |
|---|---|---|
| CANDIDATES auto-import | 09:35–10:00, once per day (needs `BACKEND_BASE_URL`) | CANDIDATES snapshots via `services.backend_import` (the one import implementation, shared with `POST /v1/import/backend` and the post-close import) |
| Premarket scan | 08:00–09:28; late re-scan slot from 09:15 | `premarket-scan` → `PremktScanResult` (`premarket-scan-{date}`, late re-scan supersedes `-r<ts>`) |
| Premarket regime | 08:00–09:28, retried every 120 s while not COMPLETE | `market-regime` → `MarketRegimeAssessment` (`market-regime-{date}`) |
| Event calendar | 08:00–09:28; early slot waits for the scan until 08:45; 09:15+ slot supersedes only if the late scan added symbols | `event-calendar` → `EventCalendar` |
| Eligibility | 09:15–09:28; re-published when the assessed scan is superseded | `eligibility` → `EligibilityAssessment` (union of all same-session scan symbols) |
| Intraday halt re-check | every 5 min, 09:30 → close (early-close aware); background task, own thread, 240 s timeout | supersedes eligibility only when a symbol's `halt_status` changes (lifts debounced over 2 checks) |
| CANDIDATES chain | per trusted CANDIDATES snapshot without a ranking for its content digest; circuit breaker `PIPELINE_MAX_RUNTIME_SECONDS` | `market-regime` open refresh (`market-regime-{date}-open`, supersedes premarket), `catalyst-research` → `CatalystAssessment`, `opportunity-ranking` → `CandidateRanking` (`tier: approved\|doubtful`) |

All are published through alt-agi's own intelligence use case as the pipeline principal — over
REST with the pipeline token (`ALT_AGI_PIPELINE_TRANSPORT=http`, default) or in-process with the
same rules (`inprocess`; `both` = HTTP authoritative + in-process shadow comparison) —
(`model_id=deterministic`, `producer_run_id=pipeline-runner-{date}`). Market-wide types are stamped `strategy_id="__market__"`.
If regime or catalysts fail, the ranking still publishes with `REGIME_UNAVAILABLE` /
`CATALYST_UNAVAILABLE` limitations and `metrics.degraded_inputs`, and the run is `degraded`. Fixed ids
re-run after expiry are re-published as `<id>-r<unix_ts>` superseding the old record. Features use
`before=<session date>` (prior-session bars only); only opening gap / intraday structure use session
prices. Optional: Nemotron Decision classifier for catalyst type and the 8-K earnings gate
(`PIPELINE_NEMOTRON_URL`, confidence ≥ threshold else keyword fallback; never blocks), and LLM
extractors as shadow features (`EXTRACTOR_ENABLED`). `POST /v1/pipeline/trigger` (admin) runs the chain
on demand. The pipeline never calls the agent harness.

### Agent tier — Hermes via MCP, off the order path

```
alt-agi agent_tier ──POST /v1/runs (+SSE)──▶ Hermes API server (:8642, bridge network only)
        ▲                                          │ reviewed SKILL.md delivered inline (sha256 recorded)
        │ agent_runs ledger / verification          │
        └──────────── MCP streamable HTTP ◀─────────┘  /mcp on alt-agi, Bearer <hermes token>
                       typed tools → in-process REST (same auth, validation, isolation)
```

**Run lifecycle.** `service.start_run` mints `agr_<hex>` and inserts an `agent_runs` row (queued)
*before* calling the gateway; it becomes the single process-wide active run (another request → 409
`AgentBusy`; also refused while the gateway still reports an earlier alt-agi harness run active). The
harness sends the run id as Hermes `session_id` and `Idempotency-Key`, follows SSE to a terminal event
(status poll after a drop; 5 consecutive 404s → `error: gateway lost run`), stops the run on timeout,
and answers any `approval.request` with deny (`approval_denied`). Statuses: queued, running, completed,
failed, cancelled, interrupted, timeout, approval_denied, error, skipped. Runs left active by a crash are
marked `error` (orphaned) at startup and stopped on the gateway.

**Skill delivery.** Hermes does not expand `/skill` commands and the profile disables its `skills`
toolset, so alt-agi sends `skills/<skill>/SKILL.md` + `skills/_shared/context.md` in the `/v1/runs`
`instructions` field (after the system instructions, in a delimited `<alt_agi_skill>` block; sha256 in
`runtime.skill_sha256`) and only the task + args (a JSON data block) in `input`; no skill text → no run. Skills reference only MCP tools, contain no numbers
to copy and treat news/filing text as untrusted data.

**Verification** (`verified=true` means all of): (a) the stream/status poll ended `completed` and
`GET /v1/runs/{id}` confirms it; (b) the reviewed skill text was sent with the run; (c) the
run published ≥ 1 record of its skill's expected kind (`outcome=published`; strategy-optimization may
instead create one runnable experiment), or it ended with a justified `report_no_op` and published
nothing (`outcome=no_op`, re-checked against the ledger); (d) every produced record passes the grounding
/ scope / number checks again. Verified = attributable, grounded, of the expected kind — not "correct".

**Schedule** (`AGENT_SCHEDULE`, ET, NYSE trading days, sequential, deduplicated through `agent_runs`):
`session-debrief@16:15`, `regime-review@16:20`, `catalyst-review@16:25`, `pipeline-audit@16:30`,
`strategy-optimization@16:40`. Attempts that never reached the agent, were orphaned / interrupted by
shutdown, or were lost by the gateway before producing records are retried (backoff 120 s, 300 s; ≤ 3
attempts per slot); nothing starts at/after 20:00 ET (a never-attempted slot is recorded
`skipped: missed: after cutoff 20:00 ET`). With a daily token budget set, runs that do not fit are
`skipped` (on demand: 429). On demand: `POST /v1/agent/runs {"skill", "args"}` (admin) → 202.

**Post-close import** (`services/post_close_import.py`, needs `BACKEND_BASE_URL`): EXECUTIONS and
PERFORMANCE from alt-backend's export API, due at close + 10 min (16:10 ET; 13:10 on early-close days),
provenance-verified (fail closed), only once the backend's current session is this date with
`phase=SESSION_COMPLETE`; retries every 90 s (≤ 8 real failures), gives up at close + 45 min. The
session-debrief waits for it until that cutoff and receives `args.inputs.status` =
`complete|incomplete|pending|not_configured`, so "no trades" is distinguishable from "inputs missing".

**Agent skills** (`AGENT_SKILLS` = `SKILL_SPECS`):

| Skill | Expected output | Scope | Trigger |
|---|---|---|---|
| `session-debrief` | AdvisoryAnalysis SESSION_DEBRIEF (+ `trade_explanations`, explain my day) | account | 16:15 |
| `regime-review` | REGIME_REVIEW | public | 16:20 |
| `catalyst-review` | CATALYST_REVIEW | public | 16:25 |
| `pipeline-audit` | PIPELINE_AUDIT (`checks[]`, `defects[]` with severity blocker\|high\|medium\|low) | public | 16:30 |
| `strategy-optimization` | STRATEGY_PROPOSAL or one runnable experiment; no-op only via queue full / no catalog / capped duplicate | account | 16:40 |
| `performance-evaluation` | PERFORMANCE_ANALYSIS | account | on demand |
| `execution-analysis` | EXECUTION_ANALYSIS or ExecutionAnalysis | account | on demand |
| `portfolio-analysis` | PORTFOLIO_ANALYSIS | account | on demand |
| `quantitative-research` | RESEARCH | account | on demand |
| `strategy-copilot` | COPILOT_ANSWER (`copilot_answer`) + 0–3 catalog experiments | account | `POST /v1/copilot/requests` only (not schedulable, not via `POST /v1/agent/runs`) |

**MCP tools** (`mcp_server/server.py::TOOL_NAMES`, 20): read — `get_session_summary`,
`list_intelligence` (`known_at` passthrough), `get_intelligence`, `list_snapshots`, `get_snapshot`,
`get_performance`, `get_execution_analytics`, `get_portfolio_analytics` (analytics take snapshot ids or
evidence refs — numbers come from stored data), `list_experiments`, `get_experiment`,
`get_experiment_catalog`, `get_experiment_proof` (the deterministic proof card), `get_market_data` (daily | regime-inputs | news | sec-filings), `calc`
(AST-whitelisted arithmetic); write — `publish_advisory_analysis`, `publish_session_debrief`,
`publish_execution_analysis` (numbers copied server-side from `analytics_evidence_id`),
`create_experiment` (requires invalidation conditions + thesis challenge), `publish_experiment_result`,
`report_no_op`; read — `get_intelligence_gate_value` (see "Intelligence-gate value check").
`publish_advisory_analysis` also takes `copilot_answer` for `analysis_kind=COPILOT_ANSWER` (Strategy
Copilot; no separate tool). Write tools stamp `producer_run_id`, `model_id=agent:<model>`, skill, kind, session date,
strategy and environment from the run. No raw SQL, no generic HTTP, no operational typed outputs.
Read results are compact by default (`include_full`, `include_payload`, `include_ohlcv` to expand).

**Evidence ledger** (`agent_evidence`): every agent-principal MCP read during an active run is recorded
with a server-minted id `ev_<run>_<n>_<nonce>`, tool + args, the exact payload shown (kept only within
256 KB per entry, 2,000 entries and 10 MB per run — otherwise digest-only: citable, not referenceable),
sha256, source, `as_of`, `known_at`, derived-from ids. Publish tools take ids only; stored `evidence[]`
is rendered by the server. Numeric inputs are `{"ref": "ev_…", "path": "payload.x[-20:]"}` resolved
server-side, or explicit `{"given": …}` literals flagged in every output (`agent_tier/refs.py`).

**Explain my day** (`contracts/advisory.py::TradeExplanation`, `agent_tier/trade_explanations.py`).
A SESSION_DEBRIEF may carry `trade_explanations[]` (SESSION_DEBRIEF only): `symbol`, `action`
(entered|skipped), `entry_reason` / `skip_reason`, `exit_reason` (TRADE_OUTCOME close_reason:
stopped|eod|emergency|target_hit|unknown), `pnl`, `tier` (approved|doubtful|unranked, optional),
plain-English `explanation`, `grounded_in`. Hard checks on every agent write and again at run
verification: cited evidence from this run; the symbol and any ticker/id in the text appear in that
evidence; numbers per the usual rules; an entered trade cites the latest in-scope TRADE_OUTCOME read
(run's session date / environment / strategy), is one of its `closed_trades`, `exit_reason ==
close_reason`, `|pnl − gross_pnl| ≤ 0.005`; a `tier` must be recorded for that symbol in the cited
evidence; never on a public record. `explanation_coverage` (complete | incomplete + missing_symbols |
not_assessed) is computed server-side, stamped by `publish_session_debrief` and re-checked (an agent
cannot forge it); incomplete is a flag, not a rejection. Read: `GET /v1/session/{date}/explanations`
(verified runs only; `trade_outcome.stale` when a newer TRADE_OUTCOME exists). Explanations are not
extracted into `agent_findings`, so they can never reach an escalated issue.

**Findings → escalation → issue filer.** Each AdvisoryAnalysis publish extracts disagreements,
hypotheses, PIPELINE_AUDIT defects (kind `defect`, details severity/record_ids/check/expected/observed/
fix_area) and open questions (ungrounded, excluded from value) into `agent_findings`, deduplicated per
(kind, strategy_id, skill) by a normalized-text hash (numbers kept; a repeat bumps `occurrences`).
Admin review: `POST /v1/agent/findings/{id}/review` (confirmed|rejected|actioned|duplicate; informational
only). **Automatic escalation** (`GET /v1/agent/findings/escalations`): open `defect` findings with a
severity in `AGENT_AUTO_ESCALATE_SEVERITIES`, from a verified run, environment in
`AGENT_AUTO_ESCALATE_ENVIRONMENTS` (default **public only** — the tracker may be a public repo), not yet
filed; server-side caps: ≤ `AGENT_MAX_ESCALATIONS_PER_DAY` per ET day (blocker first, then oldest) and ≤ 1
per (record_id, check) per day. **Redaction:** issue bodies are rendered from the evidence and run
ledgers; agent text is quoted, labelled and @-mention/HTML-comment neutralised; a public defect from a run
that also read non-public data renders **no agent free text** (title = skill names + public record ids,
body = public evidence + finding link), and is downgraded to the run's environment (never escalated)
when its text names an id/ticker seen only in non-public evidence. alt-agi holds no GitHub token: the
host-side `scripts/file_agent_issues.py` (gh CLI, `issue-filer` principal) creates the issue (marker
`<!-- alt-agi-finding: fnd_… -->`, labels `agent-finding`, `severity:<s>`), posts `/issue-filed`
(→ `escalated`) and later `/issue-state`: closed completed → `confirmed`, not planned / duplicate →
`rejected`, reopened → `escalated`. Findings and issues are never purged.

**Value report** (`GET /v1/agent/value?window_days=30`, `agent_tier/value.py`): runs, verified rates,
outcomes, tokens (total / per run / per verified run), findings of verified runs, agent-proposed
experiments (verdict `overall.experiments.by_origin`: `copilot` vs `autonomous`; copilot-origin ones count
like any `agr_…` experiment), an `assessment` sentence, and the autonomous `verdict` built only on automatic signals —
defects confirmed/rejected by their auto-filed issue's closure, experiment verdicts of `agr_…`-proposed
experiments, +1 per forward-confirmed and −1 per reverted promotion; admin reviews are reported as
`admin_reviewed` and never count. Window from `AGENT_VALUE_START_DATE` or the first verified scheduled run
(persisted in `metadata`). Verdicts: `COLLECTING` (no verified scheduled run or < `AGENT_VALUE_MIN_DAYS`
trading days) → `VALUE_SHOWN` (value points ≥ `AGENT_VALUE_MIN_CONFIRMED` and verified-run rate ≥ 0.8) |
`NO_VALUE_YET` (recommendation "consider ALT_AGI_AGENT_REQUIRED=false"; config is never changed
automatically). Details: `docs/concepts/agent-value.md`.

**Liveness.** `GET /v1/agent/status` (config, cached gateway probe, today's schedule slots, budget,
post-close import). `/health.agent_tier` shows the cached probe only; alt-agi's liveness never depends on
the gateway.

### Experiment loop — agent proposes, deterministic code decides

Full spec: `docs/concepts/experiment-loop.md` (contract v1.7). Summary:

- **Catalog.** The alt-backend runner publishes `PUT /v1/experiments/catalog`: parameters (type,
  `current`, bounds/choices, `fidelity_ok`), `data_window`, `not_backtestable`, engine `fidelity`
  (`matched|partial`, gaps `{id, description, affects: [params]|"all"}`), optional `required_corners`.
  Same `catalog_version` + different params → 409.
- **Variants.** `create_experiment` / `POST /v1/experiments` with `variant = {base_preset, overrides}`
  (1–3 overrides, validated against the current catalog) → `QUEUED` with a server-stamped immutable
  evaluation plan (primary = last 3 years of the data window, replication = earliest years without
  overlap, 70/30 IS/OOS by NYSE trading days), else `NOT_RUNNABLE` with reasons. Identical variants →
  200 `duplicate`. Agent caps: 3 QUEUED/RUNNING (409 `EXPERIMENT_QUEUE_FULL`), 1 runnable per run (409
  `EXPERIMENT_RUN_LIMIT`). Clients cannot send status, plan, verdicts or PR fields.
- **Verdicts** (server-computed, runner verdicts never trusted): IMPROVED needs ≥ 1000 trades/arm and
  ≥ 300 OOS, Δexpectancy ≥ +0.02R, mean daily difference > 0 on full, IS and OOS, **paired-by-day
  t-test** p < 0.05 (per-trade Welch informational only), drawdown ≤ 2 pp worse, Sharpe ≥ baseline −
  0.05. WORSE / NO_EFFECT / INCONCLUSIVE as specified. No multiple-testing correction (mitigated by
  replication, caps, dedupe and the human PR merge).
- **Corners / fidelity (v1.5–v1.6).** The runner posts 2–16 opaque corners (`modes`: ambiguity, fill,
  exit-order brackets); a verdict counts only if **every** corner agrees, else INCONCLUSIVE
  (`ambiguity-sensitive` / `fidelity-bracket-sensitive`). Provisional (stored, never replicated or
  promotable) iff a fidelity gap affects `"all"` or an overridden parameter has `fidelity_ok: false`,
  no corners, or unclean engine provenance.
- **Replication pinned by engine digest (v1.4).** IMPROVED primary → automatic replication on the
  non-overlapping window; it must report the same `engine_digest` (sha256 of result-affecting engine
  sources + `uv.lock` + data manifest) and `baseline_digest` as the pinned primary, else NOT_REPLICATED.
  `engine_ref` (clean 40-hex git sha) is provenance only. → `PROMOTABLE` | `NOT_REPLICATED`.
- **Promotion PRs.** The promoter (`GET /v1/experiments/promotions`) opens an alt-backend PR and records
  it (`promotion-pr` → PR_OPENED; `promotion-status` merged → MONITORING, closed → REJECTED). Nobody
  promotes except via a merged PR; admin override is REJECTED only, never after the merge.
- **Forward monitoring / reversals (v1.7).** MONITORING experiments get FORWARD claims every 20 trading
  days (60 once FORWARD_CONFIRMED) to runners declaring `phases: ["forward"]`; after ≥ 60 forward days,
  WORSE at every corner → REVERSAL_PROPOSED (promoter opens a revert PR: REVERSAL_PR_OPENED → REVERTED
  if merged, MONITORING if closed); IMPROVED or NO_EFFECT with Δ ≥ 0 at every corner → FORWARD_CONFIRMED.
- Runner claims: FIFO (due forward window first), 24 h expiry, 3 attempts → FAILED. Results are stored
  as `ExperimentResult` rows `<id>-primary|-replication|-forward-<window end>` (HISTORICAL_REPLAY).
- **Proof card.** `GET /v1/experiments/{id}/proof` (read scope; MCP `get_experiment_proof`) returns an
  `ExperimentProofCard` (`contracts/proof_card.py`, `contracts/v1/experiment_proof_card.json`) built only
  from stored rows by `analytics/proof_card.py` — no LLM, no writes, bounded (one experiment, its
  primary / replication and the latest 10 forward results): identity + proposer, hypothesis labelled
  UNVERIFIED, parameter old (catalog current) → proposed, fidelity / provisional / engine pins, the
  plan's thresholds, per-phase per-corner verdicts and metrics with `corners_agree`, PR / reversal
  state, `readiness {promotable, state, blockers, warnings}` and `provenance.content_digest` (sha256 of
  canonical JSON without `generated_at`). `promotable` = no blocker; blockers: NOT_RUNNABLE, FAILED,
  REJECTED, PENDING/MISSING_PRIMARY, PRIMARY_NOT_IMPROVED, PROVISIONAL, FIDELITY_GAP, NO_CORNERS,
  CORNER_DISAGREEMENT, INSUFFICIENT_TRADES, ENGINE_PROVENANCE, PENDING/MISSING_REPLICATION,
  NOT_REPLICATED, REPLICATION_NOT_COMPARABLE, FORWARD_WORSE, REVERTED, STATUS_NOT_PROMOTABLE.
  `?format=markdown` renders it for (public) PR bodies: server-computed fields only, the digest in a
  marker comment, and the hypothesis only when the proposing run read no non-public evidence
  (`run_exposure`; no run / unknown run / copilot run / account reads → withheld), fenced and `neutralise()`d.

### Strategy Copilot — natural-language experiment requests

Full spec: `docs/concepts/strategy-copilot.md`. `POST /v1/copilot/requests {"text"}` (write + a
`COPILOT_PRINCIPALS` name or admin) sanitises the text (control chars dropped, backticks / angle brackets
replaced), mints `cop_<hex>` and starts a `strategy-copilot` run through `service.start_run` (trigger
`copilot`, `requested_by` = principal, the copilot timeout) with the text in
`args.untrusted_user_request {label, text}` — data, never instructions (`GET /v1/agent/runs[/{id}]` show it as
`[redacted: copilot request]` to anyone but the requester, copilot principals and admins); the run has the standard MCP
allowlist only and `create_experiment`'s catalog validation stays the hard boundary. Guardrails: the post-close cycle window `COPILOT_BLACKOUT_ET` (409
`COPILOT_SCHEDULE_WINDOW` + Retry-After, trading days, early-close aware), text ≤
`COPILOT_MAX_TEXT_CHARS` (422), one in-flight copilot run per principal (409 `COPILOT_IN_FLIGHT`, re-checked
under the run lock), `RATE_LIMIT_COPILOT` per principal (429), the daily token budget (429), the single
active agent run (409), `COPILOT_MAX_PROPOSALS` runnable experiments per run. The agent ends with
`publish_advisory_analysis(analysis_kind=COPILOT_ANSWER, copilot_answer={answer_text, proposals[≤3]
{experiment_id, parameters, rationale}, not_possible[] {request_fragment, reason_code, reason},
grounded_in})` (`contracts/advisory.py::CopilotAnswer`; reason codes NOT_IN_CATALOG | OUT_OF_BOUNDS |
NOT_BACKTESTABLE | FIDELITY_BLOCKED | DUPLICATE | AMBIGUOUS | OTHER). `agent_tier/copilot.py` checks on write
and at verification: request_id = the run's; grounded_in cites this run's catalog read; each proposal is an
existing experiment created by this run via an agent principal, runnable at creation, in the run's strategy,
with parameters = its stored overrides; every runnable experiment of the run is listed; one answer per run;
fragments quote the request; numbers in answer_text / rationale / reason are grounded (cited evidence,
proposal values, quoted fragments). A COPILOT_ANSWER carries no claims (no findings / issues). `GET
/v1/copilot/requests/{id}` (requester, copilot principals, admin) returns the status and, once verified, the
answer with `proof_card_url` per proposal. No table: the request is the `agent_runs` row (`args.request_id`).

### Intelligence-gate value check — does the AI gate help?

`GET /v1/analytics/intelligence-gate` / MCP `get_intelligence_gate_value` (`analytics/intel_gate_value.py`,
contract `IntelligenceGateValue`; deterministic, no LLM). Joins TRADE_OUTCOME trades to the tier and
counterfactual size the worker recorded (DECISION snapshots: `baseline_quantity`, `shadow_quantity` =
the worker's `doubtful_counterfactual_qty`, `actual_quantity`) or, for the tier only, alt-agi's deterministic
CandidateRanking. Only `doubtful` sizes differ (×0.5); `gate_effect = pnl_with_gate − pnl_without_gate`
assuming identical fills (per-share P&L unchanged). Verdict `COLLECTING` (< 20 complete sessions or
< 30 gated trades; `min_sessions` / `min_gated_trades`), else `HELPS` / `HURTS` when the seeded percentile
bootstrap CI of the mean session effect excludes 0, else `NO_DETECTABLE_EFFECT`. Doubtful trades with no
recorded counterfactual are not evaluable (their session is excluded) unless `allow_rule_derived=true`
(flagged `rule_derived`). Gate-rejected symbols and regime multipliers are not stored → not counted
(`missing[]`). Paper is the default environment and is enforced against the token's `environments`.
DECISION snapshots come from the post-close import, **best effort** (`post_close_import.import_decisions`):
after EXECUTIONS / PERFORMANCE it fetches alt-backend `/decisions?session_id=` and stores it with a
deterministic id `decision-<session>-<digest of decisions>`; errors are a WARNING plus
`altagi_backend_decision_imports{outcome=stored|exists|empty|unavailable|error}`, never change the import
status or the debrief's `args.inputs`, and are retried (≤ 3) until the cutoff. Ranking-derived tiers are a
fallback only: when the ranking lands after the worker's freeze, the worker records `unranked` for symbols the
ranking tiers.

### Which tier runs when

| Configuration | What runs | When (ET, NYSE trading days) |
|---|---|---|
| `PIPELINE_ENABLED=false` (default) | no deterministic records | consumers fail open |
| `PIPELINE_ENABLED=true` | deterministic pipeline (decision of record) | 08:00–09:28 premarket jobs, 09:35–10:00 import + chain, 5-min halt re-checks to the close |
| `AGENT_URL` set (required in production) | + agent tier, off the order path | 16:15–16:40 schedule; on demand via `POST /v1/agent/runs` and `POST /v1/copilot/requests` |
| always (non-`:memory:` DB) | backup 16:30, purge 16:45, freshness monitor every 60 s | |

---

## Storage — DuckDB

DuckDB is embedded in the FastAPI process; the file lives on a named Podman volume. DuckDB file locking
allows one OS process; inside it a single-thread executor serializes all DB work. **Never run more than
one uvicorn worker.**

**Tables:** `metadata`, `snapshots`, `intelligence`, `experiments`, `experiment_results`,
`quarantine_log` (v1 schema); `extractor_runs` (6); `agent_runs` (7); `agent_evidence` (9);
`agent_findings` (10, rebuilt in 12); `agent_finding_issues` (13); `experiment_catalogs`,
`experiment_lifecycle` (14); `ops_alerts`, `ops_alert_events`, `ops_monitoring_heartbeat` (18); ops tables created at connect (`storage/ops_store.py`): `risk_halt_state`
(kill switch, restored at startup — a halted system stays halted), `risk_halt_events` and
`admin_audit_log` (append-only, never updated/deleted/purged).

**Schema versioning:** `metadata.schema_version` (int). `_SCHEMA` (= `storage/migrations/m0001_base_schema.py`)
is the frozen v1 DDL; every change is an ordered, idempotent `MIGRATIONS` entry — one frozen module
`storage/migrations/mNNNN_<name>.py` (`VERSION`, `DESCRIPTION`, `apply(conn)`) — applied at connect in a
transaction. The ops tables stay outside the chain (`ops_store.init_ops_schema`, CREATE IF NOT EXISTS on
every connect). A file newer than the code
refuses to start (rollback = restore a pre-upgrade backup with the old image; never hand-edit
`schema_version`). Never edit `_SCHEMA` — add a migration. `LATEST_SCHEMA_VERSION = 18`:

| # | Migration |
|---|---|
| 2 | content digest columns (idempotency / conflict detection) |
| 3 | `intelligence.produced_by` |
| 4 | market-wide public records re-stamped `__market__` + point-in-time indexes |
| 5 | intentionally unused |
| 6 | `extractor_runs` |
| 7 | `agent_runs` |
| 8 | EventCalendar / EligibilityAssessment public rows re-stamped `__market__` |
| 9 | `agent_evidence` |
| 10 | `agent_findings` |
| 11 | `snapshots.session_date` from payload for TRADE_OUTCOME/EXECUTIONS/PERFORMANCE; `agent_runs.outcome`/`outcome_detail` |
| 12 | `agent_findings` rebuilt: environment from the producing run + (kind, strategy_id, skill, statement_hash) key |
| 13 | `agent_finding_issues` |
| 14 | experiment loop: `experiment_catalogs` + `experiment_lifecycle` (legacy experiments NOT_RUNNABLE) |
| 15 | per-ambiguity-mode verdicts (v1.5) |
| 16 | corner sensitivity (v1.6) + forward confirmation / reversal columns (v1.7); PROMOTED → MONITORING |
| 17 | `snapshots.produced_by` (+ cutoff recorded in `metadata`) |
| 18 | ops alerts: `ops_alerts` (state per fingerprint), `ops_alert_events` (notification log), `ops_monitoring_heartbeat` (Watchdog) |

**Invariants** (`duckdb_repositories.py`): same id + same content → idempotent; same id + different
content → 409. Content = server SHA-256 over every client field (timestamps normalised to UTC); a client
snapshot `content_digest` is the producer's domain digest, folded in, never trusted. Intelligence is
immutable (revise with `supersedes_id`); `recorded_at` is server-assigned; TIMESTAMPTZ (UTC).

**Retention / purge** (`ops/purge.py`, `PurgeRepo`): `POST /v1/db/purge` (admin, `dry_run=true` default;
per-category overrides ≥ 1) and the daily scheduled purge (16:45 ET, `dry_run=false`, configured
`*_RETENTION_DAYS`, 0 disables a category). The scheduled purge **runs only if a backup completed today
(ET)** — otherwise skipped (`altagi_purge_runs_total{outcome="skipped_no_backup"}`) and retried — and
uses **`protect_actual`**: PAPER_ACTUAL / LIVE_ACTUAL snapshots and intelligence are never deleted. Both
paths keep snapshots cited by any intelligence record and agent runs/evidence cited by an open or
escalated finding; `agent_audit` deletes finished agent runs with their evidence and old extractor runs; `ops_alerts`
deletes notification events and resolved alerts past `ALERT_*_RETENTION_DAYS` (firing alerts and the
heartbeat never).
Never purged: experiments (+ lifecycle), quarantine_log, QUARANTINED_FIXTURE rows, agent findings/issues,
ops tables. Never `DELETE` directly.

**Backups:** `POST /v1/db/backup` (admin) and the daily 16:30 ET schedule run CHECKPOINT + `EXPORT
DATABASE` into `BACKUP_DIR/alt-agi-<ts>` (keep `BACKUP_RETENTION_COUNT`); restore offline with
`alt-agi db-restore` (`docs/deployment/backup-restore.md`). Never copy the live `.duckdb` file.

---

## Models (`contracts/`)

**Enums** (`core.py`): SourceType, DataQuality, SnapshotType, IntelligenceStatus, MarketDirection,
MarketStructure, VolatilityLevel, CatalystStatus, CatalystCategory, RankingCompleteness,
ExecutionOutcome, SignalDirection, EventImportance, MarketEventType, EarningsTiming, HaltStatus,
LiquidityTier, CorporateActionType, ConsumptionResult.

**Core:** StrategyContext, SourceSnapshot, IntelligenceRecord, EvidenceEntry.

**Typed outputs:** MarketRegimeAssessment (TailScenario), CatalystAssessment (CatalystItem),
CandidateRanking (RankingEntry, `tier`), PremktScanResult (PremktCandidate), EventCalendar
(MarketEvent, SymbolEarningsEvent, EventSourceStatus, EventOdds), EligibilityAssessment
(SymbolEligibility, CorporateAction), PerformanceEvaluation, ExecutionAnalysis (ExecutionOrderMetrics),
TradeSignal, PositionSizeRecommendation, PortfolioContext, Strategy/ExecutionProfileRecommendation,
ExperimentSpecification (ThesisChallenge), ExperimentResult, IntelligenceConsumptionEvent,
TradeOutcomeFeedback; AdvisoryAnalysis (`advisory.py`; COPILOT_ANSWER carries `CopilotAnswer`); experiment-loop contracts (`experiments.py`).

**Snapshot payloads:** CandidatesPayload, UniversePayload, PortfolioPayload, ExecutionsPayload,
PerformancePayload (+ entry models). `SnapshotType` (11): SESSION, MARKET, CANDIDATES, PORTFOLIO,
EXECUTIONS, PERFORMANCE, NEWS, RESEARCH, DECISION, TRADE_OUTCOME, UNIVERSE.

All timestamps must be timezone-aware; `available_at ≥ observed_at`; `valid_until > as_of`.

---

## Source types and retrieval isolation

| Source type | Meaning |
|---|---|
| `LIVE_ACTUAL` | real broker execution — returned only for `environment=live` |
| `PAPER_ACTUAL` | Alpaca Paper observations — returned only for `environment=paper` |
| `HISTORICAL_REPLAY` | bar-modeled replay / backtests (experiment results) |
| `SHADOW_SIMULATION` | hypothetical allocations |
| `PUBLIC_OBSERVATION` | public market data and market-wide records — always returned |
| `SYNTHETIC_FIXTURE` | test data — never in operational retrieval |
| `QUARANTINED_FIXTURE` | mislabeled data — preserved for audit, excluded |

`isolation_clause()` applies to every read path (`/v1/intelligence`, `/history`, `/export`,
`/v1/premarket-scan`, `/v1/snapshots`, `/v1/session/*`, `/health/trading-ready`,
`/v1/analytics/timeseries`): **no `environment` → PUBLIC_OBSERVATION only (fail closed)**;
HISTORICAL_REPLAY / SHADOW_SIMULATION / fixtures only with `exclude_fixtures=false`; a record is hidden
only by a superseder visible under the same isolation (a non-operational superseder never hides an
operational record); quarantining a snapshot quarantines every record citing it.

**Market-wide records.** PUBLIC_OBSERVATION records of `MARKET_WIDE_TYPED_OUTPUT_TYPES`
(MarketRegimeAssessment, PremktScanResult, EventCalendar, EligibilityAssessment) are stamped
`strategy_id="__market__"` on write and returned for any `strategy_id=` filter; `__market__` on anything
else → 422. Strategy-scoped ids carry the strategy: `catalyst-research-{date}-{strategy}-{symbols_digest}`,
`opportunity-ranking-{date}-{strategy}-{digest16}`.

**Point-in-time reads (`known_at`).** On `GET /v1/intelligence`, `/history`, `/export`,
`/v1/premarket-scan` and `GET /v1/snapshots`, `known_at` (tz-aware ISO-8601) returns exactly what the
call returned at that instant: `recorded_at <= known_at`, expiry evaluated at `known_at`, supersession and
quarantine only if recorded by then (`pit_relation()`). `as_of_before` is a producer-time filter, not
point-in-time. Purged rows are gone.

---

## Validation rules at API boundaries

1. `snapshot_type` ∈ the 11 values; `quality` ∈ COMPLETE | PARTIAL | UNAVAILABLE.
2. `available_at ≥ observed_at`; `valid_until > as_of`; all timestamps tz-aware.
3. Duplicate `evidence_id` in a record, or evidence observed after `as_of` → rejected.
4. `input_snapshot_ids` must exist, not be quarantined, and share the record's strategy_id.
5. `context.source_type` required; LIVE_ACTUAL ⇔ `environment=live`, PAPER_ACTUAL ⇔ `paper`.
6. COMPLETE records need a non-null `typed_output`, validated against its Pydantic model at write time
   (findings must be objects, metrics finite); COMPLETE CandidateRanking needs `candidate_snapshot_id`.
7. INSUFFICIENT_DATA records cannot publish Strategy/ExecutionProfileRecommendation.
8. `supersedes_id` must exist and share strategy_id, environment and skill_name; ownership rule (see
   Security), checked after the idempotent-replay short-circuit.
9. `strategy_id="__market__"` only on PUBLIC_OBSERVATION market-wide types (422).
10. Provenance rules 1–7 (Security): producer_run_id, agent runs, advisory-only, operational-only-from-
    deterministic, grounding and run scope.
11. Environment-restricted principals: requests/records outside the list → 403 `ENVIRONMENT_FORBIDDEN`;
    role principals outside their allow-list → 403 `ROLE_PRINCIPAL_FORBIDDEN`.
12. Snapshots without `context.session_date`: a valid `payload.session_date` is stored as the session
    date for TRADE_OUTCOME / EXECUTIONS / PERFORMANCE only (not part of the digest).
13. Backend import with `is_production_deployment: false` → 422 `PROVENANCE_REJECTED` (unverifiable →
    503 `PROVENANCE_UNVERIFIABLE`).
14. Experiments: tz-aware `created_at`; same id + different content → 409; server-owned fields
    (status, plan, verdicts, PR) → 422; variants validated against the catalog; agent caps → 409.
15. Runner results: active claim, matching catalog version / phase, daily series that sum to the
    per-arm metrics over exactly the plan's trading days, required corners present → else 422; expired
    claim → 409.
16. Bodies above the size limits → 413; rate limits → 429.
17. `experiment_id` must match `[A-Za-z0-9._:-]{1,200}` (422).
18. `GET /v1/market-data/catalyst-vetoes`: `session_date` only today (ET) or the previous trading day
    (422); per-principal symbol budget (429).

---

## API

Interactive docs (when `DOCS_ENABLED`): `/docs`, `/redoc`, `/openapi.json`. Scope column = what
`required_scope` returns; extra endpoint checks are noted.

```
GET    /health                                   none  status, database, schema_version, contract_version, db_engine, agent_tier
GET    /health/trading-ready                     read  deep readiness: DB, pipeline, today's CANDIDATES snapshot, ranking, premarket scan
GET    /metrics                                  read  (none when METRICS_PUBLIC=true)
GET    /v1/skills | /v1/skills/{name}            read  repository metadata only
POST   /v1/snapshots                             write (not agents)
GET    /v1/snapshots | /v1/snapshots/{id}        read  known_at, trusted_candidate_producers
POST   /v1/intelligence                          write typed_output validated at write time
GET    /v1/intelligence | /{id}                  read  known_at, as_of_before, session_date, typed_output_type, ...
GET    /v1/intelligence/history | /export        read
GET    /v1/intelligence/skill-coverage           read
GET    /v1/intelligence/generating               read  in-progress generation entries (TTL 120 s)
GET    /v1/premarket-scan                        read  flat PremktScanResult for a session
POST   /v1/analytics/{market,ranking,portfolio,execution,performance}  read  pure math (performance rate limited)
GET    /v1/analytics/timeseries                  read
GET    /v1/analytics/intelligence-gate           read  ?environment=paper (default, enforced)&start=&end=; IntelligenceGateValue
GET    /v1/market-data/{daily,intraday,regime-inputs,sec-filings,news,etf-flow,gap-scanner,sector-uptrend,
                        earnings-calendar,economic-calendar}  read  cached public proxies; data_errors + data_status
GET    /v1/market-data/{event-calendar,eligibility}  read  published record for session_date, or live=true
GET    /v1/ops/freshness                         read
POST   /v1/ops/alerts/webhook                    write monitoring role; Alertmanager webhook v4 (Watchdog → heartbeat)
POST   /v1/ops/alerts/worker                     read  + WORKER_ALERT_PRINCIPALS; alt-backend app/alerting.py JSON
GET    /v1/ops/alerts                            read  ?status=firing|resolved|all&severity=&since=&limit= + monitoring heartbeat
GET    /v1/pipeline/status | /runs               read
POST   /v1/pipeline/trigger                      admin
GET    /v1/session/{today,stream,events/stats,history,dates}  read  dashboard (incl. `alerts` block) + SSE (environment-filtered; `ops_alert` events)
GET    /v1/session/{date}/explanations           read  explain my day: latest verified debrief's trade_explanations + coverage (?strategy_id, environment=paper|live; token environments enforced)
POST   /v1/experiments                           write
GET    /v1/experiments | /{id}                   read  ?status=
POST   /v1/experiments/{id}/results              write
GET    /v1/experiments/catalog                   read
PUT    /v1/experiments/catalog                   write runner principal
POST   /v1/experiments/claim                     write runner; optional {"phases": [...]}; 204 when empty
POST   /v1/experiments/{id}/runner-result | runner-failure  write runner
GET    /v1/experiments/promotions | reversals    read
GET    /v1/experiments/{id}/proof                read  ?format=json|markdown — deterministic proof card
POST   /v1/experiments/{id}/promotion-pr | promotion-status | reversal-pr | reversal-status  write promoter
POST   /v1/experiments/{id}/promotion            admin REJECTED override only (audited)
POST   /v1/extractors/runs                       write (not agents)
GET    /v1/extractors/runs | /runs/{id} | /tasks read
GET    /v1/agent/runs | /{run_id}                read  (copilot request text redacted unless requester / COPILOT_PRINCIPALS / admin)
POST   /v1/agent/runs                            admin {"skill","args"} → 202; 409 busy, 429 over budget, 422 bad env / strategy-copilot
POST   /v1/copilot/requests                      write + COPILOT_PRINCIPALS or admin; {"text"} → 202 {request_id, run_id, status}; 409 in flight / busy / schedule window, 422 length, 429 rate / budget
GET    /v1/copilot/requests/{id}                 read  requester, COPILOT_PRINCIPALS or admin: status + CopilotAnswer (verified runs) with proof-card links
GET    /v1/agent/status                          read  ?refresh=true re-probes the gateway
GET    /v1/agent/findings | /{id}                read
GET    /v1/agent/findings/escalations            read  issue-filer or admin
POST   /v1/agent/findings/{id}/issue-filed | issue-state  write issue-filer or admin (audited)
POST   /v1/agent/findings/{id}/review            admin
GET    /v1/agent/value                           read  ?window_days=30
GET    /v1/risk/status                           read  non-200 must be treated as HALTED
POST   /v1/risk/halt | /v1/risk/reinstate        admin
GET    /v1/risk/halt-events | /position-size     read
GET    /v1/db/stats                              read
POST   /v1/db/purge | checkpoint | backup        admin
GET    /v1/db/backups                            admin
GET    /v1/audit/admin                           admin
POST   /v1/import/backend                        admin
POST   /v1/quarantine/snapshots/{id}             admin
GET    /v1/quarantine/log                        read
POST   /mcp                                      MCP streamable HTTP (not in OpenAPI); read to connect, production: agent principals only
```

Every `/v1/market-data/*` response carries `data_errors [{provider, kind, retryable, message}]` and
`data_status` (ok|partial|unavailable). A provider failure is a data gap, never "no news / no movers";
failures are negative-cached (45 s, or 5 min / Retry-After for rate limits).

---

## Worker contract (alt-backend)

What alt-backend's ORB worker consumes (`app/services/intelligence_consumer.py`, `app/orb_universe.py`,
`app/orb_session.py`, `app/orb_event_risk_log.py`, `app/orb_eod.py`). Every read **fails open**:
unavailable, missing, stale, malformed or non-deterministic → trade the baseline (no exclusions, tier
`unranked`). The worker never waits on alt-agi in the order path and never reads agent output.

| Read | Request | Fields used |
|---|---|---|
| Premarket scan (universe) | `GET /v1/premarket-scan?session_date=` (fallback `GET /v1/market-data/gap-scanner`) | `available`, `candidates[]` |
| Candidate ranking (gate) | `GET /v1/intelligence?typed_output_type=CandidateRanking&strategy_id=&environment=&exclude_expired=true&exclude_fixtures=true&exclude_superseded=true` | `model_id == "deterministic"` only; `typed_output` entries' `tier` (approved / doubtful) |
| Market regime | `GET /v1/intelligence?typed_output_type=MarketRegimeAssessment&...&exclude_superseded=false` | newest deterministic, non-superseded record's `typed_output` |
| Eligibility (hard exclusion, `ALTOGUARDA_ORB_ELIGIBILITY_EXCLUSIONS`) | `GET /v1/intelligence?typed_output_type=EligibilityAssessment&session_date=&...` at the ~09:25 freeze, then every 5 min after the 09:35:30 freeze | deterministic, PUBLIC_OBSERVATION, this session, unexpired, COMPLETE or INSUFFICIENT_DATA; `symbols[].eligible/reasons/halt_status`, `recorded_at`, `supersedes_id`. HALTED lifts only on a newer record showing the symbol eligible/resumed |
| Event risk (log only) | `GET /v1/market-data/{event-calendar,eligibility}?session_date=` (never `live=true`) | logged with the decision attribution |
| Writes | `POST /v1/snapshots` TRADE_OUTCOME after the close (409 = already published); `POST /v1/ops/alerts/worker` when `ALTOGUARDA_ALERT_WEBHOOK_URL` points at alt-agi (Bearer worker token sent only to alt-agi's own URL) | |

Consumer modes (`ALT_AGI_CONSUMER_MODE` on the worker): `disabled` (default), `shadow` (tiers logged,
execution unchanged), `active_paper` (doubtful candidates sized at 50% of baseline; intelligence may only
reduce size; Paper only, never live). Attribution goes to `orb_decision_attribution` after the trading
transaction commits; attribution failures never abort orders. alt-backend also hosts the experiment
runner / promoter (`backtest/experiment_{runner,promoter}.py`) and the read-only export API alt-agi
imports from (`/api/v1/intelligence-export/{capabilities,sessions/current,snapshots[/{id}],executions,
performance,decisions}`, PostgreSQL role `alt_paper_reader`; the import verifies
`is_production_deployment: true`).

---

## Ops

**Freshness** (`ops/freshness.py`, `GET /v1/ops/freshness?session_date=`, gauges refreshed every 60 s):
`premarket_regime` 08:55, `event_calendar` 09:00, `premarket_scan` 09:28, `premarket_rescan_late` 09:28,
`eligibility` 09:28, `ranking_session` (deterministic ranking) 09:45, `ranking` ≤ 5 min after each
CANDIDATES snapshot. Status: OK | LATE | DEGRADED (only INSUFFICIENT_DATA) | MISSING | PENDING |
NOT_EXPECTED | NOT_A_SESSION. Only operational source types satisfy a check.

**Ops alerts** (`ops/alerts.py`): Alertmanager posts its webhook (v4) to `/v1/ops/alerts/webhook`; alerts
are upserted per fingerprint, `Watchdog` only refreshes the monitoring heartbeat, and a firing alert not
re-notified within 3× `ALERTMANAGER_REPEAT_INTERVAL_SECONDS` is resolved `stale`. Worker alerts stay firing
until `WORKER_ALERT_TTL_MINUTES` after the last notification. Changes emit SSE `ops_alert`;
`GET /v1/ops/alerts` and the `/v1/session/today` `alerts` block serve the UI.

**Metrics** (`/metrics`, `altagi_*`): provider requests; expected record late/missing + record age;
freshness evaluation timestamp; pipeline enabled / errors / consecutive errors / per-job failures and
last success; kill switch; backup configured / last success / last scheduled; purge runs / deleted rows /
last success; DB file size, table rows, row threshold, volume size/free; trading session today; agent
runs, tokens, over-cap runs, budget (remaining / exhausted / skips), gateway up, tier required, findings
(total, oldest open age), scheduled run missing/failed, value verdict, confirmed defects, escalations
pending / oldest pending age; ops alerts firing by severity, monitoring heartbeat age.

**Alerts** (`deploy/alerts/alt-agi.rules.yml`; `docs/deployment/monitoring.md`): pipeline —
AltAgiPipelineErrorStreak, AltAgiPipelineJobFailing, AltAgiFreshnessMonitorStale; premarket freshness —
AltAgiPremarketScanMissing, AltAgiLateRescanMissing, AltAgiPremarketRegimeMissing,
AltAgiEventCalendarMissing, AltAgiRankingMissingAfterSnapshot, AltAgiSessionRankingMissing,
AltAgiPremarketRecordDegraded; providers — AltAgiProviderDown; storage/risk — AltAgiDbRowThreshold,
AltAgiDbVolumeNearlyFull, AltAgiPurgeFailing, AltAgiKillSwitchHalted, AltAgiBackupStale,
AltAgiBackupNeverCompleted; agent tier — AltAgiAgentScheduledRunMissing, AltAgiAgentScheduledRunFailed,
AltAgiAgentGatewayDown, AltAgiAgentBudgetExhausted, AltAgiAgentFindingsUnreviewed,
AltAgiAgentEscalationsNotFiled, AltAgiAgentNoValueYet.

**Kill switch:** `/v1/risk/status|halt|reinstate|halt-events`, persisted in DuckDB and restored at
startup; consumers treat any non-200 as HALTED.

**Deployment.** Production is converged from alt-backend's Ansible playbook **`ansible/deploy.yml`**
(rrbanda/alt-backend): pinned image digests with provenance verification, refuses to deploy during
market hours (07:30–16:15 ET weekdays), pods `alt-agi`, `hermes` (bridge network only), `db`, `api`,
`orb-worker`, `alt-backend-reader`, `db-maintenance`; scoped alt-agi tokens from the vault (alt-agi
receives only digests; host-side runner / promoter / issue-filer launchd jobs get 0600 env files).
Local / compose: `podman compose -f compose.dev.yaml up -d` (fresh stack; `--profile agent` for Hermes,
`--profile worker` for the paper worker) or `podman compose up -d alt-agi hermes`. Images:
`ghcr.io/rrbanda/alt-agi`, `ghcr.io/rrbanda/alt-backend-reader`; Hermes
`docker.io/nousresearch/hermes-agent@sha256:26b503759c276c8cfee55026e47d3153226f9c82ee6d5eec9c6be4ec4e79588a`
(v1.0.5; the profile's `_config_version: 59` matches — bump both together). Hermes env:
`API_SERVER_ENABLED=true`, `API_SERVER_KEY` (= `ALT_AGI_AGENT_API_KEY`), `ALT_AGI_MCP_URL`,
`ALT_AGI_HERMES_TOKEN` (plaintext of the `hermes` `["write"]` entry); profile mounted at
`/opt/data/config.yaml` with terminal/code/file/web and skills toolsets disabled and the MCP server at
`trust: full`. See `docs/deployment/production.md`.

---

## Running tests

```bash
uv run pytest tests/unit tests/contract tests/integration tests/workflows tests/eval -q
# 1556 passed: 718 unit, 126 contract, 658 integration, 42 workflows, 12 eval
# (vendor/ is on pytest's pythonpath via pyproject; tests/agent needs a live Hermes gateway)
```

Tests use in-memory DuckDB and a fake Hermes gateway (`tests/fakes/fake_hermes.py`); integration tests
drive the full stack through `ASGITransport`. No external services are required.

---

## What NOT to do

- Do not give the agent direct DuckDB access, raw SQL, terminal/httpx or any generic HTTP tool, or an
  alt-agi token in its prompt/env — it uses only the typed MCP tools with its own write-scoped principal.
- Do not put the agent on the order path, let agent output supersede deterministic records, or let it
  affect sizing. Do not turn the agent tier off (it is mandated ON).
- Do not let the agent (or its principal) review its own findings or act as runner / promoter / issue filer.
- Do not give alt-agi a GitHub token or let automation merge promotion / revert PRs.
- Do not share the trading PostgreSQL database or import alt-backend Python modules — HTTP only.
- Do not submit broker orders or modify the trading strategy from alt-agi.
- Do not run more than one alt-agi process (or uvicorn worker) against the same DuckDB file.
- Do not call yfinance, SEC EDGAR or Marketaux from outside alt-agi — use `/v1/market-data/*`.
- Do not edit `_SCHEMA` or hand-edit `metadata.schema_version` — add a migration.
- Do not DELETE from DuckDB tables directly — use `POST /v1/db/purge` (`dry_run=true` first).
- Do not set the worker to `active_paper` until shadow mode has validated the deterministic pipeline.
