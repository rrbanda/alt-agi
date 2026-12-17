# AGENTS.md — Altoguarda Intelligence Engine

> Read this file before making any changes to alt-agi.
> It describes the system accurately enough for a coding agent to regenerate it from scratch.

---

## What this system is and is not

**alt-agi** is a FastAPI REST service that provides typed, evidence-backed intelligence to any algorithmic trading strategy across Paper and Live environments. It persists all intelligence in an embedded DuckDB database on a named Podman volume. Strategy and environment are runtime scope parameters — the system is not tied to any specific strategy or execution mode.

It is **not** a trading engine, broker client, scheduler, or agent harness. It never submits orders.

The agent tier uses a pluggable agent harness. The reference implementation is **Hermes** (NousResearch, `nousresearch/hermes-agent:stable`, API server on :8642). The agent tier is **mandatory (ON in every deployment) and off the order path** — its purpose is to prove that agentic work adds value while deterministic records remain the decision of record and agent output never affects sizing. It runs a post-close schedule (session-debrief, regime-review, catalyst-review after the 16:00 ET close on trading days) and on-demand research / hypothesis / experiment / performance / execution / portfolio analysis. Its outputs are advisory analyses and experiment proposals — they never supersede or replace deterministic operational records. The agent reaches alt-agi **only through a small set of typed tools exposed by alt-agi's own MCP server** (`/mcp`, streamable HTTP), authenticated with its own write-scoped principal.

---

## Repository structure (what each directory actually contains)

```
alt_agi/
├── api/
│   ├── agent_runs.py     # GET /v1/agent/runs[/{id}] (read), POST /v1/agent/runs (admin) — agent run ledger + on-demand trigger
│   ├── analytics.py      # POST /v1/analytics/{market,ranking,portfolio,execution,performance}
│   ├── provenance.py     # producer_run_id rules for non-deterministic/agent writes; advisory-only typed outputs for agents
│   ├── auth.py           # Scoped Bearer tokens (read/write/admin), central endpoint→scope policy
│   ├── audit.py          # AdminAuditMiddleware + GET /v1/audit/admin (append-only admin_audit_log)
│   ├── backup.py         # POST /v1/db/backup, GET /v1/db/backups (EXPORT DATABASE, retention)
│   ├── ratelimit.py      # Per-principal limits on /v1/market-data/* and analytics/performance
│   ├── risk.py           # Persisted kill switch (/v1/risk/status|halt|reinstate|halt-events), position sizing
│   ├── experiments.py    # POST/GET /v1/experiments and /{id}/results
│   ├── health.py         # GET /health → {status, database, schema_version (int, DuckDB migrations), contract_version, db_engine}
│   ├── imports.py        # POST /v1/import/backend (provenance-verified, fail-closed)
│   ├── intelligence.py   # POST/GET /v1/intelligence, /history, /skill-coverage
│   ├── db_admin.py       # GET /v1/db/stats, POST /v1/db/{purge,checkpoint} — lifecycle management
│   ├── event_risk.py     # GET /v1/market-data/{event-calendar,eligibility}
│   ├── ops.py            # GET /v1/ops/freshness — expected premarket records vs ET deadlines
│   ├── market_data.py    # GET /v1/market-data/{daily,regime-inputs,sec-filings,news}
│   ├── pipeline.py       # GET /v1/pipeline/{status,runs}, POST /v1/pipeline/trigger
│   └── session.py        # GET /v1/session/{today,stream,events/stats,history,dates} — UI dashboard + SSE
│   ├── quarantine.py     # POST /v1/quarantine/snapshots/{id}, GET /v1/quarantine/log
│   ├── skills.py         # GET /v1/skills — repository metadata only, NOT runtime discovery
│   └── snapshots.py      # POST/GET /v1/snapshots, /{id}
├── analytics/
│   ├── execution.py      # slippage_bps(), fill_ratio(), cumulative_fill(), order_outcome_summary(), execution_latency_seconds()
│   ├── market.py         # realized_volatility_annualized(), relative_strength(), opening_gap(), market_breadth(), intraday_trend(),
│   │                     # follow_through_day(), distribution_day_count(), sector_uptrend_participation()
│   ├── performance.py    # trade_statistics(), maximum_drawdown(), cash_flow_aware_return(),
│   │                     # sortino_ratio(), calmar_ratio(), historical_var(), information_ratio()
│   ├── portfolio.py      # gross_exposure(), net_exposure(), position_weights(), sector_weights(), max_concentration(), return_correlation()
│   ├── ranking.py        # min_max_normalize(), weighted_score(), feature_contributions(), rank_candidates()
│   ├── research.py       # validate_evaluation_period(), validate_point_in_time(), compare_experiments(), assess_limitations()
│   └── technical.py      # atr(), ema(), rsi(), macd(), bollinger_bands() — Wilder smoothing, Decimal arithmetic
├── agent_tier/
│   ├── service.py        # start_run (one active run, token budget), verification, AGENT_SCHEDULE scheduler, AGENT_SKILLS allowlist
│   ├── gateway.py        # cached GET {AGENT_URL}/v1/models probe (agent tier liveness; never gates /health)
│   ├── value.py          # GET /v1/agent/value report + agent alert gauges
│   ├── evidence.py       # evidence grounding: render_evidence() from the ledger, check_write() (REST rule 7), run_grounding_problems()
│   ├── refs.py           # compute by reference: InputRef {ref, path} | {given}, resolve_path(), resolve_inputs() (same-step refusal)
│   └── safe_calc.py      # AST-whitelist arithmetic evaluator for the `calc` MCP tool (no eval/exec, bounded)
├── mcp_server/
│   ├── server.py         # FastMCP (official `mcp` SDK 1.x) typed tools — thin wrappers over REST, provenance stamped
│   └── asgi.py           # /mcp route: bearer auth in front of the stateless streamable-HTTP transport; lifespan
├── adapters/
│   ├── agent_harness.py        # Hermes /v1/runs client: SSE (event key, comments, terminal set), timeout+stop, approvals denied, RunResult
│   ├── backend.py              # BackendAdapter — HTTP client for alt-backend intelligence-export API
│   ├── data_errors.py          # typed provider errors {provider, kind, retryable, message} + finalize()/is_unavailable()
│   ├── econ_calendar.py        # Fed (calendar.json + FOMC page), BLS/BEA iCal, Census — macro release dates (12h cache)
│   ├── polymarket.py           # LOG-ONLY Polymarket odds (FOMC/CPI) for fixed configured gamma slugs
│   ├── nasdaq_public.py        # Nasdaq earnings calendar (BMO/AMC), split calendar, Nasdaq Trader halts RSS
│   ├── public_http.py          # fetch() with timeout + per-provider Prometheus counters; TTLCache (short fail TTL)
│   ├── yahoo_events.py         # yfinance earnings timing fallback + recent splits/dividends
│   ├── fixture.py              # FixtureAdapter — synthetic SYNTHETIC_FIXTURE observations for tests
│   ├── marketaux.py            # MarketauxAdapter — optional financial news (requires MARKETAUX_API_TOKEN)
│   ├── nemotron_decision.py    # NemotronDecisionAdapter — Nemotron 3.5 Decision 8B POST /v1/systemone (optional)
│   ├── sec_edgar.py            # SecEdgarAdapter — SEC filing retrieval (rate-throttled, 100ms between requests)
│   ├── tickertrace.py          # TickerTraceAdapter — ETF institutional flow (free, no key, 5-min cache; failures negative-cached)
│   ├── tradingview_screener.py # TradingViewAdapter — gap scanner + sector uptrend (vendored v3.2.2, 5-min cache; failures negative-cached)
│   └── yahoo_finance.py        # YahooFinanceAdapter — public daily bars for SPY/QQQ/IWM/VIX (yfinance, 5-min cache per symbol; failures negative-cached)
├── contracts/
│   ├── core.py           # All Pydantic v2 models (see Models section below)
│   ├── advisory.py       # AdvisoryAnalysis — typed output of agent-tier skills (advisory_only: true)
│   └── export_schemas.py # Generates contracts/v1/*.json from models; run to export
├── storage/
│   ├── digests.py            # Canonical SHA-256 content digests (idempotency / conflict detection)
│   ├── duckdb_database.py    # DuckDatabase class — single-writer ThreadPoolExecutor, versioned migrations (MIGRATIONS)
│   ├── duckdb_repositories.py # SnapshotRepo, IntelligenceRepo, ExperimentRepo, PurgeRepo — isolation_clause(), ConflictError→409
│   ├── ops_store.py          # Kill-switch state + append-only risk_halt_events / admin_audit_log
│   ├── agent_runs.py         # AgentRunRepo — agent_runs ledger (migration 7), produced_records(run_id)
│   ├── evidence_ledger.py    # EvidenceLedgerRepo — agent_evidence per-run evidence ledger (migration 9)
│   ├── backup.py             # create_backup (EXPORT DATABASE), restore_backup (IMPORT + count check), schedule
│   ├── migrate_sqlite.py     # One-way migration from old SQLite format to DuckDB
│   └── verify_migration.py   # Field-by-field migration verification
├── pipeline/
│   ├── __init__.py
│   ├── deterministic.py  # DeterministicSkillRunner — market-regime, catalyst-research, opportunity-ranking,
│   │                     # premarket-scan, event-calendar, eligibility (no LLM)
│   ├── event_risk.py     # build_event_calendar(), build_eligibility() — injectable EventProviders
│   └── runner.py         # PipelineRunner — background task, polling loop, circuit breaker, LLM enhancement (fetches data → structured prompt → parse JSON → publish)
├── market_calendar.py # NYSE holidays + early closes (algorithmic), is_trading_day, session_close_et, monthly_opex_date, session_date_et
├── observability.py   # altagi_* Prometheus metrics (provider counters, freshness gauges, pipeline/kill-switch/backup collector)
├── ops/freshness.py   # freshness evaluation + 60s monitor loop that refreshes gauges
│   ├── deterministic.py  # DeterministicSkillRunner — market-regime, catalyst-research, opportunity-ranking (no LLM)
│   └── runner.py         # PipelineRunner — background task, polling loop, circuit breaker; deterministic only (no agent calls)
├── market_calendar.py # NYSE holidays (algorithmic), is_trading_day, next_trading_day, session_date_et
├── events.py     # In-memory async event bus — SSE pub/sub, 100-subscriber limit, 50-event ring buffer
├── client.py     # IntelligenceClient — Python HTTP client used by cli.py for local API calls
├── config.py     # Settings (pydantic-settings, ALT_AGI_* prefix, all defaults shown below)
├── main.py       # FastAPI lifespan — DuckDatabase, CORS, X-Request-ID middleware, pipeline task
└── cli.py        # `alt-agi serve` CLI entry point

contracts/v1/        # 12 exported JSON Schemas + index.json with SHA-256 hashes
skills/              # 8 advisory agent skills (SKILL.md) using the MCP tools — session-debrief, regime-review,
                     # catalyst-review, performance-evaluation, execution-analysis, portfolio-analysis,
                     # quantitative-research, strategy-optimization. market-regime / catalyst-research /
                     # opportunity-ranking agent skills are retired (those are deterministic pipeline skills)
agent-profiles/hermes/altagi/config.yaml  # Hermes profile: MCP server connection, disabled toolsets, skills dir
postgres-init/       # PostgreSQL role init scripts for fresh-start deployments
tests/
├── contract/        # 57 tests — Pydantic validation, API contract enforcement, schema drift
├── integration/     # 46 tests — full API lifecycle with in-memory DuckDB, typed_output validation,
│                    #            superseded record filtering, purge deletion, session dashboard,
│                    #            db-admin, pipeline, market-data, FTD, GARCH, SSE, CORS, X-Request-ID
├── unit/            # 130 tests — analytics math, ranking, Sortino, Calmar, VaR, IR, GARCH,
│                    #             FTD, dist-day, sector uptrend, catalyst classification,
│                    #             Marketaux sync, event bus (publish/filter/unsubscribe)
└── fixtures/        # Shared pytest fixtures (DuckDatabase :memory:)
```

---

## Configuration — every field with exact defaults

All env vars use `ALT_AGI_` prefix. Set via environment or `.env` file.

| Variable | Default | Required in production |
|---|---|---|
| `ALT_AGI_ENVIRONMENT` | `development` | No (`production` enforces auth) |
| `ALT_AGI_HOST` | `0.0.0.0` | No |
| `ALT_AGI_PORT` | `8090` | No |
| `ALT_AGI_DB_PATH` | `/data/intelligence.duckdb` | No |
| `ALT_AGI_API_TOKENS` | `""` | **Yes** (or legacy token). JSON list `[{"name","token_sha256"\|"token","scopes":["read"\|"write"\|"admin"],"environments":["paper"]}]`; admin ⊇ write ⊇ read; `environments` optional (absent = unrestricted; see Security model) |
| `ALT_AGI_API_TOKEN` | `""` | Deprecated single full-access (admin) token; still honoured with a startup warning. Auth is skipped only in `test`/`fixture` |
| `ALT_AGI_PIPELINE_API_TOKEN` | `""` | Yes when `API_TOKENS` + pipeline are used (write-scope plaintext token for the in-process pipeline; falls back to `API_TOKEN`). Production + `PIPELINE_ENABLED=true` refuses to start unless it authenticates to a write-scoped principal in `DETERMINISTIC_PRODUCERS` |
| `ALT_AGI_DETERMINISTIC_PRODUCERS` | `"pipeline,legacy-api-token,anonymous-test"` | No (principals that may claim `model_id=deterministic`, write operational typed outputs and supersede legacy/other-deterministic records) |
| `ALT_AGI_METRICS_PUBLIC` | `false` | No (`/metrics` requires read scope unless true) |
| `ALT_AGI_DOCS_ENABLED` | `true` | No (`/docs`, `/redoc`, `/openapi.json`) |
| `ALT_AGI_POLYMARKET_MARKETS` | `""` | No (JSON list of fixed markets `[{"event_type":"FOMC_DECISION"\|"CPI","date":"YYYY-MM-DD","slug":"…"}]` → log-only `EventCalendar.event_odds`; empty = disabled, no request) |
| `ALT_AGI_RATE_LIMIT_ENABLED` | `true` | No (upstream-provider protection; off switch) |
| `ALT_AGI_RATE_LIMIT_MARKET_DATA` | `300/minute` | No (per principal, `/v1/market-data/*`) |
| `ALT_AGI_RATE_LIMIT_HEAVY_ANALYTICS` | `60/minute` | No (per principal, `POST /v1/analytics/performance`) |
| `ALT_AGI_RATE_LIMIT_MCP` | `300/minute` | No (per principal, `/mcp`) |
| `ALT_AGI_YAHOO_TIMEOUT_SECONDS` | `10.0` | No (yfinance `history(timeout=)`) |
| `ALT_AGI_PIPELINE_EXECUTOR_WORKERS` | `4` | No (dedicated pipeline thread pool) |
| `ALT_AGI_BACKUP_DIR` | `/data/backups` | No |
| `ALT_AGI_BACKUP_RETENTION_COUNT` | `7` | No |
| `ALT_AGI_BACKUP_SCHEDULE_ENABLED` | `true` | No (daily backup on NYSE trading days) |
| `ALT_AGI_BACKUP_SCHEDULE_TIME_ET` | `16:30` | No |
| `ALT_AGI_API_URL` | `http://localhost:8090` | No |
| `ALT_AGI_BACKEND_BASE_URL` | `""` | No (import endpoint returns 503 if unset) |
| `ALT_AGI_BACKEND_READ_TOKEN` | `""` | No |
| `ALT_AGI_HTTP_TIMEOUT_SECONDS` | `15.0` | No |
| `ALT_AGI_LOG_LEVEL` | `INFO` | No |
| `ALT_AGI_MARKETAUX_API_TOKEN` | `""` | No (unprefixed `MARKETAUX_API_TOKEN` also accepted) |
| `ALT_AGI_SEC_EDGAR_USER_AGENT` | `""` | No (unprefixed `SEC_EDGAR_USER_AGENT` also accepted) |
| `ALT_AGI_BLS_USER_AGENT` | `""` | No (contact UA for the BLS release iCal; falls back to SEC UA; empty → CPI/PPI/NFP dates skipped) |
| `ALT_AGI_INTEL_RETENTION_DAYS` | `90` | No (purge eligibility window for intelligence records) |
| `ALT_AGI_SNAPSHOT_RETENTION_DAYS` | `90` | No (purge eligibility window for snapshots) |
| `ALT_AGI_FIXTURE_RETENTION_DAYS` | `7` | No (purge window for SYNTHETIC_FIXTURE / QUARANTINED_FIXTURE) |
| `ALT_AGI_AGENT_AUDIT_RETENTION_DAYS` | `90` | No (purge window for finished `agent_runs` + their `agent_evidence`, and `extractor_runs`; 0 disables) |
| `ALT_AGI_DB_ALERT_ROW_THRESHOLD` | `100000` | No (WARNING logged when any table exceeds this count) |
| `yfinance` | Python dependency | No (market-data/daily degrades gracefully if absent) |
| `ALT_AGI_PIPELINE_ENABLED` | `false` | No (must explicitly opt in) |
| `ALT_AGI_PIPELINE_POLL_INTERVAL_SECONDS` | `30` | No |
| `ALT_AGI_PIPELINE_MAX_RUNTIME_SECONDS` | `90` | No (circuit breaker) |
| `ALT_AGI_PIPELINE_INSTALLATION_ID` | `pipeline-runner-01` | No |
| `ALT_AGI_PIPELINE_ENVIRONMENTS` | `"paper"` | No (comma list of paper\|live whose CANDIDATES snapshots are polled; keep within the pipeline principal's token environments) |
| `ALT_AGI_AGENT_REQUIRED` | unset (= `true` when `ENVIRONMENT=production`) | Production refuses to start unless `AGENT_URL`, `AGENT_API_KEY` (no placeholder), MCP, a write-scoped (never admin) `AGENT_PRINCIPALS` token, a valid non-empty `AGENT_SCHEDULE` and sane budgets are configured; non-production warns |
| `ALT_AGI_AGENT_URL` | `""` | **Yes in production** (agent gateway base URL, e.g. `http://hermes:8642`; enables runs + the schedule) |
| `ALT_AGI_AGENT_API_KEY` | `""` | **Yes in production** (bearer for the gateway = Hermes `API_SERVER_KEY`) |
| `ALT_AGI_AGENT_MODEL` | `""` | No (empty = the agent profile's configured model; a value is sent as the provider model — Hermes does not treat it as an alias) |
| `ALT_AGI_AGENT_RUNS_PATH` | `"/v1/runs"` | No |
| `ALT_AGI_AGENT_RUN_TIMEOUT_SECONDS` | `900` | No (wall-clock budget per run; on expiry the run is stopped) |
| `ALT_AGI_AGENT_SCHEDULE` | `session-debrief@16:15,regime-review@16:20,catalyst-review@16:25` | No (ET, trading days, each once per day, sequential; times must be ≥ 16:00; empty → no schedule, refused in production) |
| `ALT_AGI_AGENT_SCHEDULE_STRATEGY_ID` / `_ENVIRONMENT` | `ALT-ORB-01` / `paper` | No (scope args of scheduled runs; old `AGENT_DEBRIEF_*` names accepted) |
| `ALT_AGI_AGENT_DAILY_TOKEN_BUDGET` | `0` (unlimited) | No (owner decision: quality over cost — usage is always measured; set >0 only to opt in to a daily budget that skips runs once exhausted) |
| `ALT_AGI_AGENT_MAX_TOKENS_PER_RUN` | `0` (no flag) | No (>0 flags runs as `runtime.over_token_cap` for cost review; never stops a run) |
| `ALT_AGI_AGENT_POLL_INTERVAL_SECONDS` | `60` | No (agent loop: gateway probe, metrics, schedule) |
| `ALT_AGI_AGENT_GATEWAY_PROBE_TTL_SECONDS` / `_TIMEOUT_SECONDS` | `60` / `5` | No (cache / timeout of the gateway probe) |
| `ALT_AGI_AGENT_PRINCIPALS` | `"hermes"` | No (principals treated as LLM agents: active-run producer_run_id + advisory-only outputs; only their /mcp reads are recorded as evidence) |
| `ALT_AGI_EVIDENCE_MAX_PAYLOAD_BYTES` | `262144` | No (kept payload per evidence entry, 256 KB; larger → digest-only) |
| `ALT_AGI_EVIDENCE_MAX_ENTRIES_PER_RUN` | `2000` | No (entries per run that keep their payload; later reads digest-only) |
| `ALT_AGI_EVIDENCE_MAX_RUN_PAYLOAD_BYTES` | `50000000` | No (total kept evidence payload per run, 50 MB) |
| `ALT_AGI_MCP_ENABLED` | unset | **Must not be `false` in production** (unset → `/mcp` served only when `AGENT_URL` is set; `true`/`false` forces it; when off `/mcp` → 404) |
| `ALT_AGI_PIPELINE_NEMOTRON_URL` | `""` | No (Decision model for catalyst classification; keyword fallback when unset) |
| `ALT_AGI_PIPELINE_NEMOTRON_CONFIDENCE_THRESHOLD` | `0.75` | No (minimum confidence for Nemotron decisions to override keyword matching) |
| `ALT_AGI_CORS_ORIGINS` | `""` | No (empty blocks all CORS; comma-separated origins; `"*"` for local dev only — **production refuses to start with `*`**) |

Note: `ALT_AGI_STRATEGY_ID` is not a config.py field. It is an env var consumed directly by Hermes containers and compose files. The pipeline uses `ALT-ORB-01` as a fallback default in skills.

Auth is required whenever `ENVIRONMENT` is not `test` or `fixture` (no tokens configured → 503). In `production` the service refuses to start with no token, a known default token (e.g. `altagi-dev-token`), or CORS `*`. Endpoint scopes: GETs and `POST /v1/analytics/*` = read; other POSTs = write; purge/checkpoint/backup/quarantine/pipeline trigger/risk halt+reinstate/import/audit = admin. `/health` is the only always-unauthenticated endpoint.

### Security model (principals, provenance, environment access)

- **Principals** come from `ALT_AGI_API_TOKENS` entries (`name`, `token_sha256`|`token`, `scopes`,
  optional `environments`); the legacy `ALT_AGI_API_TOKEN` is the admin principal `legacy-api-token`.
  `produced_by` on every intelligence record is the authenticated principal (never the body).
- **Deterministic producers** (`DETERMINISTIC_PRODUCERS`) alone may: claim `model_id=deterministic`
  (403); write the operational typed outputs `MarketRegimeAssessment`, `CatalystAssessment`,
  `CandidateRanking`, `PremktScanResult`, `EventCalendar`, `EligibilityAssessment`, `TradeSignal`,
  `PositionSizeRecommendation` (403 for anyone else,
  admin included, whatever model_id — correct a bad record by quarantining it); supersede records whose
  `produced_by` is NULL, `legacy-api-token` or another deterministic producer (deploy-day refresh of
  legacy-token rows). Everyone else may supersede only its own records (admin: any).
- An idempotent replay (same id + same content digest) returns `created: false` before the ownership
  rule is evaluated.
- **Agent principals** (`AGENT_PRINCIPALS`): writes must cite the active agent run's
  `producer_run_id`, advisory typed outputs only, never `POST /v1/snapshots` or
  `POST /v1/extractors/runs` (403 `AGENT_WRITE_FORBIDDEN`). Conversely a non-agent principal may not cite
  an agent run id (`agr_…` or the active run) as `producer_run_id` (422).
- **Evidence grounding (agent principals, `api/provenance.py` rule 7):** agent writes cite evidence only
  by the server-minted ids of their run's evidence ledger (`agent_evidence`, `ev_<run>_<n>_<nonce>`).
  422 for: unknown ids; ids recorded by another run; observations / disagreements / hypotheses with
  empty `grounded_in`; intelligence records with no evidence; `evidence[]` entries that differ from the
  server rendering of the ledger entry (source, source_reference, `content_digest = sha256:<payload>`);
  `reviewed_record_ids` that exist in neither `intelligence` nor `snapshots`; experiments without
  `supporting_evidence`, `invalidation_conditions` or a complete `thesis_challenge` (whose
  `challenge_evidence` must be a subset of `supporting_evidence`); experiment results without
  `evidence_ids`. The MCP tools render evidence from the ledger; agents never write evidence text.
  Only reads by an agent principal are recorded, and only into its own active run (the first agent
  principal to read binds the run): a dashboard / researcher token reading /mcp during a run creates
  no ledger entry, gets no evidence id and cannot reference the run's evidence.
- **Environment access**: a token entry with `environments` (e.g. `["paper"]`) gets 403
  `ENVIRONMENT_FORBIDDEN` for any `environment=` query outside the list (session/health endpoints that
  default to `paper` are checked too), for `exclude_fixtures=false` without an `environment`, and for
  by-id reads / writes of a record outside the list (`GET /v1/intelligence/{id}`, `GET /v1/snapshots/{id}`,
  `POST /v1/intelligence`, `POST /v1/snapshots`). PUBLIC_OBSERVATION is always allowed; LIVE_ACTUAL is
  never returned to a principal whose list excludes `live`. No list = unrestricted (backward compatible).
  Recommended: `hermes` → `["paper"]`, `alt-ui` → `["paper"]`, ORB worker → its own environment.
- **/mcp** is authenticated by `mcp_server/asgi.py` (read scope to connect; tools forward the same token
  to REST, so writes need write scope and every rule above applies) and rate limited per principal.

Session dates are **US/Eastern NYSE trading days** (`alt_agi/market_calendar.py`), never UTC dates.

---

## DuckDB schema (6 intelligence tables + 3 ops tables)

DuckDB is embedded — it runs inside the FastAPI process, not as a separate server. File path is on a named Podman volume. DuckDB file locking prevents more than one OS process from opening the same file. Within the process, `ThreadPoolExecutor(max_workers=1)` serializes all database operations to a single thread. **Never run more than one uvicorn worker** (`--workers 1`); additional workers will fail with a DuckDB IOException on startup.

Tables: `metadata`, `snapshots`, `intelligence`, `experiments`, `experiment_results`, `quarantine_log`

Schema versioning: `metadata.schema_version` (integer). `_SCHEMA` in `duckdb_database.py` is the frozen
version-1 DDL; every change is an ordered, idempotent entry in `MIGRATIONS` (e.g. `ALTER TABLE ... ADD
COLUMN IF NOT EXISTS` + backfill), applied at connect inside a transaction. Existing files upgrade in place;
a file with a newer version than the code refuses to start. Never edit `_SCHEMA` — add a migration.
Migrations: 2 content digests, 3 `produced_by`, 4 market-wide public records re-stamped `__market__`
(digest recomputed) + point-in-time indexes (`idx_quarantine_type_id`, `idx_intel_strategy_type_recorded`),
6 `extractor_runs`, 7 `agent_runs`, 8 `EventCalendar`/`EligibilityAssessment` public rows re-stamped `__market__`,
9 `agent_evidence` (per-run evidence ledger).

Agent ledger (migration 7): `agent_runs` — run_id (alt-agi `agr_…`, = producer_run_id of everything the run writes), harness_run_id (Hermes `run_…`), skill, trigger (schedule|on_demand), args, session_date, status (queued|running|completed|failed|cancelled|interrupted|timeout|approval_denied|error), started_at/finished_at, usage, runtime, tools_called, skill_loaded, verified, error, produced_record_ids. Runs left active by a crashed process are marked `error` at startup.

Evidence ledger (migration 9): `agent_evidence` — evidence_id (server-minted `ev_<run12>_<seq>_<nonce>`), run_id (→ `agent_runs.run_id`), seq, tool, args, payload (exact read result shown to the agent, kept only within the bounds below), payload_sha256, payload_bytes, payload_kept, source, source_reference, as_of (data time), known_at (when the server knew/retrieved it), derived_from, inputs, recorded_at. One row per agent-principal MCP read tool call made while a run is active; nothing is recorded outside a run. Evidence ids carry a 64-bit nonce (`secrets.token_hex(8)`). Bounds: a payload is kept only if ≤ 256 KB (`EVIDENCE_MAX_PAYLOAD_BYTES`), the run has < 2,000 entries (`EVIDENCE_MAX_ENTRIES_PER_RUN`) and its kept total stays ≤ 50 MB (`EVIDENCE_MAX_RUN_PAYLOAD_BYTES`); otherwise the read is still returned to the agent (flagged `evidence_payload_kept: false` + `evidence_note`) but recorded digest-only — citable, while path references into it are refused with the reason. Run verification reports `runtime.evidence_digest_only`.

Purge / stats coverage: `/v1/db/stats`, the `DB_ALERT_ROW_THRESHOLD` alert and the `altagi_db_table_rows` gauge include `extractor_runs`, `agent_runs`, `agent_evidence` and `agent_findings` (migration 10; never purged — it is the value record). `POST /v1/db/purge` has an `agent_audit` category (`AGENT_AUDIT_RETENTION_DAYS`, override `agent_audit_retention_days>=1`): finished runs started and finished before the window are deleted together with their evidence (evidence of a younger or still-active run is never purged; orphaned evidence older than the window goes too), `extractor_runs` by `created_at`; dry_run reports eligible counts and reference breaks.

Rollback of migration 9: back up (`POST /v1/db/backup`) before deploying; an older build refuses a v9 file, so roll back by restoring that backup with the old image (`docs/deployment/production.md`, "Rollback note"). Do not hand-edit `metadata.schema_version` unless restoring is impossible.

Ops tables (`storage/ops_store.py`, created by `DuckDatabase.connect()`): `risk_halt_state` (current kill-switch state, restored at startup — a halted system stays halted), `risk_halt_events` and `admin_audit_log` (append-only; never updated, deleted or purged).

Backups: `POST /v1/db/backup` (admin) runs CHECKPOINT + `EXPORT DATABASE` in-process into `BACKUP_DIR/alt-agi-<ts>`; restore offline with `python -m alt_agi.cli db-restore` — see `docs/deployment/backup-restore.md`. Never copy the live `.duckdb` file.

Key invariants enforced by `duckdb_repositories.py`:
- Same ID + same content → idempotent ("exists"); same ID + different content → HTTP 409 ConflictError.
  "Content" is a server-computed SHA-256 over every client-supplied field (timestamps normalised to UTC),
  stored in `intelligence.content_digest` / `snapshots.canonical_digest` / `experiments.content_digest` /
  `experiment_results.content_digest`. A client snapshot `content_digest` is kept verbatim as the
  producer's domain digest (alt-backend's candidate digest) and folded into the canonical hash — it is
  never trusted for idempotency.
- Intelligence records are immutable; revise by publishing a new id with `supersedes_id`
- `recorded_at` is always server-assigned (never from client)
- Timestamps stored as TIMESTAMPTZ (native UTC)
- Purge never deletes experiments, quarantine_log or QUARANTINED_FIXTURE rows; retention 0 = disabled

---

## Pydantic models (contracts/core.py)

**Enums:** `SourceType`, `DataQuality`, `SnapshotType`, `IntelligenceStatus`, `MarketDirection`, `MarketStructure`, `VolatilityLevel`, `CatalystStatus`, `CatalystCategory`, `RankingCompleteness`, `ConsumptionResult`

**Core models:** `StrategyContext`, `SourceSnapshot`, `IntelligenceRecord`, `EvidenceEntry`

**Typed outputs:** `MarketRegimeAssessment`, `CatalystAssessment` (contains `CatalystItem`s), `CandidateRanking` (contains `RankingEntry`s; optional `tier: approved|doubtful`), `ExecutionAnalysis` (contains `ExecutionOrderMetrics`; same field names as `POST /v1/analytics/execution` + `evidence_ids`), `PremktScanResult`, `PerformanceEvaluation`, `TradeSignal`, `PositionSizeRecommendation`, `PortfolioContext`, `StrategyProfileRecommendation`, `ExecutionProfileRecommendation`, `ExperimentSpecification`, `ExperimentResult`, `IntelligenceConsumptionEvent`, `TradeOutcomeFeedback`
**Typed outputs:** `MarketRegimeAssessment`, `CatalystAssessment` (contains `CatalystItem`s), `CandidateRanking` (contains `RankingEntry`s), `PortfolioContext`, `StrategyProfileRecommendation`, `ExecutionProfileRecommendation`, `ExperimentSpecification`, `ExperimentResult`, `IntelligenceConsumptionEvent`, `TradeOutcomeFeedback`, `EventCalendar` (contains `MarketEvent`s, `SymbolEarningsEvent`s), `EligibilityAssessment` (contains `SymbolEligibility`s)

**Payload models:** `CandidateEntry`, `CandidatesPayload`, `UniverseSymbol`, `UniversePayload` (UNIVERSE snapshot from alt-backend), `PortfolioPosition`, `PortfolioPayload`, `OrderRecord`, `ExecutionsPayload`, `ClosedTrade`, `PerformancePayload`

All timestamps must be timezone-aware. `SourceSnapshot.available_at` must be ≥ `observed_at`. `IntelligenceRecord.valid_until` must be > `as_of`.

---

## Source types and their meaning

| Source type | Meaning |
|---|---|
| `LIVE_ACTUAL` | Real broker execution, real capital — strict environment isolation |
| `PAPER_ACTUAL` | Real Alpaca Paper account observations — strict environment isolation |
| `HISTORICAL_REPLAY` | BAR_MODELED replay from alt-backend orb_replay.py |
| `SHADOW_SIMULATION` | Hypothetical allocation calculations |
| `PUBLIC_OBSERVATION` | Public market data (SEC EDGAR, Marketaux) — shareable across all environments |
| `SYNTHETIC_FIXTURE` | Test/development data — always excluded from operational retrieval |
| `QUARANTINED_FIXTURE` | Mislabeled data — preserved for audit, excluded from all retrieval |

Retrieval isolation rules (`isolation_clause()` in `duckdb_repositories.py`, applied to every read path:
`/v1/intelligence`, `/history`, `/export`, `/v1/premarket-scan`, `/v1/snapshots`, `/v1/session/*`,
`/health/trading-ready`, `/v1/analytics/timeseries`):
- `LIVE_ACTUAL` is returned only when `environment=live` is requested
- `PAPER_ACTUAL` is returned only when `environment=paper` is requested
- `PUBLIC_OBSERVATION` (market regime, catalysts, premarket scan) is always returned
- **No `environment` → only `PUBLIC_OBSERVATION` (fail closed)**; list responses carry an `isolation` field saying so
- `HISTORICAL_REPLAY`, `SHADOW_SIMULATION`, `SYNTHETIC_FIXTURE`, `QUARANTINED_FIXTURE` only with `exclude_fixtures=false`
- Supersession: a record is hidden only by a superseder visible under the same isolation; a
  non-operational superseder can never hide an operational record
- Quarantining a snapshot also quarantines every intelligence record citing it in `input_snapshot_ids`

### Market-wide public records (strategy-neutral)

`PUBLIC_OBSERVATION` records of the market-wide typed outputs (`MarketRegimeAssessment`, `PremktScanResult`,
`EventCalendar`, `EligibilityAssessment` — `MARKET_WIDE_TYPED_OUTPUT_TYPES` in `contracts/core.py`) describe the market, not a strategy. There is one per
session, shared by every strategy:
- `POST /v1/intelligence` stamps `context.strategy_id = "__market__"` (`MARKET_WIDE_STRATEGY_ID`) on them,
  whatever the producer sent — so ids (`market-regime-{date}[-open]`, `premarket-scan-{date}`), supersession
  and idempotent replays never depend on which strategy's run produced them, and their SSE events broadcast
  to every subscriber.
- `strategy_id="__market__"` is reserved: any other record (another type, or a non-PUBLIC_OBSERVATION
  source) that sends it → 422.
- Any `strategy_id=` filter (list, history, export, skill-coverage, session, timeseries) also returns
  `PUBLIC_OBSERVATION` rows of a market-wide type (`strategy_clause()`); a legacy `__market__` row of any
  other type is not shared.
  `GET /v1/intelligence?strategy_id=ALT-ORB-01&environment=paper&typed_output_type=MarketRegimeAssessment`
  (the ORB worker's query) and `GET /v1/premarket-scan?session_date=...` work unchanged.
- Strategy-specific records stay strategy-scoped and carry the strategy in their id:
  `catalyst-research-{date}-{strategy}-{symbols_digest}`, `opportunity-ranking-{date}-{strategy}-{digest16}`.
  `PAPER_ACTUAL`/`LIVE_ACTUAL` records of any type are never shared across strategies.
- Fixed per-session ids (`market-regime-{date}[-open]`, `catalyst-research-…`) are re-published as
  `<id>-r<unix_ts>` superseding the old record when a re-run after expiry hits 409.
- When market-regime or catalyst-research fails (or yields no usable record) the ranking still publishes
  but carries `REGIME_UNAVAILABLE` / `CATALYST_UNAVAILABLE` limitations and `metrics.degraded_inputs`;
  the pipeline run entry is `degraded` (ranking step `degraded`) and `snapshot_chain` is marked failed.

### Point-in-time (bitemporal) reads — `known_at`

Every record has two times: producer time (`as_of`, `valid_until`) and transaction time (server-assigned
`recorded_at`; `quarantine_log.quarantined_at`). `known_at` (ISO-8601, tz-aware; 422 otherwise) on
`GET /v1/intelligence`, `/v1/intelligence/history`, `/v1/intelligence/export`, `/v1/premarket-scan` and
`GET /v1/snapshots` returns exactly what that call would have returned at the instant `known_at`:
- only rows with `recorded_at <= known_at`;
- expiry is evaluated as `valid_until > known_at` (not now) — a record expired today is visible at an earlier known_at;
- a record counts as superseded only if its superseder has `recorded_at <= known_at`;
- a quarantine applies only if logged at/before `known_at`; before that the row is visible with its
  `original_source_type` (from `quarantine_log`) and isolated accordingly;
- `/export` measures its `days` window back from `known_at`; `/premarket-scan` without `session_date` uses
  the ET date of `known_at`.
Default (no `known_at`) is the current state, unchanged. `as_of_before` is a different, producer-time filter
(`as_of <= value`) and does not give point-in-time semantics. Backtests replay what live consumers saw by
passing the consumer's decision instant as `known_at` (`pit_relation()` in `duckdb_repositories.py`).
Limitation: purged rows are gone, so replays are exact only within the retention window.

---

## Validation rules enforced at API boundaries

1. `snapshot_type` must be one of 11 valid values (incl. `UNIVERSE`)
2. `quality` must be COMPLETE, PARTIAL, or UNAVAILABLE
3. `available_at` ≥ `observed_at` (time cannot flow backwards)
4. `valid_until` > `as_of`
5. All timestamps must be timezone-aware (Z suffix or +00:00 accepted)
6. Duplicate evidence_id in a record → rejected
7. Future evidence (observed_at > as_of) → rejected
8. Unknown snapshot IDs in `input_snapshot_ids` → rejected
9. Cross-scope: snapshot strategy_id must match intelligence strategy_id
10. INSUFFICIENT_DATA records cannot publish StrategyProfileRecommendation or ExecutionProfileRecommendation
11. COMPLETE CandidateRanking requires valid typed_output dict with candidate_snapshot_id
12. Backend import with `is_production_deployment: false` → 422 PROVENANCE_REJECTED
13. `context.source_type` is required and must be a valid SourceType
14. `LIVE_ACTUAL` requires `context.environment=live`; `PAPER_ACTUAL` requires `paper` (intelligence and snapshots)
15. `supersedes_id` must exist and share strategy_id, environment and skill_name
16. COMPLETE records require non-null `typed_output`; bodies are validated through `IntelligenceRecord` / `SourceSnapshot` (findings must be objects, metrics finite)
17. `input_snapshot_ids` may not cite a quarantined snapshot
18. Experiments: tz-aware `created_at`; results need a valid `source_type` and finite metrics; same id + different content → 409
19. Intelligence/experiment writes with `model_id != "deterministic"` require a non-empty `producer_run_id` (422)
20. Agent principals (`AGENT_PRINCIPALS`) must cite the `producer_run_id` of an **active** agent run (422 otherwise) and may only publish advisory typed outputs: AdvisoryAnalysis, ExecutionAnalysis, PerformanceEvaluation, ExperimentSpecification, ExperimentResult
21. Operational typed outputs (MarketRegimeAssessment, CatalystAssessment, CandidateRanking, PremktScanResult, EventCalendar, EligibilityAssessment) only from `DETERMINISTIC_PRODUCERS` principals (403)
22. `strategy_id="__market__"` only on PUBLIC_OBSERVATION records of a market-wide type (422)
23. Supersession ownership: own records; deterministic producers also NULL / `legacy-api-token` / other deterministic owners; admin any (422) — checked after the idempotent-replay short-circuit
24. Non-agent principals may not cite an agent run id as `producer_run_id` (422); agents may not write snapshots or extractor runs (403)
25. Principals with an `environments` list: requests/records outside it → 403 `ENVIRONMENT_FORBIDDEN`
26. Agent-principal writes must be grounded in the run's evidence ledger (see Security model, rule 7): unknown / other-run evidence ids, ungrounded claims, evidence not matching the ledger, non-existent `reviewed_record_ids`, experiments without thesis challenge + invalidation conditions, results without `evidence_ids` → 422

---

## API access — consumers and documentation

There is one REST API. Any authorized consumer uses it with a Bearer token.

**Interactive docs (live when the service is running):**

| URL | Purpose |
|---|---|
| `GET /docs` | Swagger UI — explore and call every endpoint in the browser |
| `GET /redoc` | ReDoc — clean reference documentation |
| `GET /openapi.json` | OpenAPI 3.1.0 machine-readable spec — use for code generation or client SDKs |

**Who calls this API:**

| Consumer | Pattern |
|---|---|
| Agent harness | Typed MCP tools at `/mcp` only (its own write-scoped `hermes` token); alt-agi starts its runs via the gateway |
| ORB worker / trading backend | Reads `GET /v1/intelligence` to adjust decisions (never waits in hot path) |
| Dashboard / UI | Reads intelligence, skill coverage, experiments for display |
| Backend services | Calls `POST /v1/analytics/*` for deterministic math without LLM |
| Import job | Calls `POST /v1/import/backend` to pull observations from alt-backend reader |

**Key read endpoints for UI/backend consumers:**
```bash
# Current intelligence for a strategy/environment (excludes expired and fixtures by default)
GET /v1/intelligence?strategy_id=ALT-ORB-01&environment=paper&skill_name=market-regime

# Skill run history — how often each skill has fired
GET /v1/intelligence/skill-coverage?strategy_id=ALT-ORB-01

# Full audit trail
GET /v1/intelligence/history?strategy_id=ALT-ORB-01&limit=50

# Experiments and results
GET /v1/experiments

# Public market data (Yahoo Finance, cached 5 minutes)
GET /v1/market-data/daily?symbols=SPY,QQQ,IWM,VIX&days=10
GET /v1/market-data/regime-inputs?days=10
GET /v1/market-data/sec-filings?symbol=NVDA&forms=8-K&max_results=5
GET /v1/market-data/news?symbols=NVDA,AMD&max_articles=10
# Every /v1/market-data/* response also carries data_errors [{provider, kind: unavailable|timeout|
# invalid|rate_limited, retryable, message}] and data_status (ok|partial|unavailable). A provider
# failure is NOT a fact about the market: treat it as unavailable (a limitation), never as
# "no news / no filings / no movers". The pipeline's catalyst-research marks a symbol NONE_FOUND
# only when every source answered; with a failed source it is UNKNOWN with the gap named.
# Failures are negative-cached under the success key (Yahoo per symbol, TradingView,
# TickerTrace): 45 s for timeout/unavailable/invalid, 5 min or the provider's Retry-After
# (max 1 h) for rate_limited — at most one provider attempt per window. A cached failure keeps
# data_errors/data_status and adds cached_failure + backoff_remaining_seconds.
```

**All endpoints:**
```
GET    /health
GET    /health/trading-ready                 ← lightweight liveness probe (no DB query)
GET    /v1/skills
GET    /v1/skills/{name}
POST   /v1/snapshots
GET    /v1/snapshots
GET    /v1/snapshots/{snapshot_id}
POST   /v1/intelligence                       ← typed_output Pydantic-validated at write time
GET    /v1/intelligence
GET    /v1/intelligence/{intelligence_id}
GET    /v1/intelligence/history
GET    /v1/intelligence/skill-coverage
GET    /v1/intelligence/generating            ← active generation entries, TTL=120s
POST   /v1/analytics/market                  ← adds FTD + dist-day when OHLCV bars provided
POST   /v1/analytics/ranking
POST   /v1/analytics/portfolio
POST   /v1/analytics/execution
POST   /v1/analytics/performance             ← Sortino, Calmar, VaR, IR, GARCH when returns[] provided
GET    /v1/market-data/daily                 ← Yahoo Finance OHLCV bars, PUBLIC_OBSERVATION
GET    /v1/market-data/regime-inputs         ← SPY+QQQ+VIX pre-formatted for market-regime skill
GET    /v1/market-data/sec-filings           ← SEC EDGAR proxy, rate-throttled
GET    /v1/market-data/news                  ← Marketaux proxy, 5-min cache
GET    /v1/market-data/etf-flow              ← TickerTrace ETF institutional flow (free, no key)
GET    /v1/market-data/gap-scanner           ← TradingView gap scanner (ORB candidate pre-filter)
GET    /v1/market-data/sector-uptrend        ← % sectors in confirmed uptrend (Price > SMA50 > SMA200)
GET    /v1/market-data/event-calendar        ← EventCalendar for a session (published record or live=true)
GET    /v1/market-data/eligibility           ← EligibilityAssessment for a session (published or live=true)
GET    /v1/ops/freshness                     ← expected premarket records vs ET deadlines (OK/LATE/MISSING/...)
GET    /v1/db/stats                          ← row counts, file size, alert status, retention config
POST   /v1/db/purge                          ← data lifecycle purge (dry_run=true default)
POST   /v1/db/checkpoint                     ← flush WAL, write clean checkpoint file
GET    /v1/pipeline/status                   ← pipeline enabled/running state, recent runs, config
POST   /v1/pipeline/trigger                  ← manually trigger skill chain for a session date
GET    /v1/pipeline/runs                     ← full run history (last 100, in-memory)
GET    /v1/session/today                     ← single-call session dashboard (skills + pipeline + db)
GET    /v1/session/stream                    ← SSE push stream; intelligence + pipeline_* events carry source_type/environment and are filtered by token environments
GET    /v1/session/events/stats              ← active SSE subscribers, ring buffer state
GET    /v1/session/history                   ← session history (past N sessions, intelligence coverage)
GET    /v1/session/dates                     ← list of session dates with intelligence records
POST   /v1/experiments
GET    /v1/experiments
POST   /v1/experiments/{experiment_id}/results
GET    /v1/experiments/{experiment_id}
GET    /v1/risk/status                       ← kill switch (persisted); non-200 must be treated as HALTED
POST   /v1/risk/halt                         ← admin; actor = authenticated principal
POST   /v1/risk/reinstate                    ← admin
GET    /v1/risk/halt-events                  ← append-only halt history
GET    /v1/risk/position-size
GET    /v1/audit/admin                       ← admin; append-only admin action log
POST   /v1/db/backup                         ← admin; EXPORT DATABASE to BACKUP_DIR
GET    /v1/db/backups                        ← admin
GET    /metrics                              ← read scope unless METRICS_PUBLIC=true
POST   /v1/import/backend
POST   /v1/quarantine/snapshots/{snapshot_id}
GET    /v1/quarantine/log
GET    /v1/agent/runs                        ← agent run ledger (read)
GET    /v1/agent/runs/{run_id}               ← one run: status, verified, tools_called, produced_record_ids
POST   /v1/agent/runs                        ← admin; run one agent skill now ({"skill", "args"}) → 202 (429 over budget)
GET    /v1/agent/status                      ← agent tier liveness: config, cached gateway probe, schedule, budget
GET    /v1/agent/findings                    ← agent findings (status/kind/window_days filters)
GET    /v1/agent/findings/{finding_id}
POST   /v1/agent/findings/{finding_id}/review ← admin (audited); verdict + note (+ actioned_ref)
GET    /v1/agent/value                       ← value report (?window_days=30) with plain assessment
POST   /mcp                                  ← MCP streamable HTTP (agent tools); bearer auth, not in OpenAPI
```

---

## How the agent tier uses this service — typed MCP tools, off the order path

```
alt-agi agent_tier ──POST /v1/runs (+SSE)──▶ Hermes API server (:8642)
        ▲                                          │ reviewed SKILL.md delivered inline (sha256 recorded)
        │ agent_runs ledger / verification          │
        └──────────── MCP streamable HTTP ◀─────────┘  /mcp on alt-agi, Bearer <hermes token>
                       typed tools → in-process REST (same auth, validation, isolation)
```

**Why MCP tools instead of terminal + httpx:** every call is schema-checked (typed tool
inputs, then the REST validators); credentials are scoped (the agent's own write-only
`hermes` principal, held in the Hermes MCP connection config — never in the model's
context, never the admin/legacy token); no secrets in LLM-written code (the profile
disables terminal/code/file/web toolsets, so there is no code path holding a token);
provenance is stamped by the tool, not trusted from the model.

**Tools** (`alt_agi/mcp_server/server.py`, `TOOL_NAMES`): read — `get_session_summary`,
`list_intelligence` (with `known_at` passthrough), `get_intelligence`, `list_snapshots`,
`get_snapshot`, `get_performance`, `get_execution_analytics`, `get_portfolio_analytics`
(analytics take a snapshot id — numbers come from stored data, never typed by the model),
`list_experiments`, `get_experiment`, `get_market_data` (daily | regime-inputs | news |
sec-filings), `calc`; write — `publish_session_debrief`, `publish_advisory_analysis`,
`publish_execution_analysis`, `create_experiment`, `publish_experiment_result`. No raw
SQL, no generic HTTP tool, no operational typed outputs.

**Evidence ledger:** during an active run every read result is recorded in `agent_evidence`
and returned with `evidence_id` + `evidence_payload_sha256`. Publish tools take ids only
(`grounded_in`, `evidence_ids`, `supporting_evidence`, `challenge_evidence`); the stored
`evidence[]` is rendered by the server (source, reference, observed/available time, payload
digest, derived-from ids, agent-given inputs flagged).

**Compute by reference:** numeric inputs of `get_performance` (`returns`, `benchmark_returns`),
`calc` (`variables`) and `publish_experiment_result` (metric values) are
`{"ref": "ev_…", "path": "payload.daily_returns[-20:]"}` (fields, `[N]`, `[a:b]`, `[*]`),
resolved server-side from the recorded payload. Refused: unknown ids, ids of another run,
ids recorded after the current call started (same-step results), digest-only entries
(over the per-entry or per-run ledger caps — still citable), and any reference from a
principal that is not the run's agent principal. Literals must be `{"given": …}` and are recorded `from="given"`, flagged in the output
(`given_inputs`), the ledger, rendered evidence and experiment-result limitations. Outputs
carry `inputs: [{name, ref|value, path, from: ref|given|snapshot}]`. `calc` evaluates an AST
whitelist (numbers, bound names, + - * / // % **≤16, constant subscripts, abs sqrt round len
sum min max mean median stdev; bounded length/nodes/list size); non-unit constants are
recorded as given.

**Thesis challenge:** `create_experiment` requires `invalidation_conditions` and a
`thesis_challenge` (`devils_advocate` from the same evidence ids, `pre_mortem`,
`prior_evidence` vs consensus / the published ORB evidence — RVOL-led selection, SSRN
4729284); stored on `ExperimentSpecification`.

**Provenance flow:** `agent_tier.service.start_run` mints `agr_<hex>` and inserts an
`agent_runs` row *before* calling the gateway; that run becomes the single active run
(a concurrent request → 409). Write tools stamp `producer_run_id = active run` and
`model_id = agent:<model>`; the REST layer rejects agent writes citing a run that is not
active. The harness sends the run id as Hermes `session_id` (fresh conversation) and
`Idempotency-Key`. After the terminal event the run is **verified** only if the stream
ended `run.completed`, Hermes `GET /v1/runs/{id}` confirms `completed`, the reviewed skill
was delivered inline (or, fallback, a `skill_view` call naming it was observed), ≥ 1 record carries the run id, and every produced
record is grounded in the run's ledger (`run_grounding_problems`; problems are listed in
`runtime.grounding_problems`); otherwise it is stored with `verified=false` and the reason.

**Triggers:** (1) post-close schedule — `AGENT_SCHEDULE` entries, each once per NYSE
trading day at/after its ET time, sequentially, deduplicated through `agent_runs`; (2) on demand —
`POST /v1/agent/runs` (admin). Both are fire-and-forget with results captured in
`agent_runs`. (See "Agent tier mandate" below for the schedule, budgets and value measurement.) The 09:35 market-regime → catalyst-research → opportunity-ranking agent
chain is retired; the pipeline never calls the harness.

**Skill invocation:** the Hermes API server does not expand `/skill` slash commands, so
alt-agi delivers the reviewed `skills/<skill>/SKILL.md` (+ `_shared/context.md`) inline in
the run input, records its sha256 in `runtime.skill_sha256`, and passes args as a JSON
block. The profile disables Hermes' `skills` toolset (no skill browsing or editing). Skills (`skills/*/SKILL.md`) reference only MCP tools, contain no example
numbers to copy, no threshold rules re-derived from code, and treat news/filing text as
untrusted data (`skills/_shared/context.md`).

**Approvals:** alt-agi never auto-approves. An `approval.request` event is answered
`deny` and the run is stopped (`approval_denied`). With the checked-in profile
(MCP server `trust: full`, terminal/code/file toolsets disabled) none should occur.

### Agent harness setup (Hermes reference implementation)

`compose.yaml` (service `hermes`, started with the stack) / `compose.dev.yaml` (`--profile agent`) run
`nousresearch/hermes-agent:stable` with the image's own ENTRYPOINT and `command:
["gateway", "run"]`, `API_SERVER_ENABLED=true`, `API_SERVER_HOST=0.0.0.0`,
`API_SERVER_KEY` (= alt-agi `ALT_AGI_AGENT_API_KEY`), port 8642 exposed on the bridge
network only, and mount `agent-profiles/hermes/altagi/config.yaml` at
`/opt/data/config.yaml` (`HERMES_HOME=/opt/data`). The profile's
`mcp_servers.altagi` entry connects to `${ALT_AGI_MCP_URL}` with
`Authorization: Bearer ${ALT_AGI_HERMES_TOKEN}` — the plaintext of the `hermes` entry
(`scopes: ["write"]`) in alt-agi's `ALT_AGI_API_TOKENS`. Set `ALT_AGI_AGENT_URL=http://hermes:8642`
on alt-agi. Hermes docs: reference/mcp-config-reference.md (url/headers, streamable HTTP
default, `trust`, `tools.include`), user-guide/features/api-server.md (`/v1/runs`,
`API_SERVER_*`), user-guide/docker.md (`gateway run`), reference/toolsets-reference.md.

### Autonomous pipeline vs agent — which runs when

| Mode | What runs | When |
|---|---|---|
| `PIPELINE_ENABLED=false` (default) | Nothing automatic | Shadow mode — gate always fails open |
| `PIPELINE_ENABLED=true` | Deterministic pipeline (decision of record) | Premarket regime 08:00–09:28 ET, chain at the 09:35 freeze |
| `AGENT_URL=<url>` set (mandatory in production) | + agent tier, off the order path | debrief 16:15, regime-review 16:20, catalyst-review 16:25 ET on trading days; on-demand via `POST /v1/agent/runs` |

### Agent tier mandate — schedule, budgets, value measurement

**Mandate.** The agent tier is ON in every deployment (paper, live, wherever the stack
runs) to *prove* that agentic work adds value and is used correctly. It stays OFF the
order path: advisory records only, deterministic records remain the decision of record,
agent output never affects sizing. `AGENT_REQUIRED` (default true in production) makes
startup refuse an incomplete tier; non-production logs the same problems as warnings.

**Liveness.** `GET /v1/agent/status` (read; `?refresh=true` re-probes) reports
configuration, gateway reachability (cached `GET {AGENT_URL}/v1/models`, 60 s), today's
schedule with each entry's run, and today's budget. `/health` shows the cached gateway
state in `agent_tier` but never probes and never changes `status` — alt-agi's liveness
does not depend on the gateway.

**Schedule.** `AGENT_SCHEDULE` (default `session-debrief@16:15,regime-review@16:20,
catalyst-review@16:25` ET) on NYSE trading days (`market_calendar.py`). One active run at a
time; entries start in time order on the agent loop (every 60 s); a started or skipped
entry is persisted (`trigger=schedule`, `session_date`) and never repeated that day.

**Budgets (opt-in; default unlimited).** Owner decision 2026-12-16: the agent must work
properly regardless of token cost, so by default nothing limits a run — usage is measured and
reported. If an operator sets `AGENT_DAILY_TOKEN_BUDGET` / `AGENT_MAX_TOKENS_PER_RUN` > 0: Before any run, today's usage is summed from `agent_runs.usage`; if a full
per-run cap no longer fits, on-demand gets 429 and scheduled entries are recorded with
`status=skipped` and the reason. After a run, `runtime.tokens` is recorded and runs over
the cap get `runtime.over_token_cap=true` (verification unchanged). Live reference:
regime-review ≈ 72k tokens / 47 s. MCP read tools return compact JSON and summaries by
default (`list_intelligence` → id/type/status/as_of/summary/key typed fields unless
`include_full=true`; `list_snapshots` → metadata + `payload_shape` unless
`include_payload=true`; `get_market_data` daily → dates/closes/returns for 10 days,
`include_ohlcv=true` for the rest; news clipped; lists capped at 25). The evidence ledger
digests exactly the trimmed payload shown.

**Findings (migration 10, `agent_findings`).** Every agent AdvisoryAnalysis (incl.
SESSION_DEBRIEF) publish extracts its disagreements, hypotheses and open questions into
findings (`run_id`, `intelligence_id`, `grounded_in`, status `open`). Restatements are
deduplicated per kind by a normalized-text hash (case, punctuation, numbers ignored) —
a repeat increments `occurrences`, it does not count again. `observation_flag` is
reserved (not auto-extracted). Findings are never purged.

**Review workflow.** `GET /v1/agent/findings?status=open` (read; `kind`, `window_days`),
then `POST /v1/agent/findings/{id}/review` (admin → admin audit log) with
`{"verdict": "confirmed|rejected|actioned|duplicate", "note": "...", "actioned_ref": "<commit|PR|experiment>"}`
(`actioned` requires `actioned_ref`). The agent's write principal can never review.

**Value report.** `GET /v1/agent/value?window_days=30` (read): runs (scheduled /
on-demand, completion and verified rates), tokens (total, per run, per verified run),
findings by kind and status, confirmed rate = (confirmed + actioned) / reviewed,
actioned count, median hours to review, agent-proposed experiments and their results,
and an `assessment` that stays honest: no runs → "not being exercised"; < 10 reviewed
findings → "value not yet demonstrated"; ≥ 30 % confirmed with ≥ 1 actioned → "value
demonstrated"; < 10 % → "low value". See docs/concepts/agent-value.md.

**Metrics / alerts** (`deploy/alerts/alt-agi.rules.yml`, group `alt-agi-agent-tier`):
`altagi_agent_runs_total{status}`, `altagi_agent_tokens_total`,
`altagi_agent_runs_over_token_cap_total`, `altagi_agent_budget_skips_total{trigger}`,
`altagi_agent_budget_remaining_tokens`, `altagi_agent_budget_exhausted`,
`altagi_agent_gateway_up`, `altagi_agent_tier_required`, `altagi_agent_findings_total{status}`,
`altagi_agent_findings_oldest_open_age_seconds`,
`altagi_agent_scheduled_run_missing{skill}` / `_failed{skill}`. Alerts:
AltAgiAgentScheduledRunMissing (30 min after the slot, trading days), AltAgiAgentScheduledRunFailed
(finished without verified completion), AltAgiAgentGatewayDown (> 15 min, critical),
AltAgiAgentBudgetExhausted, AltAgiAgentFindingsUnreviewed (> 7 days, warning).

### Nemotron Decision model — deterministic tier enhancement

Nemotron 3.5 Decision 8B is an **optional probabilistic classifier** used inside the deterministic pipeline only. It is not an agentic LLM — it makes structured multi-label decisions via `POST /v1/systemone` and returns a confidence score per answer.

**What it decides:**

1. **Catalyst type classification** (`_classify_catalyst_type` in `deterministic.py`)
   - Input: SEC filing text + news headlines for a symbol
   - Question: "What type of catalyst is this?" with options: `EARNINGS_SURPRISE`, `ANALYST_ACTION`, `REGULATORY_EVENT`, `SECTOR_CATALYST`, `FILING_ONLY`, `NEWS_ONLY`, `NONE`
   - Nemotron fires first; if confidence ≥ `NEMOTRON_CONFIDENCE_THRESHOLD` (default 0.75) the result is used
   - Falls back to keyword matching on low confidence, timeout, or any error

2. **8-K earnings disclosure gate** (inside `catalyst-research` skill)
   - Verifies whether an 8-K actually discloses earnings data vs. an administrative exhibit (Item 9.01)
   - A high-confidence NO from Nemotron overrides the date-proximity gate and reclassifies the filing as a regular catalyst

**Fallback guarantee:** If `PIPELINE_NEMOTRON_URL` is unset, or if Nemotron returns below-threshold confidence, or times out, the pipeline falls back to keyword matching with `confidence=1.0`. The pipeline never blocks waiting for Nemotron.

**Request/response format** (not OpenAI chat/completions — different endpoint):
```
POST {PIPELINE_NEMOTRON_URL}/v1/systemone
{
  "state": "<context text — filing + news>",
  "questions": {
    "catalyst_type": {
      "type": "choice",
      "instructions": "What type of catalyst is this?",
      "criteria": {"EARNINGS_SURPRISE": null, "ANALYST_ACTION": null, ...}
    }
  }
}

Response:
{
  "answers": {
    "catalyst_type": {
      "choice": "EARNINGS_SURPRISE",
      "confidence": 0.88,
      "probabilities": {"EARNINGS_SURPRISE": 0.88, "ANALYST_ACTION": 0.07, "NONE": 0.05}
    }
  }
}
```

---

## Backend relationship

alt-agi consumes Paper trading observations from `alt-backend` via its read-only export API:

```
alt-backend reader (:8000)                    alt-agi (:8090)
  GET /api/v1/intelligence-export/capabilities  ←→  POST /v1/import/backend
  GET /api/v1/intelligence-export/sessions/current
  GET /api/v1/intelligence-export/snapshots
  GET /api/v1/intelligence-export/snapshots/{id}
  GET /api/v1/intelligence-export/executions?session_id=
  GET /api/v1/intelligence-export/performance?session_id=
  GET /api/v1/intelligence-export/decisions?session_id=
```

The import endpoint verifies `is_production_deployment: true` before importing — rejects test databases.
The backend reader uses PostgreSQL role `alt_paper_reader` (read-only).
The ORB worker uses PostgreSQL role `alt_paper_executor` (write).

---

## Event calendar & eligibility contract (premarket, log-only for the worker)

Both are `PUBLIC_OBSERVATION` intelligence records published by the deterministic
pipeline under environment `public` (one per ET session date; refreshes supersede).
Read them with the convenience endpoints (flat, no isolation parameters needed) or
`GET /v1/intelligence?typed_output_type=EventCalendar&session_date=...`.

**`EventCalendar`** — published 08:00–09:28 ET (deadline 09:00; skill `event-calendar`).
Waits for the premarket scan until 08:45, then publishes regardless; the 09:15+ slot
supersedes it only if the late re-scan added symbols.
`GET /v1/market-data/event-calendar?session_date=YYYY-MM-DD[&live=true&symbols=A,B]`
- `market_events[]`: `event_type` ∈ FOMC_DECISION (14:00), FOMC_MINUTES, FOMC_PRESS_CONFERENCE,
  CPI / PPI / EMPLOYMENT_SITUATION (08:30), RETAIL_SALES, GDP, PCE, MONTHLY_OPEX,
  QUARTERLY_OPEX (triple witching), INDEX_REBALANCE (S&P/Nasdaq-100, effective after close),
  EARLY_CLOSE (13:00); `scheduled_at` (UTC), `time_et`, `importance` HIGH|MEDIUM|LOW,
  `during_regular_session`, `source`, `source_url`, `retrieved_at`.
- `earnings[]` (scan symbols only): `timing` BMO|AMC|DURING_MARKET|UNKNOWN,
  `affects_session_open` = BMO/UNKNOWN today or AMC on the previous trading day.
- Flags: `is_early_close`, `session_close_et`, `high_importance_in_session`,
  `high_importance_premarket`; `sources[]` lists every source with `available` / `error`.
- `event_odds[]` (**log-only**): Polymarket odds snapshots for the day's FOMC decision / CPI
  release — `event_type`, `market_slug`, `market_id`, `question`, `outcomes[{name, price∈[0,1]}]`,
  `closed`, `end_date`, `volume`, `source_url`, `retrieved_at`, `log_only: true`. Queried only for
  fixed slugs in `ALT_AGI_POLYMARKET_MARKETS` (keyless gamma API, no search; disabled when empty).
  Malformed markets are dropped as typed `invalid` errors. The source keeps no history, so
  `retrieved_at` is the point-in-time stamp. No flag, eligibility, ranking or worker decision reads
  these odds until enough history exists to evaluate them offline.
- Sources: federalreserve.gov `json/calendar.json` + FOMC calendar page, BLS release
  iCal (needs `ALT_AGI_BLS_USER_AGENT`), BEA release iCal, Census indicator calendar,
  Nasdaq earnings calendar (yfinance fallback), computed NYSE rules (`market_calendar.py`).

**`EligibilityAssessment`** — published 09:15–09:28 ET after the late re-scan (skill
`eligibility`; re-published whenever the scan record it assessed is superseded).
`GET /v1/market-data/eligibility?session_date=YYYY-MM-DD[&live=true&symbols=A,B]`
- per symbol: `eligible`, `reasons[]`, `halt_status` HALTED|RESUMED_TODAY|NOT_HALTED|UNKNOWN
  (Nasdaq Trader halts RSS), `corporate_actions[]` (Nasdaq split calendar + yfinance
  splits/dividends, `sessions_from_session_date`), `split_within_2_sessions`,
  `liquidity_tier` TIER_1 (≥$500M ADV) / TIER_2 (≥$100M) / TIER_3 (≥$20M) / ILLIQUID / UNKNOWN,
  `avg_dollar_volume`, `price`, `data_complete`.
- Blocking reasons (`eligible=false`): `HALTED`, `SPLIT_WITHIN_2_SESSIONS`, `PRICE_BELOW_MIN` (<$5),
  `ILLIQUID`. Informational: `RESUMED_TODAY_AFTER_HALT`, `EX_DIVIDEND_TODAY`,
  `HALT_STATUS_UNKNOWN`, `CORPORATE_ACTIONS_UNKNOWN`, `LIQUIDITY_UNKNOWN`.
- `status=INSUFFICIENT_DATA` when the halts feed was unavailable.

**Worker adoption (not yet done — alt-backend unchanged):** read both at the ~09:25
freeze; log `eligible=false` symbols and `high_importance_in_session` /
`affects_session_open` alongside the decision attribution. A missing or stale record
must fail open (trade baseline), exactly like the other intelligence types.

**Freshness:** `GET /v1/ops/freshness?session_date=` reports each expected premarket
record (regime 08:55, event calendar 09:00, scan + late re-scan 09:28, eligibility 09:28,
ranking ≤5 min after each CANDIDATES snapshot) as OK | LATE | DEGRADED | MISSING |
PENDING | NOT_EXPECTED | NOT_A_SESSION. Prometheus gauges + alert rules:
`deploy/alerts/alt-agi.rules.yml`, documented in `docs/deployment/monitoring.md`.

---

## ORB worker intelligence integration

The `altoguarda-orb-worker` container reads from a local validated cache (populated by a background refresh task). It never waits for Hermes in the order-critical path.

Modes (set via `ALT_AGI_CONSUMER_MODE` on the worker):
- `disabled` — no intelligence (default)
- `shadow` — intelligence evaluated; baseline order submitted; counterfactual recorded
- `active_paper` — intelligence-adjusted quantity submitted (Paper only; never live)

Attribution is persisted to `orb_decision_attribution` table (migration 0067) after the trading transaction commits, in a separate DB session. Attribution failures cannot abort order execution.

---

## Running tests

```bash
uv run pytest tests/unit tests/contract tests/integration tests/workflows tests/eval -q
# 981 passed: 497 unit, 103 contract, 327 integration, 42 workflows, 12 eval
# (vendor/ is on pytest's pythonpath via pyproject; tests/agent needs a live Hermes gateway)
```

Tests use in-memory DuckDB — no external services required. Integration tests use `ASGITransport` to test the full API stack without a live server.

---

## Deployment (Podman)

```bash
# Fresh start (creates postgres, runs migrations, starts all services)
podman compose -f compose.dev.yaml up -d

# Production (connects to existing alpharadar-basic-observe-db network)
podman compose up -d alt-agi alt-backend hermes   # the agent tier is mandatory in production
```

Images on GHCR:
- `ghcr.io/rrbanda/alt-agi:latest` — built on every push to main
- `ghcr.io/rrbanda/alt-backend-reader:latest` — built on every push to main

Hermes uses `nousresearch/hermes-agent:stable` — no custom build.

---

## What NOT to do

- Do not give the agent direct DuckDB access or write raw SQL — use the REST API
- Do not give the agent terminal + httpx (or any generic HTTP/SQL tool) or an alt-agi token in its prompt/env — it uses only the typed MCP tools, with its own write-scoped principal
- Do not put the agent on the order path or let agent output supersede deterministic records — agent output is advisory (AdvisoryAnalysis / experiments)
- Do not share the trading PostgreSQL database — alt-agi uses DuckDB only
- Do not import from alt-backend Python modules — only HTTP API calls
- Do not submit broker orders or modify the trading strategy
- Do not run more than one alt-agi process against the same DuckDB file
- Do not call yfinance, SEC EDGAR, or Marketaux directly from outside alt-agi — use `/v1/market-data/` proxy endpoints
- Do not set PIPELINE_ENABLED=true in active_paper mode until shadow mode has validated the deterministic pipeline output
- Do not turn the agent tier off (it is mandated ON) and never let agent output reach the order path or sizing
- Do not let the agent (or its write principal) review its own findings — reviews are admin-only and audited
- Do not DELETE from DuckDB tables directly — use `POST /v1/db/purge?dry_run=true` first
- Do not DELETE from DuckDB tables directly — use `POST /v1/db/purge?dry_run=true` to preview, then `dry_run=false` to commit
