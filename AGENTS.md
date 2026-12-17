# AGENTS.md — Altoguarda Intelligence Engine

> Read this file before making any changes to alt-agi.
> It describes the system accurately enough for a coding agent to regenerate it from scratch.

---

## What this system is and is not

**alt-agi** is a FastAPI REST service that provides typed, evidence-backed intelligence to any algorithmic trading strategy across Paper and Live environments. It persists all intelligence in an embedded DuckDB database on a named Podman volume. Strategy and environment are runtime scope parameters — the system is not tied to any specific strategy or execution mode.

It is **not** a trading engine, broker client, scheduler, or agent harness. It never submits orders.

The agent tier uses a pluggable agent harness. The reference implementation is **Hermes** (NousResearch, `nousresearch/hermes-agent` v1.0.5 pinned by digest, API server on :8642). The agent tier is **mandatory (ON in every deployment) and off the order path** — its purpose is to prove that agentic work adds value while deterministic records remain the decision of record and agent output never affects sizing. It runs a post-close schedule (session-debrief, regime-review, catalyst-review, pipeline-audit, then the strategy-optimization research slot after the 16:00 ET close on trading days) and on-demand research / hypothesis / experiment / performance / execution / portfolio analysis. Its outputs are advisory analyses and experiment proposals — they never supersede or replace deterministic operational records. The agent reaches alt-agi **only through a small set of typed tools exposed by alt-agi's own MCP server** (`/mcp`, streamable HTTP), authenticated with its own write-scoped principal.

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
│   ├── experiments.py    # /v1/experiments (+ ?status=), /{id}/results, experiment loop: /catalog, /claim, /{id}/runner-result|runner-failure, /promotions, /{id}/promotion-pr|promotion-status (promoter), /reversals, /{id}/reversal-pr|reversal-status (promoter, v1.7), /{id}/promotion (admin override)
│   ├── health.py         # GET /health → {status, database, schema_version (int, DuckDB migrations), contract_version, db_engine}
│   ├── imports.py        # POST /v1/import/backend (provenance-verified, fail-closed)
│   ├── intelligence.py   # POST/GET /v1/intelligence, /history, /skill-coverage
│   ├── db_admin.py       # GET /v1/db/stats, POST /v1/db/{purge,checkpoint} — lifecycle management
│   ├── event_risk.py     # GET /v1/market-data/{event-calendar,eligibility}
│   ├── ops.py            # GET /v1/ops/freshness; ops alerts: POST /v1/ops/alerts/{webhook,worker}, GET /v1/ops/alerts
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
│   ├── technical.py      # atr(), ema(), rsi(), macd(), bollinger_bands() — Wilder smoothing, Decimal arithmetic
│   └── experiment_eval.py # experiment loop (pure): Student t (incomplete beta, no scipy), paired-by-day t-test (verdict) + per-trade Welch (informational), evaluate_arms() verdict, build_evaluation_plan(), validate_variant(), variant_digest()
├── agent_tier/
│   ├── service.py        # start_run (one active run, token budget, stray-gateway check), verification, AGENT_SCHEDULE scheduler
│   │                     # (bounded retries, debrief waits for the import), no-op outcome, orphan stop, AGENT_SKILLS allowlist
│   ├── skill_outputs.py  # per-skill expected outputs (analysis_kind / typed / runnable experiments), data scope (account|public), no-op reads / rules
│   ├── experiment_no_op.py # research-slot no-op rule: ledger shows queue full / no catalog / duplicate variant (duplicate: also catalog + experiments + debrief/audit reads, capped, counted as low-quality)
│   ├── post_close_import.py # post-close EXECUTIONS/PERFORMANCE import from alt-backend (close+10m, SESSION_COMPLETE, once per session)
│   ├── gateway.py        # cached GET {AGENT_URL}/v1/models probe (agent tier liveness; never gates /health)
│   ├── value.py          # GET /v1/agent/value report + autonomous verdict (value_verdict) + agent alert gauges
│   ├── escalation.py     # auto-escalation: issue title/body/labels rendered from the evidence + run ledgers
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
│   ├── experiments.py    # experiment loop: ExperimentCatalog, ExperimentVariant, EvaluationPlan, BacktestArms, ExperimentEvaluation, RunnerResult (corner `modes` + combine_mode_verdicts — v1.5/v1.6), FidelityGap / per-param fidelity_ok (v1.6), statuses incl. MONITORING…REVERTED (v1.7)
│   └── export_schemas.py # Generates contracts/v1/*.json from models; run to export
├── storage/
│   ├── digests.py            # Canonical SHA-256 content digests (idempotency / conflict detection)
│   ├── duckdb_database.py    # DuckDatabase class — single-writer ThreadPoolExecutor, versioned migrations (MIGRATIONS)
│   ├── duckdb_repositories.py # SnapshotRepo, IntelligenceRepo, ExperimentRepo, PurgeRepo — isolation_clause(), ConflictError→409
│   ├── ops_store.py          # Kill-switch state + append-only risk_halt_events / admin_audit_log
│   ├── agent_runs.py         # AgentRunRepo — agent_runs ledger (migration 7), produced_records(run_id)
│   ├── experiment_loop.py    # ExperimentLoopRepo — experiment_catalogs + experiment_lifecycle (migrations 14–16): create/dedupe/caps, FIFO claim, results, promotion, forward claims / reversal (v1.7)
│   ├── experiments_eval.py   # experiment_outcome_counts(db) — value-report hook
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

contracts/v1/        # 22 exported JSON Schemas (incl. experiment_catalog, experiment_runner_result) + index.json with SHA-256 hashes
skills/              # 9 advisory agent skills (SKILL.md) using the MCP tools — session-debrief, regime-review,
                     # catalyst-review, pipeline-audit (nightly audit → PIPELINE_AUDIT defects), performance-evaluation, execution-analysis, portfolio-analysis,
                     # quantitative-research, strategy-optimization. market-regime / catalyst-research /
                     # opportunity-ranking agent skills are retired (those are deterministic pipeline skills)
scripts/file_agent_issues.py  # HOST-side filer (gh CLI): files auto-escalated defects as issues, syncs state back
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
| `ALT_AGI_PURGE_SCHEDULE_ENABLED` / `_TIME_ET` | `true` / `16:45` | No (daily retention purge, `dry_run=false`, NYSE trading days; only after a backup completed today; never deletes `*_ACTUAL` rows) |
| `ALT_AGI_DB_VOLUME_SIZE_BYTES` | `0` | No (volume size for `altagi_db_volume_size_bytes` / the >80% alert; 0 = filesystem total) |
| `ALT_AGI_MAX_REQUEST_BODY_BYTES` / `ALT_AGI_MAX_LARGE_REQUEST_BODY_BYTES` | `2 MB` / `32 MB` | No (413 above; large = snapshots, intelligence, experiment catalog, runner-result, results) |
| `ALT_AGI_CANDIDATE_SNAPSHOT_PRODUCERS` | `"pipeline,legacy-api-token,anonymous-test"` | No (snapshots.produced_by the pipeline ranks; + pipeline principal + admin principals; never role/agent principals) |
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
| `ALT_AGI_AGENT_SCHEDULE` | `session-debrief@16:15,regime-review@16:20,catalyst-review@16:25,pipeline-audit@16:30,strategy-optimization@16:40` | No (ET, trading days, each once per day, sequential; times must be ≥ 16:00; empty → no schedule, refused in production) |
| `ALT_AGI_AGENT_SCHEDULE_STRATEGY_ID` / `_ENVIRONMENT` | `ALT-ORB-01` / `paper` | No (scope args of scheduled runs; old `AGENT_DEBRIEF_*` names accepted) |
| `ALT_AGI_AGENT_DAILY_TOKEN_BUDGET` | `0` (unlimited) | No (owner decision: quality over cost — usage is always measured; set >0 only to opt in to a daily budget that skips runs once exhausted) |
| `ALT_AGI_AGENT_MAX_TOKENS_PER_RUN` | `0` (no flag) | No (>0 flags runs as `runtime.over_token_cap` for cost review; never stops a run) |
| `ALT_AGI_AGENT_POLL_INTERVAL_SECONDS` | `60` | No (agent loop: gateway probe, metrics, schedule) |
| `ALT_AGI_AGENT_GATEWAY_PROBE_TTL_SECONDS` / `_TIMEOUT_SECONDS` | `60` / `5` | No (cache / timeout of the gateway probe) |
| `ALT_AGI_AGENT_PRINCIPALS` | `"hermes"` | No (principals treated as LLM agents: active-run producer_run_id + advisory-only outputs; only their /mcp reads are recorded as evidence) |
| `ALT_AGI_EVIDENCE_MAX_PAYLOAD_BYTES` | `262144` | No (kept payload per evidence entry, 256 KB; larger → digest-only) |
| `ALT_AGI_EVIDENCE_MAX_ENTRIES_PER_RUN` | `2000` | No (entries per run that keep their payload; later reads digest-only) |
| `ALT_AGI_EVIDENCE_MAX_RUN_PAYLOAD_BYTES` | `50000000` | No (total kept evidence payload per run, 50 MB) |
| `ALT_AGI_AGENT_AUTO_ESCALATE_SEVERITIES` | `blocker,high` | No (PIPELINE_AUDIT defect severities from verified runs eligible for automatic GitHub issues; empty disables) |
| `ALT_AGI_AGENT_AUTO_ESCALATE_ENVIRONMENTS` | `public` | No (finding environments that may be filed — the tracker may be a public repo) |
| `ALT_AGI_AGENT_MAX_ESCALATIONS_PER_DAY` | `3` | No (hard cap on auto-filed issues per ET day, issues already recorded today count; blocker-first then oldest; plus 1 per (record_id, check) per day; 0 = none) |
| `ALT_AGI_MONITORING_PRINCIPALS` | `monitoring` | No (role principal for Alertmanager/Prometheus: only `POST /v1/ops/alerts/webhook` + `GET /metrics`; exactly `["write"]`) |
| `ALT_AGI_WORKER_ALERT_PRINCIPALS` | `orb-worker` | No (only principals that may `POST /v1/ops/alerts/worker`; read scope suffices; never an agent; an env-restricted one gets its single environment stamped, 422 if several) |
| `ALT_AGI_ALERTMANAGER_REPEAT_INTERVAL_SECONDS` | `14400` | No (firing Alertmanager alert not re-notified within 3× → resolved `stale` by the 60 s monitor loop) |
| `ALT_AGI_RATE_LIMIT_OPS_ALERTS` | `300/minute` | No (per principal, `/v1/ops/alerts*`) |
| `ALT_AGI_WORKER_ALERT_TTL_MINUTES` | `60` | No (worker alert auto-resolves after this unless repeated; repeats inside it are deduplicated) |
| `ALT_AGI_MONITORING_HEARTBEAT_STALE_SECONDS` | `600` | No (Watchdog heartbeat older than this → `monitoring.status=stale`) |
| `ALT_AGI_ALERT_EVENT_RETENTION_DAYS` / `_RESOLVED_RETENTION_DAYS` | `30` / `30` | No (purge of `ops_alert_events` / resolved `ops_alerts`; 0 = keep) |
| `ALT_AGI_ISSUE_FILER_PRINCIPALS` | `issue-filer` | No (write-scoped principals that may read escalations and record issues / issue state; admin always, agents never) |
| `ALT_AGI_AGENT_VALUE_START_DATE` | `""` | No (value assessment window start YYYY-MM-DD ET; empty = first verified scheduled run) |
| `ALT_AGI_AGENT_VALUE_MIN_DAYS` / `_MIN_CONFIRMED` | `28` / `3` | No (verdict COLLECTING for N trading days; VALUE_SHOWN needs ≥ N confirmed defects + improved experiments and verified rate ≥ 0.8) |
| `ALT_AGI_MCP_ENABLED` | unset | **Must not be `false` in production** (unset → `/mcp` served only when `AGENT_URL` is set; `true`/`false` forces it; when off `/mcp` → 404) |
| `ALT_AGI_EXPERIMENT_RUNNER_PRINCIPALS` | `"experiment-runner"` | No (only these may PUT the catalog, claim, post runner-result/-failure; never an agent principal or deterministic producer — production refuses an overlap) |
| `ALT_AGI_EXPERIMENT_PROMOTER_PRINCIPALS` | `"experiment-promoter"` | No (only these may record promotion PRs / merged-closed state) |
| `ALT_AGI_EXPERIMENT_WINDOW_YEARS` / `_SPLIT_FRACTION` / `_MIN_REPLICATION_DAYS` | `3` / `0.7` / `250` | No (pre-registered windows, stamped per experiment) |
| `ALT_AGI_EXPERIMENT_MIN_TRADES` / `_MIN_OOS_TRADES` / `_MIN_DELTA_R` / `_MAX_P` / `_MAX_DD_WORSENING` / `_SHARPE_TOLERANCE` | `1000` / `300` / `0.02` / `0.05` / `0.02` / `0.05` | No (verdict thresholds, stamped per experiment) |
| `ALT_AGI_EXPERIMENT_FORWARD_EVERY_DAYS` / `_FORWARD_CONFIRMED_EVERY_DAYS` / `_FORWARD_MIN_DAYS` | `20` / `60` / `60` | No (v1.7 forward claims after a merged promotion; verdicts act only after MIN_DAYS trading days) |
| `ALT_AGI_EXPERIMENT_FORWARD_MIN_TRADES` / `_FORWARD_MIN_OOS_TRADES` | `200` / `50` | No (forward trade-count minimums; other thresholds = the plan's) |
| `ALT_AGI_EXPERIMENT_CLAIM_TTL_HOURS` / `_MAX_ATTEMPTS` | `24` / `3` | No |
| `ALT_AGI_EXPERIMENT_MAX_QUEUED` / `_MAX_PER_RUN` | `3` / `1` | No (agent guards: QUEUED+RUNNING cap → 409 queue full; runnable proposals per agent run)|
| `ALT_AGI_PIPELINE_NEMOTRON_URL` | `""` | No (Decision model for catalyst classification; keyword fallback when unset) |
| `ALT_AGI_PIPELINE_NEMOTRON_CONFIDENCE_THRESHOLD` | `0.75` | No (minimum confidence for Nemotron decisions to override keyword matching) |
| `ALT_AGI_CORS_ORIGINS` | `""` | No (empty blocks all CORS; comma-separated origins; `"*"` for local dev only — **production refuses to start with `*`**) |

Note: `ALT_AGI_STRATEGY_ID` is not a config.py field. It is an env var consumed directly by Hermes containers and compose files. The pipeline uses `ALT-ORB-01` as a fallback default in skills.

Auth is required whenever `ENVIRONMENT` is not `test` or `fixture` (no tokens configured → 503). In `production` the service refuses to start with no token, a known default token (e.g. `altagi-dev-token`), or CORS `*`. Endpoint scopes: GETs and `POST /v1/analytics/*` = read; other POSTs = write; purge/checkpoint/backup/quarantine/pipeline trigger/risk halt+reinstate/import/audit = admin. `/v1/agent/findings/{id}/issue-filed|issue-state` = write scope + `ISSUE_FILER_PRINCIPALS`/admin check in the endpoint (audited). `/health` is the only always-unauthenticated endpoint.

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
- **Experiment principals**: `experiment-runner` (alt-backend backtest runner: catalog, claim, results)
  and `experiment-promoter` (records the alt-backend PR and its merge/close), both write scope, no
  environments list needed. Named-principal checks in `api/experiments.py` (403 for anyone else, admin
  included); neither may also be an agent principal or deterministic producer (403 `ROLE_CONFLICT`).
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
- **Run scope (agent principals, rule 7 continued):** every agent record must belong to the active run that
  produced it — `skill_name` = the run's skill, an `analysis_kind` / typed output that skill is expected to
  produce (`agent_tier/skill_outputs.py`), `context.session_date` = the run's session date, `strategy_id` =
  the run's strategy, environment = the run's account environment (`paper`/`live`, from the run args), or
  `public` only for regime-review / catalyst-review when every cited evidence entry is public
  (PUBLIC_OBSERVATION records, market data, calc over those). The MCP tools stamp these from the run and
  refuse agent-supplied values that differ; the REST layer rejects mismatches (422). Numbers: every number in
  an AdvisoryAnalysis `summary` must appear in the payload of evidence the record cites and every number in an
  observation / disagreement / hypothesis statement in the evidence that claim cites (rounded to the written
  precision; formats: thousands separators, signs, `$`, `%` with or without a space (also a fraction ×100),
  `bps`/`basis points` (also a fraction ×10000; a ≥4-place text fraction also matches bps/10000), scale
  words `k/K/thousand`, `M/mn/million`, `B/bn/billion`, `trillion` (precision in the scaled unit); plain
  integers ≤ 10 (counts) need an exact integer value or list length — no rounding, no digits inside
  ids/dates; a number followed by a time unit (minutes, hours, days, sessions, bars…) also matches a number
  in the run's args; cited `calc` entries credit only their `result` and the recorded values of `ref`
  inputs — never expression literals or `given` inputs — and a calc with any given input / flagged constant,
  or over such a calc, credits no result; other tools never credit `given` input values; dates, times,
  identifiers, index names and the unit constants 0/1/2/100/252/365/10000 are not checked; `test_plan`,
  `open_questions`, `limitations` are not checked — `agent_tier/evidence.py` docstring);
  ExecutionAnalysis numbers must equal the `analytics` of a cited `get_execution_analytics` entry (the
  `publish_execution_analysis` tool copies them server-side from `analytics_evidence_id`).
- **The hermes token is for alt-agi-started runs only.** MCP calls carry no Hermes run/session id that
  alt-agi could correlate, so attribution is by principal + the single active run: hermes-principal reads are
  recorded (and its writes accepted) only while an alt-agi run is active, into that run. Do not use the hermes
  token (or the Hermes gateway's API) for ad-hoc agent sessions — their reads/writes would be attributed to
  whichever alt-agi run is active, or refused. alt-agi refuses to start a run while the gateway still reports
  an earlier alt-agi harness run active (409 / scheduled entry deferred); the Hermes API has no "list runs"
  endpoint, so runs started on the gateway by others cannot be detected.
- **Environment access**: a token entry with `environments` (e.g. `["paper"]`) gets 403
  `ENVIRONMENT_FORBIDDEN` for any `environment=` query outside the list (session/health endpoints that
  default to `paper` are checked too), for `exclude_fixtures=false` without an `environment`, and for
  by-id reads / writes of a record outside the list (`GET /v1/intelligence/{id}`, `GET /v1/snapshots/{id}`,
  `POST /v1/intelligence`, `POST /v1/snapshots`). PUBLIC_OBSERVATION is always allowed; LIVE_ACTUAL is
  never returned to a principal whose list excludes `live`. No list = unrestricted (backward compatible).
  Recommended: `hermes` → `["paper"]`, `alt-ui` → `["paper"]`, ORB worker → its own environment.
  `/v1/agent/runs[/{id}]`, `/v1/agent/findings[/{id}]` and `/v1/agent/value` honour the list too (runs by
  their account environment, findings by their record environment — public always visible — and the value
  report over the visible runs/findings/experiments). `ALT_AGI_AGENT_SCHEDULE_ENVIRONMENT` must be within
  the agent principal's list (production refuses to start otherwise; dev warns) and on-demand runs with an
  `args.environment` outside it are 422.
- **Role principals** (`EXPERIMENT_RUNNER_PRINCIPALS`, `EXPERIMENT_PROMOTER_PRINCIPALS`,
  `ISSUE_FILER_PRINCIPALS`, `MONITORING_PRINCIPALS`) are confined to their role's (method, path) allow-list
  (`ROLE_ALLOWLISTS` in `api/auth.py`); anything else → 403 `ROLE_PRINCIPAL_FORBIDDEN`. Production
  refuses role tokens without exactly `["write"]` or listed as deterministic/agent/candidate producers.
- **Ops alerts** are environment-neutral ops data (SSE `ops_alert`, `strategy_id` null, on fire/resolve/
  severity change; `/v1/session/today` has an `alerts` block). An alert tagged `paper`/`live` (worker
  `environment` field or Alertmanager `environment` label) is only shown to principals allowed that environment.
  **Gap:** alt-backend `app/alerting.py` posts to `ALTOGUARDA_ALERT_WEBHOOK_URL` with no Authorization
  header, so `POST /v1/ops/alerts/worker` answers 401 until alt-backend sends `Bearer <orb-worker token>`
  (the endpoint is never unauthenticated).
- **Snapshot provenance**: `snapshots.produced_by` (migration 17) = authenticated principal (in-process
  backend imports: the pipeline principal). The pipeline ranks only CANDIDATES from
  `CANDIDATE_SNAPSHOT_PRODUCERS` / the pipeline principal / admins (NULL = pre-migration legacy only).
- **/mcp** is authenticated by `mcp_server/asgi.py` (in production only `AGENT_PRINCIPALS` may connect; tools forward the same token
  to REST, so writes need write scope and every rule above applies) and rate limited per principal.

Session dates are **US/Eastern NYSE trading days** (`alt_agi/market_calendar.py`), never UTC dates.

---

## DuckDB schema (6 intelligence tables + 3 ops tables)

DuckDB is embedded — it runs inside the FastAPI process, not as a separate server. File path is on a named Podman volume. DuckDB file locking prevents more than one OS process from opening the same file. Within the process, `ThreadPoolExecutor(max_workers=1)` serializes all database operations to a single thread. **Never run more than one uvicorn worker** (`--workers 1`); additional workers will fail with a DuckDB IOException on startup.

Tables: `metadata`, `snapshots`, `intelligence`, `experiments`, `experiment_results`, `quarantine_log`
(+ `experiment_catalogs`, `experiment_lifecycle` — migration 14; `experiments` stays immutable, the mutable
lifecycle lives in its own table because DuckDB cannot UPDATE a row referenced by an FK once indexed)

Schema versioning: `metadata.schema_version` (integer). `_SCHEMA` in `duckdb_database.py` is the frozen
version-1 DDL; every change is an ordered, idempotent entry in `MIGRATIONS` (e.g. `ALTER TABLE ... ADD
COLUMN IF NOT EXISTS` + backfill), applied at connect inside a transaction. Existing files upgrade in place;
a file with a newer version than the code refuses to start. Never edit `_SCHEMA` — add a migration.
Migrations: 2 content digests, 3 `produced_by`, 4 market-wide public records re-stamped `__market__`
(digest recomputed) + point-in-time indexes (`idx_quarantine_type_id`, `idx_intel_strategy_type_recorded`),
6 `extractor_runs`, 7 `agent_runs`, 8 `EventCalendar`/`EligibilityAssessment` public rows re-stamped `__market__`,
9 `agent_evidence` (per-run evidence ledger), 10 `agent_findings`, 11 `snapshots.session_date` backfilled from
`payload.session_date` where NULL — only for the post-session types TRADE_OUTCOME / EXECUTIONS / PERFORMANCE
(`SESSION_DATE_INFERRED_TYPES`, the same rule POST /v1/snapshots and the backend import apply; digest unchanged) +
`agent_runs.outcome`/`outcome_detail`, 12 `agent_findings` **rebuilt** (new table + INSERT … SELECT + swap,
because DuckDB refuses CREATE INDEX after UPDATEs in the same transaction): NULL strategy_id/skill → `''`,
NULL environment → the producing run's `args.environment`, else `paper`; legacy unique (kind, statement_hash)
index dropped; (kind, strategy_id, skill, statement_hash) dedupe key created. Verified on v8 (d462c69),
v10 (cb5625e) and v11 (272d075) files. 13 `agent_finding_issues` (finding_id PK, issue_url, issue_number,
filed_by/at, state, state_reason, state_updated_at/by) — a separate table because DuckDB refuses ALTER TABLE
ADD COLUMN on an indexed table; never purged.
14 experiment loop: `experiment_catalogs` + `experiment_lifecycle`
(legacy experiments backfilled NOT_RUNNABLE). Self-contained/idempotent
(`storage/experiment_loop.migration_experiment_loop`); it does not depend on 13, so a version-12 or
version-13 file upgrades to 14 (tested in `tests/integration/test_experiment_loop.py`).
15 `experiment_lifecycle.mode_verdicts` / `replication_mode_verdicts` JSON (v1.5 per-ambiguity-mode
verdicts; `ADD COLUMN IF NOT EXISTS`).
16 `experiment_lifecycle` v1.6/v1.7 columns (`sensitivity`, `promoted_at`, `forward_state`, `forward_verdict`,
`forward_mode_verdicts`, `forward_result_id`, `forward_days`, `forward_confirmed_at`, `reversal_pr_url`,
`reverted_at`; `ADD COLUMN IF NOT EXISTS`); experiments already PROMOTED become MONITORING with
`promoted_at = decided_at` and `forward_state.old_values` / `new_values` backfilled from their catalog version
(`storage/experiment_loop.migration_forward_confirmation`; upgrade from 15 tested). A MONITORING row without old
values for every promoted param is never forward-claimed (flagged "forward baseline unknown").
18 ops alerts (`storage/ops_alerts.py`): `ops_alerts` (current state per fingerprint), `ops_alert_events`
(every notification; only the retention purge deletes), `ops_monitoring_heartbeat` (Alertmanager Watchdog).

Agent ledger (migration 7): `agent_runs` — run_id (alt-agi `agr_…`, = producer_run_id of everything the run writes), harness_run_id (Hermes `run_…`), skill, trigger (schedule|on_demand), args, session_date, status (queued|running|completed|failed|cancelled|interrupted|timeout|approval_denied|error|skipped), started_at/finished_at, usage, runtime, tools_called, skill_loaded, verified, error, produced_record_ids, outcome (`published`|`no_op`, migration 11), outcome_detail. `harness_run_id` is persisted as soon as the gateway accepts the run. Runs left active by a crashed process are marked `error` (`orphaned: …`) at startup and the gateway is asked to stop their harness runs (best-effort, logged); a run whose task is cancelled at a graceful shutdown is stopped on the gateway (shielded, 5 s) and recorded `error` (`shutdown: …`) — retryable like an orphan. When status polling (after a stream drop) gets 5 consecutive 404s for the harness run, the run ends `error` (`gateway lost run: …`), retryable only if it produced no records, instead of holding the lock until the timeout.

Evidence ledger (migration 9): `agent_evidence` — evidence_id (server-minted `ev_<run12>_<seq>_<nonce>`), run_id (→ `agent_runs.run_id`), seq, tool, args, payload (exact read result shown to the agent, kept only within the bounds below), payload_sha256, payload_bytes, payload_kept, source, source_reference, as_of (data time), known_at (when the server knew/retrieved it), derived_from, inputs, recorded_at. One row per agent-principal MCP read tool call made while a run is active; nothing is recorded outside a run. Evidence ids carry a 64-bit nonce (`secrets.token_hex(8)`). Bounds: a payload is kept only if ≤ 256 KB (`EVIDENCE_MAX_PAYLOAD_BYTES`), the run has < 2,000 entries (`EVIDENCE_MAX_ENTRIES_PER_RUN`) and its kept total stays ≤ 50 MB (`EVIDENCE_MAX_RUN_PAYLOAD_BYTES`); otherwise the read is still returned to the agent (flagged `evidence_payload_kept: false` + `evidence_note`) but recorded digest-only — citable, while path references into it are refused with the reason. Run verification reports `runtime.evidence_digest_only`.

Purge / stats coverage: `/v1/db/stats`, the `DB_ALERT_ROW_THRESHOLD` alert and the `altagi_db_table_rows` gauge include `extractor_runs`, `agent_runs`, `agent_evidence` and `agent_findings` (migration 10; never purged — it is the value record). `POST /v1/db/purge` has an `agent_audit` category (`AGENT_AUDIT_RETENTION_DAYS`, override `agent_audit_retention_days>=1`): finished runs started and finished before the window are deleted together with their evidence (evidence of a younger or still-active run is never purged; orphaned evidence older than the window goes too), `extractor_runs` by `created_at`; dry_run reports eligible counts and reference breaks.

Rollback of migrations 9–13 (production is schema 8): back up (`POST /v1/db/backup`) before deploying; an older build refuses a v13 file, so rollback = restore that backup with the old image (`docs/deployment/production.md`, "Rollback note"). Do not hand-edit `metadata.schema_version` unless restoring is impossible.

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
- Purge never deletes experiments, quarantine_log or QUARANTINED_FIXTURE rows, snapshots cited in any `input_snapshot_ids`, or agent runs/evidence cited by open/escalated findings; the scheduled purge also keeps every `*_ACTUAL` row; retention 0 = disabled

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
- **Prior-session features.** The pipeline calls `/v1/market-data/regime-inputs` and `/daily` with
  `before=<session date>`: returns, realized vol, SMA50/200, ADX(14), EMA20 and the opening gap's previous
  close come only from bars dated before the session (yfinance carries the session's partial bar once it
  opens; a re-run for a past date would otherwise see later bars). Only the opening gap / intraday
  structure use the session's own prices, from its 1-minute bars; a previous close dated ≥ the session is
  refused (`OPENING_GAP_UNAVAILABLE`). The regime record's `TIMING:` limitation states pre-open estimate /
  open refresh / post-close computation; its DETERMINISTIC limitation says agent reviews never supersede it.
- **Catalyst filing window** = the last 5 NYSE trading days (`FILING_WINDOW_SESSIONS`, window and text
  agree). A NONE_FOUND resting on SEC EDGAR alone (news provider not configured) has
  `catalyst_confidence` 0.5 and a `NEWS_NOT_ASSESSED` limitation; a failed source leg gives UNKNOWN.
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
20. Agent principals (`AGENT_PRINCIPALS`) must cite the `producer_run_id` of an **active** agent run (422 otherwise) and may only publish advisory typed outputs: AdvisoryAnalysis, ExecutionAnalysis, PerformanceEvaluation, ExperimentSpecification, ExperimentResult (PIPELINE_AUDIT checks/defects: see "Pipeline audit")
21. Operational typed outputs (MarketRegimeAssessment, CatalystAssessment, CandidateRanking, PremktScanResult, EventCalendar, EligibilityAssessment) only from `DETERMINISTIC_PRODUCERS` principals (403)
22. `strategy_id="__market__"` only on PUBLIC_OBSERVATION records of a market-wide type (422)
23. Supersession ownership: own records; deterministic producers also NULL / `legacy-api-token` / other deterministic owners; admin any (422) — checked after the idempotent-replay short-circuit
24. Non-agent principals may not cite an agent run id as `producer_run_id` (422); agents may not write snapshots or extractor runs (403)
25. Principals with an `environments` list: requests/records outside it → 403 `ENVIRONMENT_FORBIDDEN`
26. Agent-principal writes must be grounded in the run's evidence ledger (see Security model, rule 7): unknown / other-run evidence ids, ungrounded claims, evidence not matching the ledger, non-existent `reviewed_record_ids`, experiments without thesis challenge + invalidation conditions, results without `evidence_ids` → 422
27. Agent records must match the run's scope (skill, expected analysis_kind / typed output, session_date, strategy, environment; public only with all-public evidence) and their numbers must appear in the cited evidence (see Security model, "Run scope") → 422
29. Experiments: `status`, `evaluation_plan`, verdicts, `pr_url` are server-assigned (422 if sent); a `variant` is validated against the current catalog (names, types, bounds, choices, 1–3 overrides, ≠ current, catalog_version current or omitted) → QUEUED, otherwise NOT_RUNNABLE with reasons; identical variant → 200 `duplicate`; agent queue cap / one runnable per run → 409
30. Runner results: active claim + matching catalog_version/phase; per-arm metrics finite, IS+OOS trades = full; a runner verdict is never accepted (computed server-side from the plan's thresholds); `<id>-primary|replication` and `-forward-<date>` result ids are reserved; `modes` needs 2–16 corners (v1.6)
31. Promotion: MONITORING (promoted) only via a merged PR recorded by the promoter; admin override is REJECTED only and never after the merge; REVERTED only via a merged revert PR recorded by the promoter (v1.7)
28. `POST /v1/snapshots` / backend import: without `context.session_date`, a valid ISO `payload.session_date` is stored as the session date — for TRADE_OUTCOME, EXECUTIONS and PERFORMANCE only (CANDIDATES and other types are never inferred); the inferred date is not part of the canonical digest, and a replay that sends the same date in context is the same snapshot (not 409)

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
GET    /v1/market-data/regime-inputs         ← SPY+QQQ+VIX pre-formatted for market-regime skill (`before=YYYY-MM-DD` → prior-session features only)
GET    /v1/market-data/sec-filings           ← SEC EDGAR proxy, rate-throttled
GET    /v1/market-data/news                  ← Marketaux proxy, 5-min cache
GET    /v1/market-data/etf-flow              ← TickerTrace ETF institutional flow (free, no key)
GET    /v1/market-data/gap-scanner           ← TradingView gap scanner (ORB candidate pre-filter)
GET    /v1/market-data/sector-uptrend        ← % sectors in confirmed uptrend (Price > SMA50 > SMA200)
GET    /v1/market-data/event-calendar        ← EventCalendar for a session (published record or live=true)
GET    /v1/market-data/eligibility           ← EligibilityAssessment for a session (published or live=true)
GET    /v1/ops/freshness                     ← expected premarket records vs ET deadlines (OK/LATE/MISSING/...)
POST   /v1/ops/alerts/webhook                ← Alertmanager webhook v4; MONITORING_PRINCIPALS only (Watchdog → heartbeat)
POST   /v1/ops/alerts/worker                 ← worker alert (alt-backend app/alerting.py JSON); read scope + WORKER_ALERT_PRINCIPALS only
GET    /v1/ops/alerts                        ← stored alerts (?status=firing|resolved|all&severity=&since=&limit=) + monitoring heartbeat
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
POST   /v1/agent/runs                        ← admin; run one agent skill now ({"skill", "args"}) → 202 (429 over budget, 409 busy / gateway still running an earlier run, 422 bad environment)
GET    /v1/agent/status                      ← agent tier liveness: config, cached gateway probe, schedule, budget
GET    /v1/agent/findings                    ← agent findings (status/kind/window_days filters)
GET    /v1/agent/findings/{finding_id}
POST   /v1/agent/findings/{finding_id}/review ← admin (audited); verdict + note (+ actioned_ref)
GET    /v1/agent/findings/escalations        ← issue-filer/admin; eligible defects not yet filed (rendered title/body/labels)
POST   /v1/agent/findings/{finding_id}/issue-filed ← issue-filer/admin (audited); {issue_url, issue_number}, idempotent
POST   /v1/agent/findings/{finding_id}/issue-state ← issue-filer/admin (audited); {state, state_reason} → confirmed/rejected
GET    /v1/agent/value                       ← value report (?window_days=30) with plain assessment + autonomous `verdict`
PUT    /v1/experiments/catalog               ← runner principal; backtest parameter catalog (idempotent, versioned)
GET    /v1/experiments/catalog               ← latest catalog (catalog=null when none) + queue state
POST   /v1/experiments/claim                 ← runner; optional {"phases": [...]} (default primary+replication); due forward window, else oldest QUEUED of a listed phase → claim + phase/window, or 204
POST   /v1/experiments/{id}/runner-result    ← runner; per-arm metrics → server verdict, next status
POST   /v1/experiments/{id}/runner-failure   ← runner; back to QUEUED or FAILED by attempts
GET    /v1/experiments/promotions            ← PROMOTABLE / PR_OPENED with overrides, current values, results
POST   /v1/experiments/{id}/promotion-pr     ← promoter; PROMOTABLE → PR_OPENED
POST   /v1/experiments/{id}/promotion-status ← promoter; PR merged → MONITORING (promoted_at), closed → REJECTED
GET    /v1/experiments/reversals             ← REVERSAL_PROPOSED / REVERSAL_PR_OPENED: values to restore, forward results, marker
POST   /v1/experiments/{id}/reversal-pr      ← promoter; REVERSAL_PROPOSED → REVERSAL_PR_OPENED (revert PR, never merged by automation)
POST   /v1/experiments/{id}/reversal-status  ← promoter; revert PR merged → REVERTED, closed → MONITORING
POST   /v1/experiments/{id}/promotion        ← admin override (REJECTED only, audited)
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
`list_intelligence` (with `known_at` passthrough; `include_superseded`), `get_intelligence`, `list_snapshots`,
`get_snapshot`, `get_performance`, `get_execution_analytics`, `get_portfolio_analytics`
(analytics take a snapshot id — numbers come from stored data, never typed by the model),
`list_experiments` (status filter, verdicts, queue state), `get_experiment`, `get_experiment_catalog`, `get_market_data` (daily | regime-inputs | news |
sec-filings; news/filings items are tagged `after_session_date` relative to the run's session date because
the providers take no upper date bound), `calc`; write — `publish_session_debrief`, `publish_advisory_analysis`
(`checks` / `defects` for PIPELINE_AUDIT only; their record ids are added to `reviewed_record_ids`),
`publish_execution_analysis` (takes `analytics_evidence_id`; numbers copied server-side),
`create_experiment`, `publish_experiment_result`, `report_no_op` (legitimate "nothing to review" — accepted
only when the skill's list read for the run's date returned zero rows; for `strategy-optimization` only when the
ledger shows a full queue, no catalog, or a duplicate variant after reading the catalog, `list_experiments` and a
recent debrief/audit — duplicate no-ops capped by `EXPERIMENT_MAX_DUPLICATE_NO_OPS`/7 days). Publish tools take no scope
arguments that matter: skill, kind, session date, strategy and environment come from the run. No raw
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
carry `inputs: [{name, ref, path, value, from: ref|given|snapshot}]` (`value` = the resolved scalar for a
`ref` input, null for lists). `calc` evaluates an AST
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
`Idempotency-Key`. If the SSE stream drops without a terminal event the harness polls
`GET /v1/runs/{id}` until terminal or the wall-clock budget (`runtime.terminal_via=status_poll`).
**What `verified=true` means, exactly:** (a) the stream / status poll ended `completed` and Hermes
`GET /v1/runs/{id}` confirms `completed`; (b) the reviewed skill was delivered inline (or, fallback, a
`skill_view` naming it was observed); (c) the run published ≥ 1 record of its skill's expected kind
(`skill_outputs.py`; `outcome=published`) — or it reported a justified no-op and published nothing
(`outcome=no_op`, re-checked against the ledger); a run that published only unrelated records (e.g. just an
experiment) is unverified — except `strategy-optimization`, whose expected output includes one runnable (QUEUED)
experiment; (d) every produced record passes the REST checks again
(`run_grounding_problems`: grounding, evidence rendering, numbers, run scope; listed in
`runtime.grounding_problems`). Verified means attributable, grounded and of the expected kind — not that the
analysis is correct (human review of findings measures that). Otherwise `verified=false` with the reason.

**Triggers:** (1) post-close schedule — `AGENT_SCHEDULE` entries, each once per NYSE
trading day at/after its ET time, sequentially, deduplicated through `agent_runs` — an attempt that never
reached the agent (submit connect error / HTTP error, no harness run id), was orphaned by a restart, was
interrupted by a graceful shutdown (`shutdown: …`) or was forgotten by the gateway before producing any
record (`gateway lost run: …`) is retried with backoff (120 s, 300 s), at most 3 attempts per slot, never
after 20:00 ET; the session-debrief waits up to 20 min after its slot for the post-close import (below) and
gets its status in `args.inputs` — while it waits, later slots (regime-review, catalyst-review) may start;
(2) on demand —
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
Hermes v1.0.5 pinned by digest (`docker.io/nousresearch/hermes-agent@sha256:26b50375…588a`; the profile's
`_config_version: 59` matches it — bump both together) with the image's own ENTRYPOINT and `command:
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

### Experiment loop — agent proposes, deterministic code decides

Full description: `docs/concepts/experiment-loop.md`. The alt-backend runner publishes a parameter
catalog; the 16:40 `strategy-optimization` run (Hermes — the only judgment step) proposes at most one
variant (1–3 catalog overrides) grounded in cited evidence; alt-agi validates it, stamps an immutable
evaluation plan (primary = last 3 years of the data window, replication = earliest 3 years without overlap,
70/30 IS/OOS by NYSE trading days), dedupes identical variants and caps the queue. The runner claims (FIFO,
24 h expiry, 3 attempts), backtests baseline + variant, posts per-arm metrics; alt-agi computes the verdict
(IMPROVED / WORSE / NO_EFFECT / INCONCLUSIVE: ≥1000 trades/arm, ≥300 OOS, Δexpectancy ≥ +0.02R and > 0 IS
and OOS by mean daily difference, paired-by-day t-test p < 0.05 on per-day R differences — per-trade Welch
informational only; no multiple-testing correction, mitigated by replication + caps — drawdown ≤ 2pp worse,
Sharpe ≥ −0.05; engine_ref must be a clean 40-hex sha (provenance only) and engine_digest — sha256 of the
engine's result-affecting source files + uv.lock + data manifest — must be 64 hex, else provisional; replication
must match the primary's pinned engine_digest + baseline_digest else NOT_REPLICATED ("engine changed" /
"baseline changed"); engine_ref equality is not required). IMPROVED → automatic replication →
PROMOTABLE | NOT_REPLICATED. PROMOTABLE → the promoter opens an alt-backend PR (never merged by automation)
→ PR_OPENED → MONITORING (merged, v1.7 forward confirmation below) | REJECTED (closed). **Not Hermes, deterministic only:** verdicts,
replication scheduling, the PR content and the parameter-to-file mapping. Caveats: BAR_MODELED, SIP history
vs IEX live data, 2016–2023 window; with a small production expectancy many experiments end INCONCLUSIVE or
NO_EFFECT — expected. **Engine fidelity:** the catalog's `fidelity` (`matched|partial`, gaps; absent = partial)
is stamped into `evaluation_plan.fidelity` at claim; under `partial` the verdict is stored but the experiment
ends EVALUATED `provisional: true` (no replication, never PROMOTABLE) — an experiment can only reach PROMOTABLE
once the engine models the live entry rules (today it does not: stop-at-OR-boundary entries vs live
confirm-limit + 600 s retest, rs/range filters missing, dead zone backtest-only). A new `catalog_version`
re-stamps QUEUED experiments unless an overridden param disappeared or changed type/bounds/choices (or now
equals `current`); wording/fidelity changes never invalidate queued work. Dedupe identity = base preset +
overrides + baseline current values + overridden specs + data window + fidelity status (not the wording-
sensitive catalog_version). Value-report hook: `storage/experiments_eval.experiment_outcome_counts(db)`
(`provisional`, `provisional_improved` counted separately, never as value).
**Intra-bar ambiguity robustness (contract v1.5):** the runner posts `modes: {"conservative": {baseline,
variant}, "optimistic": {...}}` (each validated exactly like `arms` — sums, partition, both arms, plan-window
coverage → 422; top-level `arms` must equal `modes.conservative`). The verdict is computed per mode;
IMPROVED / WORSE / NO_EFFECT only when both modes agree, else INCONCLUSIVE ("ambiguity-sensitive");
replication uses the same rule. WORSE also requires the trade minimums (≥1000 per arm, ≥300 OOS; forward:
forward minimums). Optional catalog `required_corners`: results must post every listed corner (else 422). No `modes` → provisional ("ambiguity robustness unavailable"; never
replicated/promotable). Per-mode verdicts: `experiment_lifecycle.mode_verdicts` /
`replication_mode_verdicts` (migration 15; GET /v1/experiments, MCP list/get) and the result's
`mode_verdicts` / `mode_evaluations` / `mode_arms` / `mode_daily_digests`. `improved` / `promotable`
counts require robust, non-provisional verdicts; `ambiguity_sensitive` is counted separately.
**Bracketed fidelity + per-parameter gating (contract v1.6):** `modes` is keyed by opaque corner names
(v1.5 `conservative`/`optimistic`, or fidelity-bracket corners such as
`amb=conservative|fill=through|exit=stop_first`); 2–16 corners, each validated like `arms`; top-level `arms`
must equal `modes.conservative` if present, else one of the corners. IMPROVED / WORSE / NO_EFFECT only when
every corner agrees, else INCONCLUSIVE (`ambiguity-sensitive` for exactly the two v1.5 modes, otherwise
`fidelity-bracket-sensitive`; stored in `experiment_lifecycle.sensitivity`, counted as
`fidelity_bracket_sensitive`). Catalog `fidelity.gaps` are `{id, description, affects: [params] | "all"}` and
params carry `fidelity_ok` (legacy string gaps accepted → affects "all" under partial; a `fidelity_ok: true`
contradicted by a gap → 422; fidelity_ok is excluded from the catalog params digest). Provisional iff a gap
affects "all" or an overridden param is not fidelity_ok (`evaluation_plan.param_fidelity` stamped at claim);
otherwise eligible for replication / PROMOTABLE even under `status: partial`.
**Forward confirmation (contract v1.7):** a merged promotion PR → MONITORING (`promoted_at`; old / new values
captured). Every `EXPERIMENT_FORWARD_EVERY_DAYS` (20) trading days (`_CONFIRMED_EVERY_DAYS` 60 once confirmed)
`POST /v1/experiments/claim` hands out a FORWARD claim first — only to runners whose optional claim body
`{"phases": [...]}` lists `forward` (absent → `["primary", "replication"]`; only listed phases are handed out,
so incapable runners never burn forward attempts) — (`phase: "forward"`, window = trading days after
the ET date of `promoted_at` up to the last completed session, split like the plan; `baseline.overrides` = old
values, `variant.overrides` = new values; current catalog / engine; thresholds = the plan's with
`EXPERIMENT_FORWARD_MIN_TRADES` / `_MIN_OOS_TRADES`). Results `<id>-forward-<window end>`. Before
`EXPERIMENT_FORWARD_MIN_DAYS` (60) trading days, or provisional: informational. Then WORSE at every corner →
REVERSAL_PROPOSED; IMPROVED or NO_EFFECT with Δexpectancy ≥ 0 at every corner → FORWARD_CONFIRMED (still
monitored); otherwise MONITORING. `GET /v1/experiments/reversals` → the promoter opens a revert PR (marker
`alt-agi-experiment-revert: <id>`, never merged by automation) → `reversal-pr` → `reversal-status` merged →
REVERTED / closed → MONITORING. Forward failures / expiry keep the status; after max attempts the window is
skipped until the next cycle. Value: `forward_confirmed` (+1 value point, strongest evidence) and `reverted`
(−1) in `experiment_outcome_counts` / the value verdict.

### Autonomous pipeline vs agent — which runs when

| Mode | What runs | When |
|---|---|---|
| `PIPELINE_ENABLED=false` (default) | Nothing automatic | Shadow mode — gate always fails open |
| `PIPELINE_ENABLED=true` | Deterministic pipeline (decision of record) | Premarket regime 08:00–09:28 ET, chain at the 09:35 freeze |
| `AGENT_URL=<url>` set (mandatory in production) | + agent tier, off the order path | debrief 16:15, regime-review 16:20, catalyst-review 16:25, pipeline-audit 16:30 ET on trading days; on-demand via `POST /v1/agent/runs` |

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
catalyst-review@16:25,pipeline-audit@16:30,strategy-optimization@16:40` ET) on NYSE trading days (`market_calendar.py`). One active run at a
time; entries start in time order on the agent loop (every 60 s); every attempt is
persisted (`trigger=schedule`, `session_date`). A slot is done once an attempt is active or
finished in a way that is final (the agent worked on it, or it was skipped); only attempts
that never reached the agent, were orphaned / interrupted by shutdown, or lost by the gateway before
producing records are retried (bounded, see Triggers). Refused agent writes (422/403/409 from an MCP write
tool) are logged at INFO with the run id, endpoint and the truncated reason. SSE events
`agent_run_started` / `agent_run_finished` / `agent_run_skipped` carry `run_id`, `skill`, `environment`.
`GET /v1/agent/status` shows each slot's attempts, `slot` state, `deferred` reason and the
post-close import status.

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

**Post-close import (H1).** When `ALT_AGI_BACKEND_BASE_URL` is set, the agent loop imports the debrief's
inputs from alt-backend's export API (`agent_tier/post_close_import.py`): due at session close + 10 min
(16:10 ET; 13:10 on early-close days) on trading days, provenance-verified (`is_production_deployment`, fail
closed), only once the backend's `GET /sessions/current` shows this session with `phase=SESSION_COMPLETE`
(bounded retries: 8 attempts, 90 s apart), once per session and type (export snapshot ids embed observed_at,
so a type already stored for the backend `session_id` is not fetched again). The debrief receives
`args.inputs = {status: complete|pending|incomplete|not_configured, detail, snapshot_ids}` and must report
"no trades" (inputs complete, zero orders) differently from "inputs missing" (a limitation, never "no trades").

**Findings (migration 10, `agent_findings`).** Every agent AdvisoryAnalysis (incl.
SESSION_DEBRIEF) publish extracts its disagreements, hypotheses, PIPELINE_AUDIT defects (kind `defect`,
`details` = severity, record_ids, check, expected, observed, fix_area) and open questions into
findings (`run_id`, `intelligence_id`, `grounded_in`, `environment`, status `open`). Restatements are
deduplicated per (kind, strategy_id, skill) by a normalized-text hash (case, whitespace, punctuation and
ISO dates ignored — numbers kept) — a repeat increments `occurrences`, it does not count again. Open
questions cite no evidence (`details.ungrounded=true`) and are excluded from the headline value totals. `observation_flag` is
reserved (not auto-extracted). Findings are never purged.

**Review workflow.** `GET /v1/agent/findings?status=open` (read; `kind`, `window_days`),
then `POST /v1/agent/findings/{id}/review` (admin → admin audit log) with
`{"verdict": "confirmed|rejected|actioned|duplicate", "note": "...", "actioned_ref": "<commit|PR|experiment>"}`
(`actioned` requires `actioned_ref`). The agent's write principal can never review.

**Pipeline audit (`skills/pipeline-audit`, 16:30 ET).** Audits the session's deterministic records
(regime incl. the `-open` refresh, premarket scan, catalysts, ranking, event calendar, eligibility) against
independently fetched public data and publishes AdvisoryAnalysis `PIPELINE_AUDIT` (scope public when all
evidence is public): `checks[]` (`pass`|`defect`|`not_checked`; ≥ 1 performed check required, so a clean
audit lists what it verified) and `defects[]` (severity blocker|high|medium|low, record_ids, check,
expected, observed, fix_area). REST rule 7 adds: defects and performed checks need `grounded_in`; numbers in
defect statement/expected/observed and in check notes must be in the cited evidence; every judged record
must have a `get_intelligence`/`get_snapshot` read in this run cited by the item; their record ids must be
in `reviewed_record_ids`; checks/defects on any other kind → 422. No-op only when all six deterministic
skills' list reads for the date returned zero rows.

**Automatic escalation (no human in the loop).** Eligible = open `defect` finding, severity in
`AGENT_AUTO_ESCALATE_SEVERITIES`, from a verified run (first or latest occurrence), environment in
`AGENT_AUTO_ESCALATE_ENVIRONMENTS`, no issue recorded (one finding per dedupe key → never filed twice).
Hard caps (server-side in `GET /v1/agent/findings/escalations`, `select_escalations`): at most
`AGENT_MAX_ESCALATIONS_PER_DAY` (default 3) per ET day counting issues already recorded today, ordered
severity (blocker first) then age; at most one per (record_id, normalized check) per ET day — severity is
the agent's choice and a reworded defect is a new finding, so this bounds a grounded-but-wrong audit.
The filer files only the returned list (never more than `remaining_today`). State sync reads the issue at
the STORED `issue_url` (owner/repo/number parsed from it; mismatched number / repo → skipped) and sends
`issue_url` back; a different url than the recorded one → 409. All agent text in the issue (incl.
`check`, record/evidence ids) is neutralised (`@` → `@`+ZWSP, `<!--` escaped). The filer catches errors per
item, keeps going and exits non-zero if any item failed. `record_issue` / `apply_issue_state` are single
transactions.
alt-agi holds NO GitHub token: the host-side `scripts/file_agent_issues.py` (gh CLI) reads
`GET /v1/agent/findings/escalations`, finds an existing issue by the body marker
`<!-- alt-agi-finding: fnd_… -->` or creates one (labels `agent-finding`, `severity:<s>`), posts
`/issue-filed` (finding → `escalated`) and later syncs `/issue-state`: closed completed → `confirmed`,
not_planned / duplicate → `rejected`, reopened → `escalated`. Callbacks: `ISSUE_FILER_PRINCIPALS` or admin
(agents 403), policy scope write, written to `admin_audit_log` explicitly. Only defects are ever confirmed
automatically; opinions/hypotheses are informational.

**Value report.** `GET /v1/agent/value?window_days=30[&environment=]` (read; token environments honoured):
runs (scheduled / on-demand, completion and verified rates, `verified_published` vs `verified_no_op`),
tokens (total, per run, per verified run), headline findings = grounded disagreements/hypotheses of
VERIFIED runs by kind and status (`findings.excluded` counts unverified-run findings and open questions),
confirmed rate = (confirmed + actioned) / (reviewed − duplicate),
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
(finished without verified completion; a verified no-op is a success, an attempt awaiting its bounded retry
is not failed yet), AltAgiAgentGatewayDown (> 15 min, critical),
AltAgiAgentBudgetExhausted, AltAgiAgentFindingsUnreviewed (> 7 days, warning),
AltAgiAgentEscalationsNotFiled (eligible defect unfiled > 24 h — host filer down, warning),
AltAgiAgentNoValueYet (verdict NO_VALUE_YET for 1 d, info). Gauges: `altagi_agent_value_verdict{verdict}`,
`altagi_agent_confirmed_defects`, `altagi_agent_escalations_pending`,
`altagi_agent_escalations_oldest_pending_age_seconds`.

**Autonomous verdict** (`verdict` in `GET /v1/agent/value`, `value.py::value_verdict`): window from
`AGENT_VALUE_START_DATE` or the first verified scheduled run; per skill + overall runs / verified / no-op /
failed / tokens, findings by kind and defect severity, defects open/escalated/confirmed/rejected
(confirmed/rejected ONLY from the auto-filed issue's closure; admin review verdicts never count and are
reported as `admin_reviewed`), informational count, experiments by status with `experiments_evaluated` /
`experiments_improved` = null until `storage/experiments_eval.experiment_outcome_counts(db)` exists (hook
`experiment_outcomes` imports it tolerantly — lit up by PR #8's experiment loop), tokens per confirmed defect,
median hours to settle. `COLLECTING` (< `AGENT_VALUE_MIN_DAYS` trading days or no verified scheduled run) →
`VALUE_SHOWN` (confirmed defects + improved experiments ≥ `AGENT_VALUE_MIN_CONFIRMED` and verified rate
≥ 0.8) | `NO_VALUE_YET` (recommendation "consider ALT_AGI_AGENT_REQUIRED=false"; config never changed).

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
- Assesses the union of every COMPLETE same-session scan's symbols (early + late), so a late
  re-scan landing after the worker's freeze leaves no early-scan symbol unassessed.
- Regular session (09:30 → close, early-close aware): halt status re-checked every 5 min;
  the record is superseded (`eligibility-{date}-r<ts>`) only when a symbol's `halt_status` changes;
  new halts publish at once, lifts only after 2 consecutive re-checks (debounced).

**Worker adoption (not yet done — alt-backend unchanged):** read both at the ~09:25
freeze; log `eligible=false` symbols and `high_importance_in_session` /
`affects_session_open` alongside the decision attribution. A missing or stale record
must fail open (trade baseline), exactly like the other intelligence types.

**Freshness:** `GET /v1/ops/freshness?session_date=` reports each expected premarket
record (regime 08:55, event calendar 09:00, scan + late re-scan 09:28, eligibility 09:28,
ranking ≤5 min after each CANDIDATES snapshot, `ranking_session` any deterministic ranking by 09:45) as OK | LATE | DEGRADED | MISSING |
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
# 1293 passed: 663 unit, 114 contract, 462 integration, 42 workflows, 12 eval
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

Hermes uses `docker.io/nousresearch/hermes-agent@sha256:26b503759c276c8cfee55026e47d3153226f9c82ee6d5eec9c6be4ec4e79588a` (v1.0.5) — no custom build.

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
