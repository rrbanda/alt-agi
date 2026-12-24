# AGENTS.md — Altoguarda Intelligence Engine

> Read this file before making any changes to alt-agi.
> It describes the system accurately enough for a coding agent to regenerate it from scratch.
> Every list below was checked against the code at the commit that last touched this file
> (endpoints from the FastAPI OpenAPI spec + `api/auth.py::required_scope`, config from
> `Settings.model_fields`, migrations from `MIGRATIONS`, tools from `TOOL_NAMES`). When you change
> code that one of these lists mirrors, update the list in the same PR.

---

## Process before code (read first — `specs/README.md`)

**No feature code without an approved spec.** Before editing:
1. Run `/triage` to get the tier and the branch.
2. A feature needs an approved spec (`/spec` drafts it; the owner approves with a signed commit).
3. Build only what the spec declares, on `spec/NNNN-slug`, `fix/<issue>-slug` or `chore/slug`.
4. Ideas outside the spec go to an issue, never into the diff.
5. Before the PR, run `/review-vs-spec` in a fresh session.

### Surface freeze (spec 0021, 2026-12-24)

No new HTTP endpoint, MCP tool, skill or office role is accepted until **about 20 trading sessions are
on record and one existing surface has real use** (a second user, or regular owner use of pots, the
copilot, proposals or the Strategy Lab). The 2026-12-24 audit found about 130 endpoints, 47 tools and 28
skills built on 3–4 sessions of evidence. Still allowed: fixes, measurement (value, baselines,
evidence), deletions, and specs that only change existing surfaces. A spec that adds surface states
how the freeze condition is met, with the record that shows it.

`scripts/scope_gate.py` enforces this in the git hooks, the CI `scope-gate` check and the Claude Code
hook. Never bypass it (`--no-verify`), and never edit a spec's `status`.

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
  `hermes-agent` v1.0.5, pinned by digest, API server on :8642). Hermes owns when it runs: cron jobs
  (premarket-check ~08:50 ET; after the close session-debrief, regime-review, catalyst-review,
  pipeline-audit, strategy-optimization), webhook-triggered alert-investigation, and on-demand skills. Its outputs are advisory (`AdvisoryAnalysis`, `ExecutionAnalysis`,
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
│                      # providers, pipeline, agent, experiments); secrets are SecretStr; roles.py is
│                      # the single principal → role registry (role lists, confinement, startup conflicts)
├── cli.py             # `alt-agi` click CLI: serve, health, skills, fixture-import, db-restore, hermes-cron-sync,
│                      # export-skills, export-hermes-config
├── client.py          # IntelligenceClient — Python HTTP client used by the CLI
├── runtime.py         # AppRuntime — per-process mutable state as typed slots (get_runtime().slot(Cls));
│                      # modules use accessors (runner.state(), service.state(), events.bus(), ...), no globals
├── scheduler/         # ONE asyncio loop for every background job: core.py (Interval / DailyAtET triggers,
│                      # Retry, groups, idempotency keys, one run in flight per job), jobs.py (the job table:
│                      # backup, purge, ops.freshness_monitor, profile.pre_open_checks, profile.checks,
│                      # pipeline.poll, agent group)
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
│   ├── news.py           # symbol news: Marketaux, else the Yahoo headline RSS fallback (relevance-filtered, bounded)
│   ├── briefing.py       # GET /v1/briefing: owner decisions (deadline, safe default), deliverables, info per role
│   ├── deliverables.py   # roles.yaml deadlines × agent runs → on time / late / missed / pending (spec 0003)
│   ├── scorecards.py     # per-role scorecards: deliverables, verified rate, auto-confirmed defects, verdicts, tokens
│   ├── risk.py, quarantine.py, db_admin.py, ops_alerts.py
│   ├── signals.py        # discovery signals: capability-gap ledger writes, GET /v1/product/signals, signal counts
│   ├── proposals.py      # PRODUCT_PROPOSAL ledger: grounding, dedupe, owner decision, release, outcome verdict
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
│   ├── briefing.py       # GET /v1/briefing, GET /v1/agent/roles/scorecard; office schedule from roles.yaml
│   ├── signals.py        # GET /v1/product/signals, /v1/product/proposals[/{id}], POST …/{decision,release}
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
│   ├── usage.py          # today's token usage for /v1/agent/status (no budget; limits constant)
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
│   ├── harness_runs.py   # runs Hermes starts (cron / webhook): begin_run / end_run admission, verification, timeout
│   ├── tool_failures.py  # tool-failure telemetry (failed MCP calls of active runs, normalised error_class)
│   ├── value.py          # GET /v1/agent/value report + autonomous verdict + agent gauges
│   ├── roles.py          # the agent office's role registry (agent-profiles/hermes/roles.yaml): validation
│   │                     # (every skill / job in exactly one role), one Hermes profile + SOUL.md per role
│   └── gateway.py        # cached GET {AGENT_URL}/v1/models probe
├── mcp_server/
│   ├── server.py         # facade: MCPServer instance (MCP SDK 2.x, protocol 2026-07-28 + legacy handshake) + TOOL_NAMES; tools in read_tools.py / research_tools.py / write_tools.py
│   ├── core.py           # MCPServer instance (AltAgiMCP: failed calls → tool-failure ledger), in-process REST, refusal → tool error
│   ├── models.py         # typed tool inputs / outputs (schemas frozen by tests/golden)
│   ├── read_tools.py     # read tools — thin wrappers delegating to agent_tier read_*
│   ├── research_tools.py # read tools — value checks, calc, experiments, market data
│   ├── write_tools.py    # write tools — build agent_tier.publishing request objects
│   └── asgi.py           # /mcp: bearer auth + rate limit in front of the stateless streamable-HTTP transport
├── adapters/             # agent_harness (Hermes /v1/runs + SSE), backend (alt-backend export API), econ_calendar
│                         # (Fed/BLS/BEA/Census), nasdaq_public (earnings, splits, halts RSS), yahoo_finance,
│                         # yahoo_events, sec_edgar, marketaux, yahoo_news (headline RSS fallback), tickertrace, tradingview_screener (vendored),
│                         # polymarket (log-only odds), public_http (fetch + TTL cache),
│                         # data_errors (typed provider errors), fixture
├── analytics/            # pure deterministic math: technical, market, performance, portfolio, execution, ranking,
│                         # profile_outcome (gross P&L of a profile decision from stored fills),
│                         # profile_check + profile_rules_{trading,portfolio} + profile_ideas + profile_facts
│                         #   (the deterministic persona check: rules vs book, ideas and public facts),
│                         # research, risk (position sizing, halt signals), experiment_eval (verdicts, paired t-test),
│                         # proof_card (experiment proof card: readiness, digest, PR-body markdown)
│                         # intel_gate_value (does the intelligence gate help? verdict + seeded bootstrap)
│                         # catalyst_classify (keyword / 8-K item catalyst classifier; no LLM)
├── contracts/
│   ├── core.py           # Pydantic v2 models (see "Models")
│   ├── book.py           # EquityBook: positions, cash, and fills already reported; no order
│   ├── journal.py        # ProfileIdea, ProfileDecision and ProfileOutcomeLink; P&L is not a client field
│   ├── profile.py        # PersonaProfile (typed rules), templates, ALT-ORB-01 (the only builtin / gate)
│   ├── profile_check.py  # ProfileCheck: per-rule ok | attention | breach | unknown, values, sources, gaps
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
│   │                         # experiments / purge / quarantine repos, freshness, agent_value,
│   │                         # agent_records, account_evidence (query objects for agent_tier / analytics / ops),
│   │                         # signals (capability gaps, signal occurrences, product proposals)
│   ├── duckdb_repositories.py # re-export facade over repos/ (existing imports keep working)
│   ├── digests.py            # canonical SHA-256 content digests (idempotency / conflict detection)
│   ├── ops_store.py          # kill-switch state + append-only risk_halt_events / admin_audit_log
│   ├── agent_runs.py         # agent_runs ledger
│   ├── evidence_ledger.py    # agent_evidence (per-run evidence ledger)
│   ├── agent_findings.py     # agent_findings + agent_finding_issues
│   ├── agent_learning.py     # agent_tool_failures (migration 19; its lesson tables are historical)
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
    ├── agent_bridge.py   # newly firing alerts → signed Hermes webhook (event-triggered agent investigation)
    ├── hermes_cron.py    # cron-jobs.yaml → Hermes /api/jobs (hermes-cron-sync [--roles]: jobs by role profile,
    │                     #   one altagi-pot-<strategy_id> job per advisory pot), export-skills, export-hermes-config
    ├── purge.py          # retention purge (manual + daily scheduled)
    ├── issue_filer.py    # HOST-side GitHub issue filer (stdlib + gh; `file-agent-issues`, exported by `export-issue-filer`)
    └── artifacts.py      # image-shipped ops artifacts alt-infra exports: alert rules, issue filer

contracts/v1/              # 25 exported JSON Schemas + index.json (SHA-256 per schema); contracts/agent-harness-api.yaml
contracts/deploy-contract.json  # what the image needs from / offers to a deployment (env, metrics, MCP tools,
                           # export commands, health); scripts/gen_deploy_contract.py; alt-infra validates against it
skills/                    # 10 agent skills (SKILL.md, MCP tools only) + _shared/context.md (see "Agent skills")
agent-profiles/hermes/altagi/config.yaml  # Hermes profile: MCP connection, disabled toolsets, no skill discovery
agent-profiles/hermes/roles.yaml  # the agent office: one role per profile (docs/concepts/agent-office.md)
alt_agi/engineer/          # Pi engineer runner (stdlib only): GitHub allowlist client, git, Pi, tasks, scheduler, token mint
engineer/                  # Pi pin (package.json + lock), prompts/, schedule.toml, git configs (image ghcr.io/rrbanda/alt-agi-engineer)
Containerfile.engineer     # the engineer image; contracts/engineer-deploy-contract.json is its deploy contract
scripts/gen_docs.py           # regenerates the GENERATED sections of this file (CI: tests/contract/test_docs_generated.py)
scripts/quality_gate.py       # ratchet gates + hard caps for new code (docs/engineering/quality.md)
deploy/alerts/alt-agi.rules.yml  # Prometheus alert rules (shipped in the image; `export-alert-rules`)
docs/                      # mkdocs site (concepts, guides, reference); deployment docs live in rrbanda/alt-infra
vendor/                    # vendored tradingview-screener (on pytest's pythonpath)
tests/{unit,contract,integration,workflows,golden}# default suite (in-memory DuckDB, fake Hermes in tests/fakes)
tests/agent/               # needs a live Hermes gateway; not in the default run
```

---

## Configuration — every `Settings` field with its default

All variables use the `ALT_AGI_` prefix (environment or `.env`). Booleans accept `true/false`.

<!-- BEGIN GENERATED: config -->
<!-- generated by scripts/gen_docs.py from the code — do not edit by hand -->
129 settings (`alt_agi/config/<section>.py`; each field's comment there is its description, `docs/reference/configuration.md` has the narrative). Retired, accepted and ignored (startup logs a note): `ALT_AGI_AGENT_DAILY_TOKEN_BUDGET`, `ALT_AGI_AGENT_MAX_TOKENS_PER_RUN`, `ALT_AGI_EXTRACTOR_ENABLED`, `ALT_AGI_EXTRACTOR_PROVIDER`, `ALT_AGI_EXTRACTOR_URL`, `ALT_AGI_EXTRACTOR_API_KEY`, `ALT_AGI_EXTRACTOR_MODEL`, `ALT_AGI_EXTRACTOR_TIMEOUT`, `ALT_AGI_EXTRACTOR_RESPONSE_FORMAT`, `ALT_AGI_EXTRACTOR_SEED`, `ALT_AGI_EXTRACTOR_MAX_TOKENS`, `ALT_AGI_EXTRACTOR_BUDGET_SECONDS`, `ALT_AGI_EXTRACTOR_MAX_CONCURRENCY`, `ALT_AGI_EXTRACTOR_PIPELINE_TASKS`, `ALT_AGI_EXTRACTOR_CACHE_TTL_SECONDS`, `ALT_AGI_PIPELINE_NEMOTRON_URL`, `ALT_AGI_PIPELINE_NEMOTRON_CONFIDENCE_THRESHOLD`.

| Variable | Type | Default | Section |
|---|---|---|---|
| `ALT_AGI_ENVIRONMENT` | str | `development` | server |
| `ALT_AGI_HOST` | str | `0.0.0.0` | server |
| `ALT_AGI_PORT` | int | `8090` | server |
| `ALT_AGI_API_URL` | str | `http://localhost:8090` | server |
| `ALT_AGI_HTTP_TIMEOUT_SECONDS` | float | `15.0` | server |
| `ALT_AGI_LOG_LEVEL` | str | `INFO` | server |
| `ALT_AGI_METRICS_PUBLIC` | bool | `false` | server |
| `ALT_AGI_DOCS_ENABLED` | bool | `true` | server |
| `ALT_AGI_RATE_LIMIT_ENABLED` | bool | `true` | server |
| `ALT_AGI_RATE_LIMIT_MARKET_DATA` | str | `300/minute` | server |
| `ALT_AGI_RATE_LIMIT_HEAVY_ANALYTICS` | str | `60/minute` | server |
| `ALT_AGI_RATE_LIMIT_MCP` | str | `300/minute` | server |
| `ALT_AGI_RATE_LIMIT_OPS_ALERTS` | str | `300/minute` | server |
| `ALT_AGI_RATE_LIMIT_COPILOT` | str | `10/hour` | server |
| `ALT_AGI_MAX_REQUEST_BODY_BYTES` | int | `2097152` | server |
| `ALT_AGI_MAX_LARGE_REQUEST_BODY_BYTES` | int | `33554432` | server |
| `ALT_AGI_CORS_ORIGINS` | str | `""` | server |
| `ALT_AGI_API_TOKEN` | SecretStr | `""` (secret) | auth |
| `ALT_AGI_API_TOKENS` | SecretStr | `""` (secret) | auth |
| `ALT_AGI_PIPELINE_API_TOKEN` | SecretStr | `""` (secret) | auth |
| `ALT_AGI_DETERMINISTIC_PRODUCERS` | str | `pipeline,legacy-api-token,anonymous-test` | auth |
| `ALT_AGI_AGENT_PRINCIPALS` | str | `hermes,hermes-public,hermes-chat` | auth |
| `ALT_AGI_COPILOT_PRINCIPALS` | str | `alt-ui` | auth |
| `ALT_AGI_ISSUE_FILER_PRINCIPALS` | str | `issue-filer` | auth |
| `ALT_AGI_EXPERIMENT_RUNNER_PRINCIPALS` | str | `experiment-runner` | auth |
| `ALT_AGI_EXPERIMENT_PROMOTER_PRINCIPALS` | str | `experiment-promoter` | auth |
| `ALT_AGI_MONITORING_PRINCIPALS` | str | `monitoring` | auth |
| `ALT_AGI_RUN_READER_PRINCIPALS` | str | `altinfra-bridge` | auth |
| `ALT_AGI_CHIEF_PRINCIPALS` | str | `chief` | auth |
| `ALT_AGI_CHAT_READER_PRINCIPALS` | str | `chief-chat,product-chat` | auth |
| `ALT_AGI_HOLMESGPT_PRINCIPALS` | str | `holmesgpt` | auth |
| `ALT_AGI_WORKER_ALERT_PRINCIPALS` | str | `orb-worker` | auth |
| `ALT_AGI_CANDIDATE_SNAPSHOT_PRODUCERS` | str | `pipeline` | auth |
| `ALT_AGI_TRADE_SNAPSHOT_PRODUCERS` | str | `orb-worker` | auth |
| `ALT_AGI_OWNER_PERSON_ID` | str | `""` | auth |
| `ALT_AGI_OWNER_DISPLAY_NAME` | str | `""` | auth |
| `ALT_AGI_OWNER_PRINCIPALS` | str | `alt-ui,hermes-chat` | auth |
| `ALT_AGI_OWNER_STRATEGIES` | str | `""` | auth |
| `ALT_AGI_OWNER_MATTERMOST_USER_IDS` | str | `""` | auth |
| `ALT_AGI_DB_PATH` | str | `/data/intelligence.duckdb` | storage |
| `ALT_AGI_BACKUP_DIR` | str | `/data/backups` | storage |
| `ALT_AGI_BACKUP_RETENTION_COUNT` | int | `7` | storage |
| `ALT_AGI_BACKUP_SCHEDULE_ENABLED` | bool | `true` | storage |
| `ALT_AGI_BACKUP_SCHEDULE_TIME_ET` | str | `16:30` | storage |
| `ALT_AGI_PURGE_SCHEDULE_ENABLED` | bool | `true` | storage |
| `ALT_AGI_PURGE_SCHEDULE_TIME_ET` | str | `16:45` | storage |
| `ALT_AGI_DB_VOLUME_SIZE_BYTES` | int | `0` | storage |
| `ALT_AGI_INTEL_RETENTION_DAYS` | int | `90` | storage |
| `ALT_AGI_SNAPSHOT_RETENTION_DAYS` | int | `90` | storage |
| `ALT_AGI_FIXTURE_RETENTION_DAYS` | int | `7` | storage |
| `ALT_AGI_AGENT_AUDIT_RETENTION_DAYS` | int | `90` | storage |
| `ALT_AGI_DB_ALERT_ROW_THRESHOLD` | int | `100000` | storage |
| `ALT_AGI_ALERT_EVENT_RETENTION_DAYS` | int | `30` | ops |
| `ALT_AGI_ALERT_RESOLVED_RETENTION_DAYS` | int | `30` | ops |
| `ALT_AGI_WORKER_ALERT_TTL_MINUTES` | int | `60` | ops |
| `ALT_AGI_INFRA_WORKER_ALERT_PRINCIPALS` | str | `db-maintenance` | ops |
| `ALT_AGI_MONITORING_HEARTBEAT_STALE_SECONDS` | int | `600` | ops |
| `ALT_AGI_ALERTMANAGER_REPEAT_INTERVAL_SECONDS` | int | `14400` | ops |
| `ALT_AGI_BACKEND_BASE_URL` | str | `""` | providers |
| `ALT_AGI_BACKEND_READ_TOKEN` | SecretStr | `""` (secret) | providers |
| `ALT_AGI_MARKETAUX_API_TOKEN` / `MARKETAUX_API_TOKEN` | SecretStr | `""` (secret) | providers |
| `ALT_AGI_SEC_EDGAR_USER_AGENT` / `SEC_EDGAR_USER_AGENT` | str | `""` | providers |
| `ALT_AGI_BLS_USER_AGENT` | str | `""` | providers |
| `ALT_AGI_POLYMARKET_MARKETS` | str | `""` | providers |
| `ALT_AGI_YAHOO_TIMEOUT_SECONDS` | float | `10.0` | providers |
| `ALT_AGI_NEWS_FALLBACK_ENABLED` | bool | `true` | providers |
| `ALT_AGI_CATALYST_VETO_SYMBOL_BUDGET` | int | `300` | providers |
| `ALT_AGI_CATALYST_VETO_BUDGET_WINDOW_SECONDS` | int | `60` | providers |
| `ALT_AGI_PIPELINE_ENABLED` | bool | `false` | pipeline |
| `ALT_AGI_PIPELINE_POLL_INTERVAL_SECONDS` | int | `30` | pipeline |
| `ALT_AGI_PIPELINE_MAX_RUNTIME_SECONDS` | int | `90` | pipeline |
| `ALT_AGI_PIPELINE_INSTALLATION_ID` | str | `pipeline-runner-01` | pipeline |
| `ALT_AGI_PIPELINE_EXECUTOR_WORKERS` | int | `4` | pipeline |
| `ALT_AGI_PIPELINE_TRANSPORT` | typing.Literal['http', 'inprocess', 'both'] | `http` | pipeline |
| `ALT_AGI_PIPELINE_ENVIRONMENTS` | str | `paper` | pipeline |
| `ALT_AGI_AGENT_REQUIRED` | bool \| None | unset | agent |
| `ALT_AGI_AGENT_URL` | str | `""` | agent |
| `ALT_AGI_AGENT_API_KEY` | SecretStr | `""` (secret) | agent |
| `ALT_AGI_AGENT_MODEL` | str | `""` | agent |
| `ALT_AGI_AGENT_RUNS_PATH` | str | `/v1/runs` | agent |
| `ALT_AGI_AGENT_RUN_TIMEOUT_SECONDS` | float | `900.0` | agent |
| `ALT_AGI_AGENT_SCHEDULE` | str | `session-debrief@16:15,regime-review@16:20,catalyst-review@16:25,pipeline-audit@16:30,strategy-optimization@16:40` | agent |
| `ALT_AGI_AGENT_SCHEDULE_STRATEGY_ID` / `ALT_AGI_AGENT_DEBRIEF_STRATEGY_ID` | str | `ALT-ORB-01` | agent |
| `ALT_AGI_AGENT_SCHEDULE_ENVIRONMENT` / `ALT_AGI_AGENT_DEBRIEF_ENVIRONMENT` | str | `paper` | agent |
| `ALT_AGI_AGENT_POLL_INTERVAL_SECONDS` | int | `60` | agent |
| `ALT_AGI_AGENT_GATEWAY_PROBE_TTL_SECONDS` | int | `60` | agent |
| `ALT_AGI_AGENT_GATEWAY_PROBE_TIMEOUT_SECONDS` | float | `5.0` | agent |
| `ALT_AGI_EVIDENCE_MAX_PAYLOAD_BYTES` | int | `262144` | agent |
| `ALT_AGI_EVIDENCE_MAX_ENTRIES_PER_RUN` | int | `2000` | agent |
| `ALT_AGI_EVIDENCE_MAX_RUN_PAYLOAD_BYTES` | int | `10000000` | agent |
| `ALT_AGI_AGENT_AUTO_ESCALATE_SEVERITIES` | str | `blocker,high` | agent |
| `ALT_AGI_AGENT_AUTO_ESCALATE_ENVIRONMENTS` | str | `public` | agent |
| `ALT_AGI_AGENT_MAX_ESCALATIONS_PER_DAY` | int | `3` | agent |
| `ALT_AGI_AGENT_VALUE_START_DATE` | str | `""` | agent |
| `ALT_AGI_AGENT_VALUE_MIN_DAYS` | int | `28` | agent |
| `ALT_AGI_AGENT_VALUE_MIN_CONFIRMED` | int | `3` | agent |
| `ALT_AGI_MCP_ENABLED` | bool \| None | unset | agent |
| `ALT_AGI_COPILOT_MAX_TEXT_CHARS` | int | `2000` | agent |
| `ALT_AGI_COPILOT_RUN_TIMEOUT_SECONDS` | float | `600.0` | agent |
| `ALT_AGI_COPILOT_MAX_PROPOSALS` | int | `3` | agent |
| `ALT_AGI_COPILOT_BLACKOUT_ET` | str | `16:00-17:30` | agent |
| `ALT_AGI_AGENT_WEBHOOK_URL` | str | `""` | agent |
| `ALT_AGI_AGENT_MEMORY_ENABLED` | bool | `true` | agent |
| `ALT_AGI_AGENT_PUBLIC_PRINCIPALS` | str | `hermes-public` | agent |
| `ALT_AGI_AGENT_CHAT_PRINCIPALS` | str | `hermes-chat` | agent |
| `ALT_AGI_AGENT_WEBHOOK_SECRET` | SecretStr | `""` (secret) | agent |
| `ALT_AGI_AGENT_ALERT_INVESTIGATION_SEVERITIES` | str | `critical` | agent |
| `ALT_AGI_AGENT_ALERT_INVESTIGATIONS_PER_DAY` | int | `3` | agent |
| `ALT_AGI_EXPERIMENT_WINDOW_YEARS` | int | `3` | experiments |
| `ALT_AGI_EXPERIMENT_SPLIT_FRACTION` | float | `0.7` | experiments |
| `ALT_AGI_EXPERIMENT_MIN_REPLICATION_DAYS` | int | `250` | experiments |
| `ALT_AGI_EXPERIMENT_MIN_TRADES` | int | `1000` | experiments |
| `ALT_AGI_EXPERIMENT_MIN_OOS_TRADES` | int | `300` | experiments |
| `ALT_AGI_EXPERIMENT_MIN_DELTA_R` | float | `0.02` | experiments |
| `ALT_AGI_EXPERIMENT_MAX_P` | float | `0.05` | experiments |
| `ALT_AGI_EXPERIMENT_TRIAL_CORRECTION` | typing.Literal['bonferroni', 'none'] | `bonferroni` | experiments |
| `ALT_AGI_EXPERIMENT_MAX_DD_WORSENING` | float | `0.02` | experiments |
| `ALT_AGI_EXPERIMENT_SHARPE_TOLERANCE` | float | `0.05` | experiments |
| `ALT_AGI_EXPERIMENT_CLAIM_TTL_HOURS` | float | `24.0` | experiments |
| `ALT_AGI_EXPERIMENT_MAX_ATTEMPTS` | int | `3` | experiments |
| `ALT_AGI_EXPERIMENT_MAX_QUEUED` | int | `3` | experiments |
| `ALT_AGI_EXPERIMENT_MAX_PER_RUN` | int | `1` | experiments |
| `ALT_AGI_EXPERIMENT_MAX_DUPLICATE_NO_OPS` | int | `2` | experiments |
| `ALT_AGI_EXPERIMENT_DUPLICATE_NO_OP_WINDOW_DAYS` | int | `7` | experiments |
| `ALT_AGI_EXPERIMENT_FORWARD_EVERY_DAYS` | int | `20` | experiments |
| `ALT_AGI_EXPERIMENT_FORWARD_CONFIRMED_EVERY_DAYS` | int | `60` | experiments |
| `ALT_AGI_EXPERIMENT_FORWARD_MIN_DAYS` | int | `60` | experiments |
| `ALT_AGI_EXPERIMENT_FORWARD_MIN_TRADES` | int | `200` | experiments |
| `ALT_AGI_EXPERIMENT_FORWARD_MIN_OOS_TRADES` | int | `50` | experiments |
<!-- END GENERATED: config -->

**Startup refusals in `production`** (`main.py::_validate_startup_config`): no token; a known
default/placeholder token (`KNOWN_DEFAULT_TOKENS`); CORS `*`; `PIPELINE_ENABLED=true` with a pipeline
token that does not authenticate to a write-scoped `DETERMINISTIC_PRODUCERS` principal; role principals
(runner, promoter, issue filer, monitoring) overlapping agent principals / deterministic producers /
CANDIDATES producers, or not holding exactly `["write"]` (`["read"]` for run-reader and holmesgpt);
`COPILOT_PRINCIPALS` overlapping agent / role principals or deterministic producers; worker-alert
principals that are agent or role principals; `CHIEF_PRINCIPALS` overlapping agent / role / copilot /
worker principals or producers, not holding exactly `["read"]`, or whose token's `environments` do not
hold exactly one account environment (plus optionally `public`); `CHAT_READER_PRINCIPALS` that are agent,
chief, role, copilot or worker principals or producers, or whose token breaks chief's token rule; and, while `agent_required`: missing `AGENT_URL`, missing or placeholder `AGENT_API_KEY`, MCP
disabled, empty/invalid `AGENT_SCHEDULE`, no write-scoped agent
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
  `WORKER_ALERT_PRINCIPALS` name — 403 `PRINCIPAL_NOT_ALLOWED` otherwise), and
  `PUT /v1/profiles/{id}/channel` (read at the policy layer; the endpoint requires a
  `RUN_READER_PRINCIPALS` name — the alt-infra bridge — 403 `PRINCIPAL_NOT_ALLOWED` otherwise, admins included).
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
  ExperimentSpecification, ExperimentResult), never `POST /v1/snapshots`
  (403 `AGENT_WRITE_FORBIDDEN`), and must be grounded in the run's evidence ledger (below). A non-agent
  principal may not cite an agent run id (`agr_…` or the active run) as producer_run_id (422), except a
  chief principal its own office run. In production only agent, chief, chat reader and holmesgpt
  principals may connect to `/mcp` (holmesgpt: `get_ops_status` and `get_briefing` as sre only, a server-side
  per-principal tool allow-list in `mcp_server/core.py`).
- **Role principals** — `EXPERIMENT_RUNNER_PRINCIPALS` (alt-backend backtest runner),
  `EXPERIMENT_PROMOTER_PRINCIPALS` (host-side PR promoter), `ISSUE_FILER_PRINCIPALS` (host-side
  `alt_agi/ops/issue_filer.py`, exported with `export-issue-filer`), `MONITORING_PRINCIPALS` (Alertmanager / Prometheus) — are confined to `ROLE_ALLOWLISTS` whatever their scopes; anything
  else → 403 `ROLE_PRINCIPAL_FORBIDDEN`:
  - `experiment-runner`: `PUT /v1/experiments/catalog`, `POST /v1/experiments/claim`,
    `POST /v1/experiments/{id}/runner-result|runner-failure`, `GET /v1/experiments[/...]`
  - `experiment-promoter`: `GET /v1/experiments/{promotions|reversals|<id>|<id>/proof}`,
    `POST /v1/experiments/{id}/{promotion-pr|promotion-status|reversal-pr|reversal-status}`
  - `issue-filer`: `GET /v1/agent/findings[/escalations|/<id>]`,
    `POST /v1/agent/findings/{id}/{issue-filed|issue-state}`
  - `monitoring`: `POST /v1/ops/alerts/webhook`, `GET /metrics`
  - `run-reader` (alt-infra's bridge, read scope): the run ledger, single records, pot channels, `GET /v1/briefing`
  - `holmesgpt` (alt-infra's HolmesGPT, read scope, spec 0003): `GET /v1/session/today`, `/v1/ops/freshness`,
    `/v1/ops/alerts`, `/v1/pipeline/status`, `/v1/agent/status`, `GET /v1/briefing` as `role=sre` only
- **Read-only principal `chief`** (`CHIEF_PRINCIPALS`, specs 0003 / 0009), its own class: reads every GET
  route (environment rules apply) and the pure analytics POSTs; any other request → 403
  `READ_ONLY_PRINCIPAL` whatever its scopes (`api/auth.py::enforce_read_only`) — except exactly
  `POST /v1/intelligence` while it holds the office run it began (`office_write_allowed`; provenance
  rules 1–7, grounding and run scope as for agents; no findings, no escalation). Token exactly
  `["read"]` plus `environments` with exactly one account environment (`paper` | `live`, optionally
  `public`); never an agent / role / copilot / worker principal or producer (production refuses). Not
  an agent principal: its reads enter only its own office run's ledger (`docs/concepts/briefing.md`).
- **Chat readers** (`CHAT_READER_PRINCIPALS`, default `chief-chat,product-chat`, spec 0011): @chief's and
  @product's read-only Mattermost chat (`chat: read` in roles.yaml), their own class. Read-only like chief
  (`enforce_read_only`, 403 `READ_ONLY_PRINCIPAL`) with no office write; they never hold or resolve to a
  run, so their MCP reads enter no ledger, their failed calls write no tool-failure row, and `calc` refs,
  `begin_run` / `end_run` / `report_no_op` / `report_capability_gap` and every write tool are refused.
  Token exactly `["read"]` plus one account environment (chief's rule); never an agent / chief / role /
  copilot / worker principal or producer (production refuses). May be an `OWNER_PRINCIPALS` login
  (`chief-chat` then reads the owner's pots); production `/mcp` admits them.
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

**Role registry** (`config/roles.py`; one comma-list setting per role):

<!-- BEGIN GENERATED: roles -->
<!-- generated by scripts/gen_docs.py from the code — do not edit by hand -->
| Role | Setting | Default | Notes |
|---|---|---|---|
| `deterministic-producer` | `ALT_AGI_DETERMINISTIC_PRODUCERS` | `pipeline,legacy-api-token,anonymous-test` |  |
| `agent` | `ALT_AGI_AGENT_PRINCIPALS` | `hermes,hermes-public,hermes-chat` |  |
| `copilot` | `ALT_AGI_COPILOT_PRINCIPALS` | `alt-ui` |  |
| `worker-alert` | `ALT_AGI_WORKER_ALERT_PRINCIPALS` | `orb-worker` |  |
| `trade-snapshot-producer` | `ALT_AGI_TRADE_SNAPSHOT_PRODUCERS` | `orb-worker` | evidence trust (test / legacy principals only when auth is off / API_TOKEN is set) |
| `candidate-snapshot-producer` | `ALT_AGI_CANDIDATE_SNAPSHOT_PRODUCERS` | `pipeline` | evidence trust (test / legacy principals only when auth is off / API_TOKEN is set) |
| `experiment-runner` | `ALT_AGI_EXPERIMENT_RUNNER_PRINCIPALS` | `experiment-runner` | confined to: PUT `/v1/experiments/catalog`; POST `/v1/experiments/claim`; POST `/v1/experiments/[^/]+/runner-(result\|failure)`; GET `/v1/experiments(/.*)?`; POST `/v1/analytics/levers/skip-replays`; GET/PUT `/v1/lab/knowledge`; GET `/v1/lab/specs`; POST `/v1/lab/specs/[^/]+/(issue\|build)`; POST `/v1/lab/trials/claim`; POST `/v1/lab/trials/[^/]+/results` |
| `experiment-promoter` | `ALT_AGI_EXPERIMENT_PROMOTER_PRINCIPALS` | `experiment-promoter` | confined to: GET `/v1/experiments/(promotions\|reversals\|[^/]+)`; GET `/v1/experiments/[^/]+/proof`; GET `/v1/analytics/levers`; POST `/v1/experiments/[^/]+/(promotion-pr\|promotion-status\|reversal-pr\|reversal-status)` |
| `issue-filer` | `ALT_AGI_ISSUE_FILER_PRINCIPALS` | `issue-filer` | confined to: GET `/v1/agent/findings/escalations`; GET `/v1/agent/findings(/[^/]+)?`; POST `/v1/agent/findings/[^/]+/(issue-filed\|issue-state)` |
| `monitoring` | `ALT_AGI_MONITORING_PRINCIPALS` | `monitoring` | confined to: POST `/v1/ops/alerts/webhook`; GET `/metrics` |
| `run-reader` | `ALT_AGI_RUN_READER_PRINCIPALS` | `altinfra-bridge` | confined to: GET `/v1/agent/runs(/[^/]+)?`; GET `/v1/intelligence/(?!(history\|export\|generating\|skill-coverage)$)(?!profile-check-)[^/]+`; GET `/v1/profiles/reviews`; PUT `/v1/profiles/[^/]+/channel`; GET `/v1/briefing` |
| `holmesgpt` | `ALT_AGI_HOLMESGPT_PRINCIPALS` | `holmesgpt` | confined to: GET `/v1/session/today`; GET `/v1/ops/(freshness\|alerts)`; GET `/v1/pipeline/status`; GET `/v1/agent/status`; GET `/v1/briefing` |
| `chief` | `ALT_AGI_CHIEF_PRINCIPALS` | `chief` |  |
| `chat-reader` | `ALT_AGI_CHAT_READER_PRINCIPALS` | `chief-chat,product-chat` |  |
<!-- END GENERATED: roles -->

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
5. Agent principals never write snapshots (403).
6. Only agent principals may cite agent run ids (and a chief principal its own office run; rules 1–3 and 7
   hold for chief's office writes exactly as for agent writes).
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
principal + the active run of its slot (the chat principal's chat slot, a chief principal's own office run,
else the main slot). Reads outside an active run are not recorded; writes are refused. Every other
principal (holmesgpt, run-reader, role principals, dashboards) resolves to no run — fail closed
(`services/agent_runs.current_run`); only principal-less in-process calls and the anonymous test principal keep
the main slot.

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
| CANDIDATES chain | per trusted CANDIDATES snapshot whose strategy is the seeded ALT-ORB-01 gate profile, and which has no ranking for its content digest; any other strategy is skipped; circuit breaker `PIPELINE_MAX_RUNTIME_SECONDS` | `market-regime` open refresh (`market-regime-{date}-open`, supersedes premarket), `catalyst-research` → `CatalystAssessment`, `opportunity-ranking` → `CandidateRanking` (`tier: approved\|doubtful`) |

All are published through alt-agi's own intelligence use case as the pipeline principal — over
REST with the pipeline token (`ALT_AGI_PIPELINE_TRANSPORT=http`, default) or in-process with the
same rules (`inprocess`; `both` = HTTP authoritative + in-process shadow comparison) —
(`model_id=deterministic`, `producer_run_id=pipeline-runner-{date}`). Market-wide types are stamped `strategy_id="__market__"`.
If regime or catalysts fail, the ranking still publishes with `REGIME_UNAVAILABLE` /
`CATALYST_UNAVAILABLE` limitations and `metrics.degraded_inputs`, and the run is `degraded`. Fixed ids
re-run after expiry are re-published as `<id>-r<unix_ts>` superseding the old record. Features use
`before=<session date>` (prior-session bars only); only opening gap / intraday structure use session
prices. No LLM is called: catalyst type comes from deterministic keyword / 8-K item rules (LLM
judgment on catalysts is the agent tier's catalyst-review; alt-agi makes no direct LLM calls). News: the catalyst decision uses Marketaux only; without it
(not configured / failed) catalyst research fetches the Yahoo headline RSS through `GET /v1/market-data/news?provider=yahoo`
and records `news_shadow_*` features per item (provider, article count, the type the keyword classifier would give,
`news_shadow_differs`, up to 3 headlines; articles from the 24 h before the session up to the run's clock), never
status / type / boost (`NEWS_FALLBACK_ENABLED`). `POST /v1/pipeline/trigger` (admin) runs the chain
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
*before* calling the gateway; it becomes the active run of the main slot (another request → 409
`AgentBusy`; also refused while the gateway still reports an earlier alt-agi harness run active). The
harness sends the run id as Hermes `session_id` and `Idempotency-Key`, follows SSE to a terminal event
(status poll after a drop; 5 consecutive 404s → `error: gateway lost run`), stops the run on timeout,
and answers any `approval.request` with deny (`approval_denied`). Statuses: queued, running, completed,
failed, cancelled, interrupted, timeout, approval_denied, error, skipped. Runs left active by a crash are
marked `error` (orphaned) at startup and stopped on the gateway.

**Office run slot** (spec 0009; `AgentTierState.office`, beside main and chat). The office skills (the
chief role's `skills` in roles.yaml) are begun only by a `CHIEF_PRINCIPALS` principal through `begin_run`
(trigger `harness`; `start_run`, `POST /v1/agent/runs` and `AGENT_SCHEDULE` refuse them, and a chief begins
nothing else). The run is bound to the chief that began it (`requested_by`): only its reads, `calc` refs and
writes resolve to it. It never blocks, and is never blocked by, main or chat runs; it needs a trading day
and a `subject` declared by a chief schedule entry (`{job, deadline, subject}`) whose cron job runs the skill
(dedupe and deliverables per skill, subject and session); it skips the ALT-ORB-01 profile check, keeps the
default strategy and takes the chief token's one account environment. Chief writes only its skill's
AdvisoryAnalysis kind (or a justified no-op, rule `nothing_to_report`: a quiet whole-office `get_briefing`
read of the run's session); `report_capability_gap` is refused. Timeouts (`expire_abandoned`) and the
startup orphan sweep cover it; `/v1/agent/status` shows `office_run`; office runs count in
`/v1/agent/value` and the chief scorecard.

**Office skills** (spec 0007, `docs/concepts/agent-office.md`). @chief: `chief-brief` (jobs `altagi-chief-brief`
08:30 ET subject `brief`, deadline 08:50, and `altagi-chief-wrap` 17:45 subject `wrap`, deadline 18:05; kind
`OFFICE_BRIEF`, citing only this run's `get_briefing` read of its session, under the no-personal-advice check;
`nothing_to_report` → `[SILENT]`) and `staff-review` (`altagi-staff-review` 12:00, subject `monthly`, deadline
12:30; `begin_run` refuses it `not due` except on the month's first trading day, roles.yaml `first_session:
true`; kind `STAFF_REVIEW` citing a `get_role_scorecards` read, no no-op). The chief jobs carry their own prompts
and run in role mode only (`hermes-cron-sync` without `--roles` omits them). @product: `product-discovery`
(main slot, Mondays 12:00 / 13:00 / 14:00, deadline 15:00; ≤ 3 `PRODUCT_PROPOSAL`s per run via
`publish_advisory_analysis(product_proposal=...)`, whose `signal_record_ids` and success measure come from a
`get_product_signals` read of the same run cited in `grounded_in`; no-op `no_new_signals`: a full ≥ 30-day
signals read with every record id cited by a proposal of the run's `list_product_proposals` read). @coach:
`pot-preopen` (main slot; roles.yaml `pot_jobs.pre_open`: one `altagi-preopen-<slug>-<hash>` job + retry per
pot with a recorded channel and `cadence.pre_open`, 09:05 staggered 3 min, retries +5 / +10 min, nothing at or
after 09:28; `begin_run(subject=<pot>)` waits for the stored pre-open / event check; 240 s harness timeout;
`PROFILE_REVIEW` only when that check is not clean, else no-op `clean_pre_open`; one deliverable per
channelled pre-open pot per trading day).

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

**Who starts runs (agentic-first, migrating).** Hermes owns *when* the agent tier runs: its cron scheduler
(`agent-profiles/hermes/altagi/cron-jobs.yaml`, applied with `alt-agi hermes-cron-sync [--apply] [--prune]`
through Hermes `/api/jobs`, idempotent by name; weekdays ET, ~16 min apart) fires jobs that load the reviewed
skill + `altagi-context` from this release's copy (`alt-agi export-hermes-config DEST` writes the profile `DEST/config.yaml` and the skills `DEST/skills/`;
the deploy (rrbanda/alt-infra) mounts them read-only at `/opt/data/config.yaml` and `/opt/altagi-skills`). A job's first tool call `begin_run(skill, session_date?,
label?)` registers the run (`trigger=harness`, the skill text's sha256, the single active run; refuses
non-trading days, `busy`, a `duplicate` of a verified run from either path, non-agent principals, copilot
skills) and its last, `end_run(note?)`, verifies it (expected output or justified no-op + grounding; the
gateway checks do not apply) through the same finish path. A harness run without `end_run` times out after
`AGENT_RUN_TIMEOUT_SECONDS`. Account-profile jobs deliver their final reply (job, one-sentence verdict, ≤ 2 lines of numbers, `run <run_id>`) and failure notices to the Mattermost home channel (#trading; cron `deliver: mattermost`, `cron.wrap_response: false`); public-profile jobs stay `deliver: local` in single-profile mode (the `altagi-public` profile holds no Mattermost identity); in role mode (spec 0002, `docs/concepts/agent-office.md`) @analyst posts to #research through its own bot, post-only, never chatting. An empty `AGENT_SCHEDULE` is valid (Hermes cron owns the schedule); during the
migration alt-agi's own schedule below still works.

**Event triggers.** alt-agi forwards newly firing **domain** ops alerts (`team=domain` label; `team=infra` alerts — every alt-agi rule carries one, worker alerts from `INFRA_WORKER_ALERT_PRINCIPALS` are infra — belong to alt-infra's HolmesGPT and are never forwarded) (severity in `AGENT_ALERT_INVESTIGATION_SEVERITIES`,
once per fingerprint per ET day, ≤ `AGENT_ALERT_INVESTIGATIONS_PER_DAY`) to the Hermes webhook route
`{AGENT_WEBHOOK_URL}/webhooks/altagi-alert`, signed the Hermes generic-V2 way (`X-Webhook-Timestamp`,
`X-Webhook-Signature-V2` = hex HMAC-SHA256 of `<ts>.<body>` with `AGENT_WEBHOOK_SECRET`), fire-and-forget
(`ops/agent_bridge.py`, metric `altagi_agent_alert_forwards_total{outcome}`). The route fires the enabled,
event-only cron job `altagi-alert-investigation` (on a ~10-year interval: Hermes refuses to fire a paused job; webhook runs are extra fires) (skill `alert-investigation`, `begin_run(subject=<fingerprint>)`:
any day, deduplicated per subject) which publishes an `INCIDENT_NOTE` advisory.

**Schedule** (`AGENT_SCHEDULE`, ET, NYSE trading days, sequential, deduplicated through `agent_runs`):
`session-debrief@16:15`, `regime-review@16:20`, `catalyst-review@16:25`, `pipeline-audit@16:30`,
`strategy-optimization@16:40`. Attempts that never reached the agent, were orphaned / interrupted by
shutdown, or were lost by the gateway before producing records are retried (backoff 120 s, 300 s; ≤ 3
attempts per slot); nothing starts at/after 20:00 ET (a never-attempted slot is recorded
`skipped: missed: after cutoff 20:00 ET`). There is no token budget (usage is reported; the retired
`AGENT_DAILY_TOKEN_BUDGET` / `AGENT_MAX_TOKENS_PER_RUN` env vars are ignored). On demand: `POST /v1/agent/runs {"skill", "args"}` (admin) → 202.

**Post-close import** (`services/post_close_import.py`, needs `BACKEND_BASE_URL`): EXECUTIONS and
PERFORMANCE from alt-backend's export API, due at close + 10 min (16:10 ET; 13:10 on early-close days),
provenance-verified (fail closed), only once the backend's current session is this date with
`phase=SESSION_COMPLETE`; retries every 90 s (≤ 8 real failures), gives up at close + 45 min. The
session-debrief waits for it until that cutoff and receives `args.inputs.status` =
`complete|incomplete|pending|not_configured`, so "no trades" is distinguishable from "inputs missing".

**Agent skills** (`AGENT_SKILLS`, expected outputs from `agent_tier/skill_outputs.py::SKILL_SPECS`):

<!-- BEGIN GENERATED: skills -->
<!-- generated by scripts/gen_docs.py from the code — do not edit by hand -->
Default `AGENT_SCHEDULE` = `session-debrief@16:15,regime-review@16:20,catalyst-review@16:25,pipeline-audit@16:30,strategy-optimization@16:40` (ET, NYSE trading days).

| Skill | Trigger | Scope | Expected output | Description (SKILL.md) |
|---|---|---|---|---|
| `session-debrief` | 16:15 ET | account | SESSION_DEBRIEF | Post-close review of one ORB trading session: compare the deterministic decision records with executions and outcomes, explain each trade in plain English (explain my day), publish an advisory debrief and propose experiments |
| `regime-review` | 16:20 ET | public | REGIME_REVIEW | Explain and review the deterministic market-regime record for a session against public market data; publish an advisory review (never a replacement regime) |
| `catalyst-review` | 16:25 ET | public | CATALYST_REVIEW | Review the deterministic catalyst assessment for a session by reading the underlying filings and news; publish advisory notes on misclassifications (never a replacement assessment) |
| `pipeline-audit` | 16:30 ET | public | PIPELINE_AUDIT | Nightly audit of the session's deterministic records (regime incl. the -open refresh, premarket scan, catalysts, ranking, event calendar, eligibility) for internal consistency and correctness against independently fetched public data; publish typed defects with severity (never a replacement record) |
| `strategy-optimization` | 16:40 ET | account | STRATEGY_PROPOSAL | Scheduled research slot: read the backtest parameter catalog, past experiments with their verdicts, recent debriefs and audit findings, and propose at most one runnable strategy-parameter variant (or report a justified no-op) |
| `alert-investigation` | on demand | account | INCIDENT_NOTE | Event-triggered: investigate one ops alert (Alertmanager or worker) the moment it fires — read alt-agi's operational status and the affected records, find the probable cause and the trading impact, and publish a grounded incident note (advisory; never changes anything) |
| `chat-action` | on demand | account | CHAT_NOTE | Chat (Mattermost): when the person you are talking to asks you to DO something in alt-agi — propose a backtest experiment, record an advisory note, or change one of their own pots (rules, holdings, an idea, a journal decision) — run it as one alt-agi chat action: begin_run, read, the one write (a diff card the person approves in the thread), end_run |
| `chief-brief` | on demand | account | OFFICE_BRIEF | @chief's office brief (morning) and wrap (evening) for one session, written only from the office briefing: the decisions waiting for the owner and the deliverables missed or late; a quiet office is a silent no-op (advisory; never an order) |
| `execution-analysis` | on demand | account | EXECUTION_ANALYSIS / ExecutionAnalysis | Analyse execution quality for a session (fills, slippage, rejections) from the EXECUTIONS snapshot and publish an ExecutionAnalysis |
| `operator-copilot` | copilot request only | account | COPILOT_ANSWER | On-demand Operator Copilot: answer one plain-English operator question about the ALT-ORB-01 paper strategy (a session, a trade, a skipped symbol, an AI lever, the intelligence gate, an experiment) strictly from recorded data, citing every record, read-only |
| `performance-evaluation` | on demand | account | PERFORMANCE_ANALYSIS | Evaluate strategy performance over one or more sessions from PERFORMANCE snapshots (win rate, expectancy, drawdown, risk ratios) and publish an advisory performance analysis |
| `portfolio-analysis` | on demand | account | PORTFOLIO_ANALYSIS | Analyse account exposure and concentration from a PORTFOLIO snapshot and publish an advisory portfolio analysis |
| `pot-preopen` | on demand | account | PROFILE_REVIEW | Before the open: the pre-open voice of one advisory pot whose cadence has a pre-open check — silent when the deterministic pre-open check is clean, otherwise a short review of which of the person's rules need a look before the bell (advisory; never an order) |
| `premarket-check` | on demand | public | PREMARKET_CHECK | Before the open on trading days: check the morning's deterministic records (premarket regime, premarket scan, event calendar, eligibility) for freshness, internal consistency and agreement with public data, and publish typed defects the same day — advisory only, the worker never reads it |
| `product-discovery` | on demand | account | PRODUCT_PROPOSAL | @product's weekly discovery: read the evidence of what the office could not do or did badly (capability gaps, tool failures, refusals, unverified runs, friction) and publish at most three grounded product proposals, each citing the signal records it comes from and naming its success measure — or a justified no-op when no signal is new |
| `profile-copilot` | copilot request only | account | PROFILE_ANSWER | Answer one plain-English question from a person about their own advisory profile — their rules, today's check, an idea, their book — strictly from recorded data and public facts, citing every read (advisory; never an order) |
| `profile-feedback` | on demand | account | PROFILE_FEEDBACK | Monthly targeted feedback on one advisory pot from its own records — rule adherence and what breaking a rule cost, how long winners vs losers were held, turnover — as numbers and questions for the person, never advice |
| `profile-review` | on demand | account | PROFILE_REVIEW | After the daily profile check: explain an advisory profile's day — which of the person's rules broke or need a look, which ideas changed, and what to look at next — grounded in the deterministic ProfileCheck and its facts (advisory; never an order) |
| `quantitative-research` | on demand | account | RESEARCH | Turn an observed problem into a testable hypothesis and experiment proposal, or evaluate an existing experiment's results, using alt-agi records and analytics |
| `staff-review` | on demand | account | STAFF_REVIEW | @chief's monthly staff review on the month's first trading day: each office role measured like staff from the deterministic role scorecards — deliverables on time, verified runs, confirmed defects, experiment verdicts, approval health and tokens (advisory; always published) |
| `strategy-copilot` | copilot request only | account | COPILOT_ANSWER | On-demand Strategy Copilot: turn one plain-English strategy question or idea from a human into at most three runnable experiments strictly from the backtest parameter catalog, and answer in plain language with what was proposed, what was not possible and why, and where each proof card is |
| `strategy-intake` | on demand | account | LabIdea | @quant in #lab: turn the owner's strategy idea into a precise LabIdea (universe, cadence, entries, exits, risk, goal) by asking until every field is the owner's own answer, then send it to @analyst for research; or replace an idea's intake when the owner refines it after feedback |
| `strategy-report` | on demand | account | StrategyReport | @quant's Strategy Lab report: post each idea's new state in #lab in plain words (research feedback, an approved spec, the build, the trial verdict with its numbers) and record that it was reported; or a justified no-op when nothing is due |
| `strategy-research` | on demand | public | LabResearchReport | @analyst's Strategy Lab research on one idea waiting in RESEARCHING: check it against the record (findings, do_not_retry), the published cost model, data availability and published evidence, and publish a typed LabResearchReport with a verdict promising \| doubtful \| already_failed \| infeasible; or a justified no-op when no idea is waiting |
| `strategy-spec` | on demand | account | StrategySpec | @quant in #lab: when the owner wants a researched idea tested, write its StrategySpec (rules, a beat-cash-v1 pass rule that may only be tightened, test vectors) and submit it; the submission is shown to the owner in the thread and runs only when they approve, which pre-registers the trial and starts codegen |
| `weekly-review` | on demand | account | WEEKLY_REVIEW | Friday after the close: review the strategy's week — results, the AI levers and intelligence gate, experiments and their verdicts, the week's debriefs and audit defects — and publish one grounded weekly review with the few things worth a human's attention (advisory) |
<!-- END GENERATED: skills -->

**MCP tools**:

<!-- BEGIN GENERATED: mcp-tools -->
<!-- generated by scripts/gen_docs.py from the code — do not edit by hand -->
`mcp_server/server.py::TOOL_NAMES` (56):

| Tool | Kind | Description |
|---|---|---|
| `get_session_summary` | read | Session overview for one date: which skills produced records, their status and summaries. |
| `list_intelligence` | read | List intelligence records (deterministic decision records and advisory analyses). |
| `get_intelligence` | read | Fetch one intelligence record by id. |
| `list_snapshots` | read | List observation snapshots (CANDIDATES, EXECUTIONS, PERFORMANCE, PORTFOLIO, DECISION, ...). |
| `get_snapshot` | read | Fetch one snapshot (with payload) by id. |
| `get_performance` | read | Deterministic performance statistics (win rate, expectancy, drawdown, Modified Dietz; Sortino/VaR/Calmar/IR when a return series is given) computed from a PERFORMANCE snapshot. |
| `get_execution_analytics` | read | Deterministic execution-quality metrics (fill ratio, slippage, rejections) from an EXECUTIONS snapshot. |
| `get_portfolio_analytics` | read | Deterministic exposure / concentration metrics from a PORTFOLIO snapshot. |
| `list_experiments` | read | List experiments, newest first (summaries: id, hypothesis, lifecycle status, overrides, verdict, replication_verdict, per-corner verdicts, provisional, forward_verdict) plus the queue state (queue.active / max_queued /… |
| `get_experiment` | read | Fetch one experiment with its results. |
| `get_experiment_catalog` | read | The backtest parameter catalog published by the experiment runner: every backtestable parameter (name, type float\|int\|bool\|enum\|time_range\|null, current value, min/max, choices, description), the base preset, the data w… |
| `get_experiment_proof` | read | The experiment's proof card: a deterministic, server-computed evidence card (no LLM) — identity, the hypothesis (labelled UNVERIFIED agent text), the change (parameter: old catalog value → proposed), evidence quality (p… |
| `get_market_data` | read | Public market data via alt-agi's cached proxies. |
| `calc` | read | Safe arithmetic over recorded evidence: bind variables to evidence references ({"ref": "ev_...", "path": "payload.returns[-20:]"} resolved server-side from this run's evidence ledger; {"given": [...]} is accepted but re… |
| `publish_advisory_analysis` | write | Publish an ADVISORY analysis (typed_output_type=AdvisoryAnalysis). |
| `publish_session_debrief` | write | Publish the post-session debrief (AdvisoryAnalysis, kind SESSION_DEBRIEF) for the run's trading day. |
| `publish_execution_analysis` | write | Publish an execution-quality analysis (typed_output_type=ExecutionAnalysis). |
| `create_experiment` | write | Propose an experiment for a hypothesis. |
| `publish_experiment_result` | write | Record the result of an experiment evaluation. |
| `report_no_op` | write | End the run with a legitimate 'nothing to review' outcome instead of publishing. |
| `report_capability_gap` | write | Say that something was asked for (by the person, the task or the data) and alt-agi cannot do it: `what` (the missing capability, one line), `why` (what you tried and what stopped you) and the evidence_ids (ev_...) of th… |
| `get_intelligence_gate_value` | read | Read-only, deterministic intelligence-gate value check: does the AI gate (approved / doubtful / unranked tiers) improve realized results versus trading without it? |
| `get_lever_registry` | read | Read-only, deterministic AI lever registry: every way alt-agi changes an ALT-ORB-01 entry (doubtful sizing, regime sizing, predicted-return scaling, model haircut, eligibility exclusion; plus the strategy's own rule lev… |
| `get_ops_status` | read | Operational status of alt-agi for a session (read-only): the deterministic pipeline (enabled, last run result / error, recent runs), record freshness against the ET deadlines (OK / LATE / MISSING / DEGRADED per expected… |
| `get_product_signals` | read | Product discovery signals over the last window_days (read-only): capability gaps, tool failures, refusals, unverified runs, approval health, not_measured, data gaps and findings — each grouped by a stable key with a cou… |
| `list_product_proposals` | read | Product proposals, newest first (read-only): status OPEN \| DUPLICATE \| UNGROUNDED \| APPROVED \| PARKED \| REJECTED \| RELEASED, the success measure, cited signal records, grounding problems, duplicates and previously_rejec… |
| `get_briefing` | read | The office briefing for one session (read-only, deterministic; GET /v1/briefing): decisions waiting for the owner (stable decision_id, what, why, deadline, safe_default = do nothing, links) — pot rule re-confirmations,… |
| `get_role_scorecards` | read | Role scorecards over the last window_days (read-only, deterministic; GET /v1/agent/roles/scorecard): per office role — deliverables on time / late / missed and the on-time rate, runs and verified rate, defects confirmed… |
| `get_profile` | read | One persona profile (who the strategy_id is, its template and its rules) and, for an advisory profile, that session's deterministic ProfileCheck: every rule and open idea evaluated against the book and public facts (sta… |
| `get_strategy` | read | A strategy's tear sheet (omit strategy_id for the shelf: every strategy with its stage). |
| `get_my_pots` | read | Who you are talking for and their pots: the person mapped to this connection's principal, the strategies alt-backend runs for them (autonomous) and the profiles they own (advisory), each with its label. |
| `get_approach_menu` | read | Onboarding: what alt-agi does and never does, the interview questions, and every approach (what it is, the time it takes, what can go wrong, base rates with sources) — the same menu in the same order for everyone. |
| `check_decision` | read | Before the person decides ("I'm thinking of buying X"): their pot's own rules evaluated on the book as it would be after that trade, against freshly fetched facts — `changes` lists what it would make worse or create (co… |
| `get_pot_reviews` | read | Advisory pots and their stored daily checks over the last `window_days` trading days (clean, breaches, attention, unknown, whether the review ran). |
| `get_habits` | read | Targeted feedback for one of the person's pots from its own records over the last `window_days` trading days: round trips, how long winners vs losers were held, turnover, and per rule the results of trips held while it… |
| `list_my_changes` | read | The person's own change cards, newest first: notes, journal decisions, rule / holdings / idea changes and new pots (old → new, their words, change_id, whether undone). |
| `get_person_overview` | read | All of the person's advisory pots together, at fresh closes: each pot's value and holdings, combined holdings across pots (`in_several_pots`; a name under each pot's limit can be large in total), and per pot the drawdow… |
| `begin_run` | write | FIRST call of a scheduled / event-triggered alt-agi job: register this run with alt-agi. |
| `end_run` | write | LAST call of a job started with begin_run, after the skill's output is published (or report_no_op recorded): alt-agi verifies the run (expected output or justified no-op, every record grounded) and closes it. |
| `create_pot` | write | End of onboarding: create the person's new advisory pot from the approach they picked on the menu (get_approach_menu), its label, their if-then rules and their plan (purpose, loss scenario, drawdown plan) in their own w… |
| `change_profile` | read | Change the rules, label or plan of an advisory pot the person owns (explicit tier). |
| `change_holdings` | read | Change positions or cash, or add fills the person reports, in their pot's book (explicit tier). |
| `change_idea` | read | Write, replace or close (status closed) the person's idea for one symbol (explicit tier). |
| `record_decision` | read | Journal what the person did or declined (implicit tier: no approval prompt; undo_change within 24 h). |
| `record_note` | read | Keep a note in the person's own words on one of their pots, optionally tagged and tied to a symbol (implicit tier: no approval prompt; undo_change within 24 h). |
| `confirm_rules` | read | The person says their pot's rules still hold as written (the weekly heartbeat asks once they are a quarter old): today becomes rules_confirmed_on (implicit tier). |
| `undo_change` | read | Undo a journal entry — a decision or a note (change_id from its card) — within 24 h; explicit changes are not undone. |
| `get_lab_knowledge` | read | The Strategy Lab knowledge catalog (read-only, published by the alt-backend runner from alt-data): findings with their do_not_retry lists, datasets and windows, the cost model trials charge (cost_model.charged_by_trials… |
| `list_lab_ideas` | read | Strategy Lab ideas, oldest update first, optionally of one state (read-only). |
| `get_lab_idea` | read | One Strategy Lab idea: its intake, state, research report, approved spec and trials. |
| `list_lab_pending_reports` | read | Ideas whose current state @quant has not reported in #lab yet (read-only). |
| `lab_save_idea` | read | Save the owner's idea from this #lab thread as a precise LabIdea (universe, cadence, entries, exits, risk, goal; owner_words quoted, never invented) and send it to research. |
| `lab_refine_idea` | read | The owner refined an idea after feedback: replace its intake and send it back to research (strategy-intake run only). |
| `lab_publish_research` | read | Publish the research report on a RESEARCHING idea (strategy-research run only): the matching findings with their do_not_retry entries quoted exactly, the cost check from the published cost model (annual_cost_pct = turno… |
| `lab_submit_spec` | read | Submit the idea's StrategySpec for the owner's approval (strategy-spec run only). |
| `lab_report` | read | Record that you posted this idea's current state in #lab (strategy-report run only). |
<!-- END GENERATED: mcp-tools -->

Analytics tools take snapshot ids or evidence refs (numbers come from stored data); `calc` is
AST-whitelisted arithmetic; `publish_execution_analysis` copies numbers server-side from
`analytics_evidence_id`; `create_experiment` requires invalidation conditions + a thesis challenge.
`publish_advisory_analysis` also takes `copilot_answer` for `analysis_kind=COPILOT_ANSWER` (Strategy
Copilot; no separate tool). Write tools stamp `producer_run_id`, `model_id=agent:<model>`, skill, kind, session date,
strategy and environment from the run. No raw SQL, no generic HTTP, no operational typed outputs.
Which tools a skill may call is the harness's guardrail (Hermes per-server `tools.include`,
per-platform toolsets, per-job `enabled_toolsets`), not alt-agi's; alt-agi enforces data scope
(environment, run scope, an advise profile's own strategy) on every call.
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
host-side issue filer `alt_agi/ops/issue_filer.py` (stdlib + gh CLI, `issue-filer` principal; alt-infra runs the copy exported from the pinned image) creates the issue (marker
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
`profile_outcomes` scores every other stored profile from its `PROFILE_OUTCOME` rows only:
`COLLECTING` while a window is still open, otherwise `SCORED` from closed outcomes. Open
outcomes are excluded. ALT-ORB-01 is not in that list.

**Agent learning** (`docs/concepts/agent-learning.md`). Learning is Hermes' own (memory, background review,
agent-authored skills, session search), ON with auto-applied writes, in two profiles: `altagi` (account, principal
`hermes`, token `["paper"]`) and `altagi-public` (principal `hermes-public` in `AGENT_PUBLIC_PRINCIPALS`, token
`["public"]`; premarket-check / regime-review / catalyst-review). A GET from an MCP tool asking for an account
environment the caller's token lacks is sent as `environment=public` (public records only, fail closed). With
`AGENT_MEMORY_ENABLED` every run not begun by a public-profile principal counts as non-public in `run_exposure`
(alt-agi cannot see a profile's memory). The reviewed skills are a read-only mount (`skill_manage` cannot edit
them); the skills toolset has no hub install. alt-agi keeps only tool-failure telemetry
(`agent_tier/tool_failures.py`, `agent_tool_failures`, `[failure_id: tf_…]` prefix, `/v1/agent/value`
`tool_failures`). The earlier alt-agi lesson loop is retired; its migration-19 tables are historical.

**Evaluation replays.** `POST /v1/agent/runs {"skill", "args": {"session_date": <past>, "eval": true, "label": …}}`
(trigger `eval`): the run's records are `SHADOW_SIMULATION` (hidden from operational reads), create no findings,
cannot create experiments, and are excluded from `/v1/agent/value`. `GET /v1/agent/evals?window_days&skill&include_real`
groups finished runs by skill / trigger / label / reviewed-skill sha256 (verified rate, no-ops, avg tokens, avg tool
failures) to compare a candidate model, profile or skill text against the real runs.

**Red-team review** (Hermes delegation). The profiles split the alt-agi MCP connection into `altagi` (read tools)
and `altagi_write` (write tools + `begin_run`/`end_run`); `delegation.inherit_mcp_toolsets: false`. Audit skills
(pipeline-audit, premarket-check) `delegate_task` one reviewer per `blocker`/`high` defect with `toolsets=["altagi"]`
to try to refute it before publishing (REFUTED → drop/downgrade, UPHELD → note, UNSURE → at most `medium`). Hermes
never gives a child memory or delegation; its reads land in the parent run's evidence ledger.

**Chat (Mattermost).** People talk to the agent through Hermes' native Mattermost platform (account
profile only). `platform_toolsets.mattermost` is `[altagi_chat, altagi_chat_write, altagi_chat_journal, memory,
skills, session_search]`: three MCP entries on the **chat principal's own token** (`hermes-chat`,
`ALT_AGI_AGENT_CHAT_PRINCIPALS`, `ALT_AGI_HERMES_CHAT_TOKEN`) — `altagi_chat` (read tools + `begin_run`/`end_run`,
`trust: full`), `altagi_chat_write` (`create_experiment`, `publish_advisory_analysis` and the explicit-tier pot
changes `change_profile` / `change_holdings` / `change_idea`, `trust: untrusted`) and `altagi_chat_journal`
(the implicit tier: `record_decision`, `record_note`, `confirm_rules`, `undo_change`, `trust: full`).
**Human in the loop is Hermes'**, not alt-agi's: an untrusted server's call is posted in the thread with its
arguments and runs only after an approver answers (`approvals.approvers: ${MATTERMOST_APPROVERS}`,
`approvers_only: true`; unset → nobody matches; silence = not run); cron / API-server sessions never see the
chat servers (and deny prompts). A write is one `chat-action` run (`skills/chat-action`, kind `CHAT_NOTE` or a
runnable experiment, `trigger=chat`) in alt-agi's **chat run slot**: a chat principal may begin only
`chat-action`, no other principal may, any day, no per-session dedupe; its reads land in its own ledger,
writes are grounding-verified like any run, and an agent principal citing the other slot's run → 422. Chat
runs never block (or are blocked by) scheduled / harness runs; they are excluded from `/v1/agent/value` run
stats (experiments count with `by_origin.chat`). Plain answers are conversational and not grounding-verified.
The Copilot API (`POST /v1/copilot/requests`) stays for any UI. The connection (`MATTERMOST_URL`, `_TOKEN`,
`_ALLOWED_USERS`, `_REQUIRE_MENTION`, …) is container env wired by alt-infra.
**Read-only chat** (spec 0011, `chat: read`): @chief and @product chat through their own chat reader
(`chief-chat` / `product-chat`, tokens `ALT_AGI_CHIEF_CHAT_TOKEN` / `ALT_AGI_PRODUCT_CHAT_TOKEN`): one
`altagi_chat` server (the role's read tools plus `chat_servers.read`, `trust: full`), no run, no write, no
approvals; `mattermost` = `[altagi_chat, memory, skills, session_search]`. @chief follows the `chief-desk`
chat skill (`chat_skills`: never in `AGENT_SKILLS`, never a run) and, with `chief-chat` in
`OWNER_PRINCIPALS`, reads the owner's pots; @product records nothing from chat.

**Single-owner install** (`docs/guides/own-install.md`): `ALT_AGI_OWNER_*` — alt-agi creates/updates the install owner's
person record at every start (`services/persons.ensure_owner`); owner logins may not be agent (except chat), role or
deterministic principals (production refuses). The engineer image's `ENGINEER_REPO` names the install's own fork.

**Persons, pots and diff cards** (`docs/concepts/personas.md`). A person (`PUT /v1/persons/{id}`, admin;
migration 22) lists the principals that act for them and the autonomous strategies run for them; an advisory
profile names its `owner` and pot `label`. `GET /v1/persons/me` / MCP `get_my_pots` resolve the person from the
authenticated principal only. A person changes their own advisory pots (never ALT-ORB-01 or a builtin) with
`POST /v1/persons/me/changes/{pot|profile|holdings|idea|decision|note|confirm|undo}` (`services/pot_changes.py`,
`contracts/pot_change.py`): every change names the `old` value it replaces and the server refuses a stale one
(409 `STALE_CHANGE` + the current value), so the arguments approved in chat are the true before → after. Tiers:
explicit (rules, holdings, ideas — Hermes approval) and implicit (journal decisions and the person's notes, undo
within 24 h; a decision's snapshot is quarantined). Holdings / ideas / decisions are EQUITY_BOOK / PROFILE_IDEA / PROFILE_DECISION
snapshots (`source_ref person-change:<id>`, `produced_by` = the principal); every change is a `person_changes`
row (migration 23; `GET /v1/persons/me/changes`). An agent principal may change a pot only as a chat principal
inside its `chat-action` run begun with `subject=<the pot>` (that run's scope and environment are the pot's,
ownership checked); the change is the run's verified output (`change:<id>`). The cron / API-server servers
never carry the pot tools (`mcp_server/server.py::CHAT_ONLY_TOOLS`). Founder-only until counsel reviews: one
chat principal acts for one person. **Onboarding:** `GET /v1/onboarding` / MCP `get_approach_menu` — notice,
interview questions and every approach in a fixed order with base rates and sources
(`contracts/approach_menu.py`), never ranked for a person; `create_pot` (`POST /v1/persons/me/changes/pot`, explicit)
creates the advisory pot with the person's `plan` (purpose, loss scenario, drawdown plan, their words). An
agent-written rule may carry only numbers that appear in `source_message` (422 `THRESHOLD_NOT_STATED`,
`analytics/rule_words.py`). **Before a decision:** `GET /v1/persons/me/decision-check` / MCP `check_decision`
(owner only, read-only, nothing stored) evaluates the pot's rules on the book as it would be after the considered
trade against fetched facts and returns what it changes (`services/decision_check.py`); never a recommendation;
a trade that reduces risk also returns `your_plan`, and `on_attention_list` says (neutrally) whether the symbol is on
the session's stored premarket gap scan (`services/attention.py`; `get_habits` counts attention buys the same way). **Drawdown plan:** with the person's `plan.drawdown_trigger_pct` the
daily check carries `plan:drawdown` (attention) when their holdings are that far below the window high
(`analytics/profile_plan.py`); the review quotes their plan verbatim. **Monthly feedback:** on the month's first
session (`feedback_due`) the daily job begins a `profile-feedback` run per pot (PROFILE_FEEDBACK from `get_habits`;
no activity = justified no-op); agents read a pot only inside a run for it. **Re-confirmation:** `rules_confirmed_on` (set on create, rule change, `confirm_rules`); 91+ days → `reconfirm` in
`get_pot_reviews` and one line on the weekly heartbeat. **Approval health:** `GET /v1/persons/me/approvals` — explicit cards approved vs declined (from chat-action run
outcomes; the click is Hermes'), implicit entries, undos, approve rate, `rubber_stamp_risk`. **All pots together:**
`GET /v1/persons/me/overview` / MCP `get_person_overview` — combined holdings across pots and stated vs revealed risk.
**Quiet daily review:** Hermes cron `altagi-pot-reviews` (weekdays 18:05 ET) reads `get_pot_reviews`
(`GET /v1/profiles/reviews`: per-pot stored checks, review runs, `due`, `heartbeat_due`), begins a `profile-review`
run per due pot with `begin_run(subject=<pot>)`, and replies `[SILENT]` on a clean day (Hermes suppresses
delivery); the week's last trading day adds a one-line heartbeat. **Targeted feedback:** `GET /v1/persons/me/habits` /
MCP `get_habits` (owner only): round trips from the book's fills, winners' vs losers' holding time, turnover, and per-rule
results while breached vs not, with `not_measured` (costs, attention buys) (`analytics/habits.py`). **No personal
advice:** agent PROFILE_REVIEW / PROFILE_ANSWER / CHAT_NOTE / OFFICE_BRIEF text that reads as advice (should/recommend, a trade
instruction, a size, "consider buying", suitability) → 422 on write and at verification (`agent_tier/advice_phrasing.py`);
quoted text is exempt only when it appears in the run's own evidence.

**Engineer agent** (Pi coding agent, `docs/concepts/agent-engineer.md`). Image `ghcr.io/rrbanda/alt-agi-engineer`
(`Containerfile.engineer`): pinned Pi (`engineer/package.json` + lock) driven by the stdlib runner `alt_agi/engineer/`,
schedule baked in (`engineer/schedule.toml`: `fix-pr` weekdays 18:30 ET, `skill-graduation` Saturdays 10:00 ET), prompts
in `engineer/prompts/`. `fix-pr`: open issues labelled `agent-finding` **and** the human-applied `agent-fix` → one PR
with a regression test; `skill-graduation`: a skill the `altagi-public` Hermes profile wrote itself → one PR. Output: PRs
on rrbanda/alt-agi labelled `agent-pr`, at most 2 open, daily cap, never merged. Status comments (started / PR opened / declined / failed) on the handoff issue, runner-written, to be mirrored into #engineering by alt-infra's bridge (planned: alt-infra I5; no Mattermost credential). Guards: the runner's GitHub allowlist
(no merge/review/approve), pushes only `agent/*`, Pi has no push credentials, `protect-main`, public inputs only, the
GitHub App `altoguarda-engineer` (alt-agi only, not an admin, 1-hour tokens in `/opt/engineer-secrets`, never env), an
isolated network (alt-infra firewall). Entrypoints `python -m alt_agi.engineer scheduler|run|mint-once|mint-loop|models-json|next-runs`;
contract `contracts/engineer-deploy-contract.json` (`scripts/gen_engineer_contract.py`).

**Liveness.** `GET /v1/agent/status` (config, cached gateway probe, today's schedule slots, token
usage (`budget`, limits constant `unlimited`), post-close import). `/health.agent_tier` shows the cached probe only; alt-agi's liveness never depends on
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
  0.05. WORSE / NO_EFFECT / INCONCLUSIVE as specified. **Multiple testing:** a primary IMPROVED must
  beat max_p ÷ (variants evaluated on the same primary window so far) — Bonferroni,
  `EXPERIMENT_TRIAL_CORRECTION` (`none` = plain max_p); the evaluation records `trials`,
  `trial_correction`, `improved_max_p`. WORSE, replication and forward windows keep max_p.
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

Full spec: `docs/concepts/strategy-copilot.md`. `POST /v1/copilot/requests {"text", "mode"}` (write + a
`COPILOT_PRINCIPALS` name or admin; `mode` = `propose` (default) or `ask`) sanitises the text (control chars
dropped, backticks / angle brackets replaced), mints `cop_<hex>` and starts a `strategy-copilot` run
(`mode: "ask"` → the read-only `operator-copilot` skill, which answers from recorded data and creates no
experiments) through `service.start_run` (trigger
`copilot`, `requested_by` = principal, the copilot timeout) with the text in
`args.untrusted_user_request {label, text}` — data, never instructions (`GET /v1/agent/runs[/{id}]` show it as
`[redacted: copilot request]` to anyone but the requester, copilot principals and admins); the run has the standard MCP
allowlist only and `create_experiment`'s catalog validation stays the hard boundary. Guardrails: the post-close cycle window `COPILOT_BLACKOUT_ET` (409
`COPILOT_SCHEDULE_WINDOW` + Retry-After, trading days, early-close aware), text ≤
`COPILOT_MAX_TEXT_CHARS` (422), one in-flight copilot run per principal (409 `COPILOT_IN_FLIGHT`, re-checked
under the run lock), `RATE_LIMIT_COPILOT` per principal (429), the single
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

### Personas — advisory profiles for any trader or investor

Full design: `docs/concepts/personas.md`. A **profile** (`contracts/profile.py`) is data: persona,
template, horizon, decision right, account environment and typed **rules** (`loss_limit`,
`stand_down_names`, `flat_into_events`, `macro_blackout`, `max_weight`, `target_allocation`,
`min_income`, `covered_calls_only`, `premium_budget`, `trend_filter`, `contribution_plan`,
`household`). ALT-ORB-01 is the only builtin and the only `gate` (code — never a table row);
every stored profile is `advise` and created from a **template** (`GET /v1/profiles/templates`)
with `PUT /v1/profiles/{strategy_id}` by a UI principal (`COPILOT_PRINCIPALS`) or an admin, never
an agent. The person's records are snapshots in the profile's account environment: `EQUITY_BOOK`,
`PROFILE_IDEA`, `PROFILE_DECISION`, `PROFILE_OUTCOME`. **Public facts are fetched, never typed in**
(`services/profile_facts.py`: closes, trend, next earnings, trailing dividends, new SEC filings,
halts, macro prints — through the `/v1/market-data` providers; a failed fetch is a named gap).
The 16:05 ET job `profile.checks` publishes one deterministic `ProfileCheck` per advisory profile
(`analytics/profile_check.py`, rules in `profile_rules_trading.py` / `profile_rules_portfolio.py`,
idea checks in `profile_ideas.py`); a same-day re-run with changed inputs supersedes;
`POST /v1/profiles/{id}/check` (admin) runs it now. **Cadence by template** (`contracts/profile.py::Cadence`,
required on every template; default = the behaviour before cadences): the 08:45 ET job
`profile.pre_open_checks` publishes the pre-open check of intraday pots (day_trader, futures_day_trader);
on trading pots a holdings / idea change re-checks the pot and the change card carries the result
(`check` diff line, before → now); `get_pot_reviews` lists per pot `cadence`, `due_by_cadence`
(pre_open / daily / weekly / monthly / quarterly) and `channel_id`, which only the alt-infra bridge
(`RUN_READER_PRINCIPALS`) records with `PUT /v1/profiles/{id}/channel` (read scope + named check;
admins 403; stored on the profile document). Agents read the check with the MCP tool `get_profile`;
`profile-review` explains it (a clean check is a justified `report_no_op`) and `profile-copilot`
answers a person's question (`POST /v1/copilot/requests` `mode=profile`). An advisory run reads only
its own strategy (an advisor's household members too). alt-agi holds no broker credentials.

### Strategies — the shelf and the tear sheet

`contracts/strategy.py` is the strategy registry (code, reviewed; mirrors what alt-backend can run):
each strategy has a stage (research → backtest → paper → live, or retired), a mode (autonomous via
alt-backend, or manual by the person) and plain-language fields (what it does, holding period, time
needed, risks, an honest base rate). ALT-ORB-01 is the first entry (paper, autonomous).
`GET /v1/strategies` lists the shelf; `GET /v1/strategies/{id}?environment=paper` returns the tear sheet
(`services/strategies.py`, deterministic, read-only): the catalog's current configuration and engine
fidelity, the backtest of that configuration (baseline arm of the latest primary and replication results:
full / in-sample / out-of-sample), the forward record from trusted TRADE_OUTCOME snapshots (latest per
session; sessions, trades, win rate, expectancy, max drawdown, worst sessions), the AI layer's verdicts,
the experiment loop, and `evidence_status.missing` (what a paper → live decision still lacks — the person
decides). `PUT /v1/strategies/{id}/live-criteria` (a UI principal or an admin, never an agent; table
`strategy_live_criteria`, migration 21) stores the person's own paper → live bar (`LiveCriteria`); the tear
sheet's `readiness` section checks each criterion against the record (met / not met / unknown, observed
value, source; `analytics/readiness.py`) — a fact for the person's decision, never an automatic switch.
MCP `get_strategy`. Information, never a recommendation.

### Discovery signals and product proposals

Full design: `docs/concepts/discovery-signals.md` (spec 0005). **Capability gaps:** MCP
`report_capability_gap(what, why, evidence_ids)` — only the agent principal of an active run, citing that
run's own evidence ids (else refused), ≤ 10 per run, any skill (read-only runs too) — stores a row in
`agent_capability_gaps` (migration 24), grouped by the normalised `what` hash. It changes nothing else.
Hermes carries it on `altagi_write` (cron) and the trusted `altagi_chat_journal` (chat; no approval prompt,
works inside a chat-action run only). Eval replays cannot report gaps (refused, nothing stored); their tool
failures and runs are never signals.
**Signals:** `GET /v1/product/signals?window_days` (read; token environments honoured) groups, with counts
and record ids: `capability_gaps`, `tool_failures` (non-refusal MCP failures), `refusals` (MCP failures
alt-agi's REST layer refused, HTTP 4xx, by code), `unverified_runs` (not chat, not eval), `approval_health`
(declined / unwritten chat actions + approve rate), `not_measured` (static), `data_gaps` (INSUFFICIENT_DATA,
limitations, ProfileCheck data gaps), `findings` (by kind). MCP read tools `get_product_signals(window_days,
include_full)` (compact: top 10 groups per signal, 5 record ids each) and `list_product_proposals(status, limit)`
return the same data, recorded in the run's evidence ledger like every read. **Proposals:** a proposal is an AdvisoryAnalysis
`analysis_kind=PRODUCT_PROPOSAL` carrying `product_proposal {title, problem, proposed_change,
success_measure {signal, key?, window_days 7–45}, signal_record_ids, grounded_in}` (no skill publishes it
yet: the product-discovery skill is a later spec). `services/proposals.py` fills `product_proposals` lazily on
every read, under one lock (runtime slot): `UNGROUNDED` when a cited id names no stored signal record in the
proposal's environment or public, or the
measure's signal had no occurrence in the window before the proposal (counted in the proposal's environment);
deduplicated by sha256 of (signal, key, normalised title) within the same environment only — a repeat is
`DUPLICATE` (the original's `occurrences` = 1 + its stored duplicates), a repeat of a `REJECTED` idea carries
`previously_rejected` and reopens (`OPEN`) only when it cites new signal records. The owner decides
(`POST /v1/product/proposals/{id}/decision` approve | park | reject + reason) and marks an approved one
released (`…/release` + reference): a `COPILOT_PRINCIPALS` name or an admin, never an agent principal or the
proposal's publisher (403 `PROPOSAL_DECISION_FORBIDDEN`). The measure's count over the `window_days` before
the release is frozen at release (`PENDING`); once the window after it closes, its count is taken once and the
verdict stored: `IMPROVED` when below the frozen count, else `NO_EFFECT`; read later than the signal's purge
retention after the release → `INCONCLUSIVE` (never a silent undercount; product-discovery's weekly read keeps
verdicts timely). Verdicts: `contracts/advisory.py::PROPOSAL_VERDICTS`. Proposals never change code or config.

### Which tier runs when

| Configuration | What runs | When (ET, NYSE trading days) |
|---|---|---|
| `PIPELINE_ENABLED=false` (default) | no deterministic records | consumers fail open |
| `PIPELINE_ENABLED=true` | deterministic pipeline (decision of record) | 08:00–09:28 premarket jobs, 09:35–10:00 import + chain, 5-min halt re-checks to the close |
| `AGENT_URL` set (required in production) | + agent tier, off the order path | 16:15–16:40 schedule; on demand via `POST /v1/agent/runs` and `POST /v1/copilot/requests` |
| always (non-`:memory:` DB) | backup 16:30, purge 16:45, freshness monitor every 60 s, advisory-profile checks 16:05 (pre-open checks of intraday pots 08:45) | |

---

## Storage — DuckDB

DuckDB is embedded in the FastAPI process; the file lives on a named Podman volume. DuckDB file locking
allows one OS process; inside it a single-thread executor serializes all DB work. **Never run more than
one uvicorn worker.**

**Tables:** `metadata`, `snapshots`, `intelligence`, `experiments`, `experiment_results`,
`quarantine_log` (v1 schema); `extractor_runs` (6, historical: no writer since the LLM extractors were removed); `agent_runs` (7); `agent_evidence` (9);
`agent_findings` (10, rebuilt in 12); `agent_finding_issues` (13); `experiment_catalogs`,
`experiment_lifecycle` (14); `ops_alerts`, `ops_alert_events`, `ops_monitoring_heartbeat` (18);
`agent_tool_failures`, `agent_lessons`, `agent_lesson_deliveries` (19); `persona_profiles` (20);
`strategy_live_criteria` (21); `persons` (22); `person_changes` (23); `agent_capability_gaps`,
`product_proposals` (24); ops tables created at connect (`storage/ops_store.py`): `risk_halt_state`
(kill switch, restored at startup — a halted system stays halted), `risk_halt_events` and
`admin_audit_log` (append-only, never updated/deleted/purged).

**Schema versioning:** `metadata.schema_version` (int). `_SCHEMA` (= `storage/migrations/m0001_base_schema.py`)
is the frozen v1 DDL; every change is an ordered, idempotent `MIGRATIONS` entry — one frozen module
`storage/migrations/mNNNN_<name>.py` (`VERSION`, `DESCRIPTION`, `apply(conn)`) — applied at connect in a
transaction. The ops tables stay outside the chain (`ops_store.init_ops_schema`, CREATE IF NOT EXISTS on
every connect). A file newer than the code
refuses to start (rollback = restore a pre-upgrade backup with the old image; never hand-edit
`schema_version`). Never edit `_SCHEMA` — add a migration.

<!-- BEGIN GENERATED: migrations -->
<!-- generated by scripts/gen_docs.py from the code — do not edit by hand -->
`LATEST_SCHEMA_VERSION = 26` (`storage/migrations/mNNNN_<name>.py`):

| # | Migration |
|---|---|
| 2 | content digest columns for idempotency/conflict detection |
| 3 | intelligence.produced_by — server-assigned record provenance |
| 4 | market-wide public records strategy-neutral (__market__) + point-in-time indexes |
| 5 | intentionally unused |
| 6 | extractor_runs — LLM extractor provenance |
| 7 | agent_runs — agent-tier run ledger (provenance, verification) |
| 8 | EventCalendar / EligibilityAssessment market-wide (__market__) |
| 9 | agent_evidence — per-run evidence ledger (server-minted evidence ids) |
| 10 | agent_findings — reviewable agent findings (value measurement) |
| 11 | snapshots.session_date from payload (TRADE_OUTCOME/EXECUTIONS/PERFORMANCE); agent_runs.outcome |
| 12 | agent_findings rebuilt: environment (from the producing run) + (kind, strategy, skill, hash) key |
| 13 | agent_finding_issues — GitHub issue filed for an auto-escalated finding + synced state |
| 14 | experiment loop — parameter catalogs + experiment lifecycle |
| 15 | experiment_lifecycle per-ambiguity-mode verdicts (v1.5) |
| 16 | experiment_lifecycle corner sensitivity (v1.6) + forward confirmation / reversal (v1.7) |
| 17 | snapshots.produced_by — server-assigned snapshot provenance |
| 18 | ops alerts — Alertmanager/worker alert state, notification log, monitoring heartbeat |
| 19 | agent learning — tool-failure ledger + governed lessons |
| 20 | persona profiles — one validated profile document per strategy_id |
| 21 | strategy live criteria — the person's own paper-to-live bar per strategy |
| 22 | persons — who owns which pots and which principals act for them |
| 23 | person_changes — diff-card ledger of changes persons make to their pots |
| 24 | product signals — capability-gap ledger + product proposals ledger |
| 25 | strategy lab — knowledge catalog, ideas, specs, trials |
| 26 | stored value verdicts (lever / gate reports per evidence state) |
<!-- END GENERATED: migrations -->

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
`agent_learning` (same window as `agent_audit`) deletes old tool failures (and historical lesson-delivery rows).
Never purged: experiments (+ lifecycle), quarantine_log, QUARANTINED_FIXTURE rows, agent findings/issues,
the historical agent lessons, capability gaps and product proposals, ops tables. Never `DELETE` directly.

**Backups:** `POST /v1/db/backup` (admin) and the daily 16:30 ET schedule (plus a catch-up ~2 min after start when
the last slot has no completed backup — a restart across the slot) run CHECKPOINT + `EXPORT
DATABASE` into `BACKUP_DIR/alt-agi-<ts>` (keep `BACKUP_RETENTION_COUNT`); restore offline with
`alt-agi db-restore` (`docs/reference/backup-and-restore.md`). Never copy the live `.duckdb` file.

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
TradeSignal, PositionSizeRecommendation, PortfolioContext,
Strategy/ExecutionProfileRecommendation, ExperimentSpecification (ThesisChallenge), ExperimentResult,
IntelligenceConsumptionEvent, TradeOutcomeFeedback; AdvisoryAnalysis (`advisory.py`; COPILOT_ANSWER
carries `CopilotAnswer`); experiment-loop contracts (`experiments.py`); ProfileCheck
(`contracts/profile_check.py`: an advisory profile's rules and open ideas evaluated against its book
and public facts — category `profile`, deterministic producers only, never read by the ORB worker).

**Snapshot payloads:** CandidatesPayload, UniversePayload, PortfolioPayload, ExecutionsPayload,
PerformancePayload (+ entry models), EquityBook (`contracts/book.py`: positions, cash, fills already
reported; an option is an `OptionContract` on the position, not an OCC string in the symbol;
`instrument_class` may name equity, bond, or etf; `mark` is a price recorded on the position;
a contribution or withdrawal is a cash flow,
not an order; no greeks, no IV), ProfileIdea, ProfileDecision and ProfileOutcomeLink
(`contracts/journal.py`: the idea a person wrote down — thesis, side, planned hold, invalidation —,
the action they already took or declined, and the join to book fills; P&L is computed on read).
`SnapshotType` (17): SESSION, MARKET, CANDIDATES, PORTFOLIO, EXECUTIONS,
PERFORMANCE, NEWS, RESEARCH, DECISION, TRADE_OUTCOME, UNIVERSE, SIGNALS, SKIP_REPLAY, EQUITY_BOOK,
PROFILE_DECISION, PROFILE_OUTCOME, PROFILE_IDEA. ALT-ORB-01 keeps SIGNALS, DECISION and TRADE_OUTCOME.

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

Interactive docs (when `DOCS_ENABLED`): `/docs`, `/redoc`, `/openapi.json`. `POST /mcp` is the MCP
streamable-HTTP endpoint (not in OpenAPI; read scope to connect, in production agent, chief, chat reader
and holmesgpt principals only).

<!-- BEGIN GENERATED: endpoints -->
<!-- generated by scripts/gen_docs.py from the code — do not edit by hand -->
145 operations. Scope = `api.auth.required_scope` (`none` = no auth dependency); Roles = confined role principals allowed there (`api.auth.ROLE_ALLOWLISTS`). Endpoint-level checks (named principals, agent restrictions, environments) are described in the Security model. `/mcp` (MCP streamable HTTP) is mounted outside the OpenAPI routes.

| Method | Path | Scope | Roles | Summary |
|---|---|---|---|---|
| GET | `/health` | none |  | Unauthenticated liveness check — cheap: a SELECT 1 bounded to 2 seconds. |
| GET | `/health/trading-ready` | read |  | Deep trading-readiness check for autonomous paper execution. |
| GET | `/metrics` | read | monitoring | Endpoint that serves Prometheus metrics. |
| GET | `/v1/agent/evals` | read |  | Agent evaluation scorecard: finished runs grouped by skill, trigger, label and the reviewed skill's sha256 — verified rate, no-ops, average tokens and tool fai… |
| GET | `/v1/agent/findings` | read | issue-filer | Findings visible to the caller: a token with an ``environments`` list sees only findings from records in those environments or public ones. |
| GET | `/v1/agent/findings/escalations` | read | issue-filer | Defects eligible for automatic escalation that have no issue yet, with the issue title / body / labels rendered from server-side evidence (agent_tier/escalatio… |
| GET | `/v1/agent/findings/{finding_id}` | read | issue-filer |  |
| POST | `/v1/agent/findings/{finding_id}/issue-filed` | write | issue-filer | Record the GitHub issue filed for a defect finding (idempotent: a second call returns the stored issue with ``created: false``; a different issue → 409). |
| POST | `/v1/agent/findings/{finding_id}/issue-state` | write | issue-filer | Sync the issue's state. |
| POST | `/v1/agent/findings/{finding_id}/review` | admin |  |  |
| GET | `/v1/agent/roles/scorecard` | read |  | Per office role over the window: deliverables on time, verified rate, defects confirmed by automatic signals (admin reviews informational), experiment verdicts… |
| GET | `/v1/agent/runs` | read | run-reader | Runs visible to the caller: a token with an ``environments`` list sees only runs whose account environment is in it (ENVIRONMENT_FORBIDDEN for other environmen… |
| POST | `/v1/agent/runs` | admin |  |  |
| GET | `/v1/agent/runs/{run_id}` | read | run-reader |  |
| GET | `/v1/agent/status` | read | holmesgpt | Agent-tier liveness: configuration, gateway reachability (cached probe of GET {AGENT_URL}/v1/models), the active run. |
| GET | `/v1/agent/value` | read |  | Value report over the runs / findings / experiments the caller may see (token ``environments`` list honoured, like every other read). |
| POST | `/v1/analytics/execution` | read |  | Compute execution quality metrics and optional pre-trade market impact estimate. |
| GET | `/v1/analytics/intelligence-gate` | read |  | Does the AI intelligence gate improve results versus trading without it? |
| GET | `/v1/analytics/levers` | read | experiment-promoter | The AI lever registry: every way alt-agi changes an ALT-ORB-01 entry, its bound, its observed mode, and whether it helps — measured per lever from the worker's… |
| POST | `/v1/analytics/levers/skip-replays` | read | experiment-runner |  |
| POST | `/v1/analytics/market` | read |  | Compute market regime features from supplied observations. |
| POST | `/v1/analytics/performance` | read |  | Compute performance statistics from closed trade records and optional return series. |
| POST | `/v1/analytics/portfolio` | read |  | Compute portfolio exposure and concentration metrics. |
| POST | `/v1/analytics/ranking` | read |  | Rank candidates deterministically. |
| GET | `/v1/analytics/timeseries` | read |  | Session-level time-series of typed_output for dashboard charting. |
| GET | `/v1/audit/admin` | admin |  | Append-only audit trail of admin actions (newest first). |
| GET | `/v1/briefing` | read | holmesgpt, run-reader | The office briefing: decisions (stable id, what, why, deadline, safe default = do nothing, links), the session's deliverables on time / late / missed / pending… |
| POST | `/v1/copilot/requests` | write |  |  |
| GET | `/v1/copilot/requests/{request_id}` | read |  |  |
| POST | `/v1/db/backup` | admin |  | Create a consistent backup now (CHECKPOINT + EXPORT DATABASE, Parquet). |
| GET | `/v1/db/backups` | admin |  |  |
| POST | `/v1/db/checkpoint` | admin |  | Force DuckDB checkpoint — flush and write a fully consistent checkpoint file. |
| POST | `/v1/db/purge` | admin |  | Purge expired and fixture data beyond retention windows. |
| GET | `/v1/db/stats` | read |  | Database health statistics — row counts, file size, alert status, retention config. |
| GET | `/v1/experiments` | read | experiment-runner |  |
| POST | `/v1/experiments` | write |  |  |
| GET | `/v1/experiments/catalog` | read | experiment-promoter, experiment-runner | The current parameter catalog (``catalog: null`` when none is published yet — then no variant is runnable) and the agent queue state. |
| PUT | `/v1/experiments/catalog` | write | experiment-runner |  |
| POST | `/v1/experiments/claim` | write | experiment-runner | Optional body ``{"phases": [...]}``: the phases this runner can run. |
| GET | `/v1/experiments/promotions` | read | experiment-promoter, experiment-runner | PROMOTABLE / PR_OPENED experiments with everything a promotion PR needs: the exact overrides, the catalog's current values, the plan, both results (per-arm met… |
| GET | `/v1/experiments/reversals` | read | experiment-promoter, experiment-runner | REVERSAL_PROPOSED / REVERSAL_PR_OPENED experiments (v1.7) with everything a revert PR needs: the promoted values to revert, the old values to restore, the prom… |
| GET | `/v1/experiments/{experiment_id}` | read | experiment-promoter, experiment-runner |  |
| POST | `/v1/experiments/{experiment_id}/promotion` | admin |  | Admin override (admin scope, admin_audit_log): REJECTED only. |
| POST | `/v1/experiments/{experiment_id}/promotion-pr` | write | experiment-promoter |  |
| POST | `/v1/experiments/{experiment_id}/promotion-status` | write | experiment-promoter |  |
| GET | `/v1/experiments/{experiment_id}/proof` | read | experiment-promoter, experiment-runner | The experiment's proof card — read-only and deterministic (no LLM): stored lifecycle, plan, runner results (same visibility rule as GET /v1/experiments/{id}),… |
| POST | `/v1/experiments/{experiment_id}/results` | write |  |  |
| POST | `/v1/experiments/{experiment_id}/reversal-pr` | write | experiment-promoter | Promoter only: REVERSAL_PROPOSED → REVERSAL_PR_OPENED (the revert PR it opened). |
| POST | `/v1/experiments/{experiment_id}/reversal-status` | write | experiment-promoter | Promoter only: revert PR merged → REVERTED; closed unmerged → MONITORING resumes. |
| POST | `/v1/experiments/{experiment_id}/runner-failure` | write | experiment-runner |  |
| POST | `/v1/experiments/{experiment_id}/runner-result` | write | experiment-runner |  |
| POST | `/v1/import/backend` | admin |  | Import snapshots from the configured backend intelligence export interface. |
| GET | `/v1/intelligence` | read |  | Current intelligence for a scope (isolation, expiry and supersession applied). |
| POST | `/v1/intelligence` | write |  |  |
| GET | `/v1/intelligence/export` | read |  | Bulk export of intelligence records as JSONL or JSON for offline analysis. |
| GET | `/v1/intelligence/generating` | read |  | Active intelligence generation entries — records currently being produced. |
| GET | `/v1/intelligence/history` | read |  | Historical audit retrieval — ignores expiry and supersession; environment isolation applies. |
| GET | `/v1/intelligence/skill-coverage` | read |  | DuckDB analytical: skill record counts and first/last run times for a strategy. |
| GET | `/v1/intelligence/{intelligence_id}` | read | run-reader |  |
| GET | `/v1/lab/ideas` | read |  |  |
| POST | `/v1/lab/ideas` | write |  |  |
| GET | `/v1/lab/ideas/{idea_id}` | read |  |  |
| PUT | `/v1/lab/ideas/{idea_id}` | write |  |  |
| POST | `/v1/lab/ideas/{idea_id}/reported` | write |  |  |
| POST | `/v1/lab/ideas/{idea_id}/research` | write |  |  |
| POST | `/v1/lab/ideas/{idea_id}/spec` | write |  |  |
| GET | `/v1/lab/knowledge` | read | experiment-runner |  |
| PUT | `/v1/lab/knowledge` | write | experiment-runner |  |
| GET | `/v1/lab/reports/pending` | read |  |  |
| GET | `/v1/lab/specs` | read | experiment-runner |  |
| POST | `/v1/lab/specs/{spec_id}/build` | write | experiment-runner |  |
| POST | `/v1/lab/specs/{spec_id}/issue` | write | experiment-runner |  |
| POST | `/v1/lab/trials/claim` | write | experiment-runner |  |
| POST | `/v1/lab/trials/{trial_id}/results` | write | experiment-runner |  |
| GET | `/v1/market-data/catalyst-vetoes` | read |  | Intraday catalyst veto for the ORB worker's remaining candidates: SEC filings accepted since the previous session's close that make a long breakout a bad bet (… |
| GET | `/v1/market-data/daily` | read |  | Daily OHLCV bars from Yahoo Finance for market regime inputs. |
| GET | `/v1/market-data/earnings-calendar` | read |  | Earnings calendar for symbols via Yahoo Finance. |
| GET | `/v1/market-data/economic-calendar` | read |  | Upcoming scheduled macro events from official public calendars. |
| GET | `/v1/market-data/eligibility` | read |  | Per-symbol tradability: trade-halt status, splits/dividends near the session (split within ±2 sessions → ineligible: it distorts ATR/RVOL), liquidity tier from… |
| GET | `/v1/market-data/etf-flow` | read |  | Institutional ETF flow from TickerTrace — daily holding changes across 71 active ETFs. |
| GET | `/v1/market-data/event-calendar` | read |  | Macro events (FOMC, CPI, PPI, NFP, retail sales, GDP, PCE), OPEX / triple witching / index rebalances, NYSE early closes and scan-symbol earnings timing (BMO /… |
| GET | `/v1/market-data/gap-scanner` | read |  | Gap scanner using TradingView screener — stocks gapping up with elevated relative volume. |
| GET | `/v1/market-data/intraday` | read |  | Intraday OHLCV bars from Yahoo Finance. |
| GET | `/v1/market-data/news` | read |  | Financial news for symbols: Marketaux when configured, else the Yahoo headline RSS fallback. |
| GET | `/v1/market-data/regime-inputs` | read |  | Pre-formatted SPY + QQQ + VIX inputs for POST /v1/analytics/market. |
| GET | `/v1/market-data/sec-filings` | read |  | Recent SEC filings for a symbol via EDGAR. |
| GET | `/v1/market-data/sector-uptrend` | read |  | Structural market breadth: % of 15 sector ETFs in confirmed uptrend (Price > SMA50 > SMA200). |
| GET | `/v1/onboarding` | read |  | What alt-agi does and never does, the interview questions, and every approach — in a fixed order, never ranked or filtered for a person. |
| GET | `/v1/ops/alerts` | read | holmesgpt | Stored ops alerts + monitoring heartbeat for the UI. |
| POST | `/v1/ops/alerts/webhook` | write | monitoring | Alertmanager webhook receiver (``webhook_configs``, payload version "4"). |
| POST | `/v1/ops/alerts/worker` | read |  | Worker alert (alt-backend ``app/alerting.py`` Slack-compatible JSON: ``text``, ``event``, ``severity``, ``environment`` + stringified extra fields such as ``sy… |
| GET | `/v1/ops/freshness` | read | holmesgpt | Which expected premarket records exist for the session and whether they met their deadlines. |
| GET | `/v1/persons/me` | read |  | The person the caller's principal acts for, and their pots (404 when none). |
| GET | `/v1/persons/me/approvals` | read |  | Approval health: chat actions, explicit cards approved vs declined (or not written), implicit entries and undos, and whether every card is being approved (rubb… |
| GET | `/v1/persons/me/changes` | read |  | The caller's person's change cards (notes included), newest first. |
| POST | `/v1/persons/me/changes/confirm` | write |  | Your rules still hold as written: today becomes the pot's rules_confirmed_on (implicit tier). |
| POST | `/v1/persons/me/changes/decision` | write |  | Journal what you did or declined (implicit tier: undo within 24 h). |
| POST | `/v1/persons/me/changes/holdings` | write |  | Change positions / cash, add fills in your pot's book (explicit tier). |
| POST | `/v1/persons/me/changes/idea` | write |  | Write, replace or close the idea for one symbol (explicit tier). |
| POST | `/v1/persons/me/changes/note` | write |  | A note in your own words on a pot (implicit tier: undo within 24 h). |
| POST | `/v1/persons/me/changes/pot` | write |  | Create an advisory pot you own from an approach on the onboarding menu (explicit tier). |
| POST | `/v1/persons/me/changes/profile` | write |  | Change rules / the label of an advisory pot you own (explicit tier). |
| POST | `/v1/persons/me/changes/undo` | write |  | Undo a journal decision within 24 h (its snapshot is quarantined, kept for audit). |
| GET | `/v1/persons/me/decision-check` | read |  | Before you decide: your pot's rules on the book as it would be after this trade, against fetched facts — what it would change. |
| GET | `/v1/persons/me/habits` | read |  | Targeted feedback from your pot's own records: holding times of winners vs losers, turnover, and each rule's results while it was breached vs not. |
| GET | `/v1/persons/me/overview` | read |  | All your advisory pots together: combined holdings (a name in several pots), each pot's value, and the drawdown trigger you stated next to what your holdings d… |
| GET | `/v1/persons/{person_id}` | read |  | A person and their pots (an admin, or a principal that acts for that person). |
| PUT | `/v1/persons/{person_id}` | write |  | Create or replace a person (admin). |
| GET | `/v1/pipeline/runs` | read |  | Full run history (last 100 runs, in-memory — resets on restart). |
| GET | `/v1/pipeline/status` | read | holmesgpt | Current pipeline status and recent run history. |
| POST | `/v1/pipeline/trigger` | admin |  | Manually trigger the pipeline for a session date. |
| GET | `/v1/premarket-scan` | read |  | Return today's pre-market scan candidates as a flat list. |
| GET | `/v1/product/proposals` | read |  | Product proposals, newest first, with grounding, duplicates, the owner's decision and the outcome. |
| GET | `/v1/product/proposals/{proposal_id}` | read |  | One product proposal with its ledger state. |
| POST | `/v1/product/proposals/{proposal_id}/decision` | write |  | The owner's decision on an OPEN or PARKED proposal: approve, park or reject, with a reason. |
| POST | `/v1/product/proposals/{proposal_id}/release` | write |  | Mark an APPROVED proposal released; its outcome verdict follows once the measure's window has passed. |
| GET | `/v1/product/signals` | read |  | Product discovery signals over the window, each grouped by a stable key with counts and record ids. |
| GET | `/v1/profiles` | read |  | ALT-ORB-01 (builtin gate) and the stored advisory profiles. |
| GET | `/v1/profiles/reviews` | read | run-reader | Every advisory pot's stored checks over the window and whether its review ran — ``due`` lists the pots whose latest check is not clean and not yet reviewed (th… |
| GET | `/v1/profiles/templates` | read |  | The persona templates a profile starts from, with example rules. |
| GET | `/v1/profiles/{strategy_id}` | read |  | The profile and, for an advisory profile, that session's ProfileCheck (when the caller may read it). |
| PUT | `/v1/profiles/{strategy_id}` | write |  | Create or replace an advisory profile from a template and its rules (201-like ``created``). |
| PUT | `/v1/profiles/{strategy_id}/channel` | read | run-reader | Record an advisory pot's chat channel (the alt-infra bridge only: RUN_READER_PRINCIPALS; anyone else, admins included, 403). |
| POST | `/v1/profiles/{strategy_id}/check` | admin |  | Run this advisory profile's check now (admin). |
| GET | `/v1/quarantine/log` | read |  | List all quarantined records for audit. |
| POST | `/v1/quarantine/snapshots/{snapshot_id}` | admin |  | Reclassify a snapshot as QUARANTINED_FIXTURE with an auditable reason. |
| POST | `/v1/risk/halt` | admin |  | Set or clear the trading halt flag (admin scope; persisted; audited). |
| GET | `/v1/risk/halt-events` | read |  | Append-only history of HALT / REINSTATE actions (newest first). |
| GET | `/v1/risk/position-size` | read |  | ATR-based Kelly position sizing capped at max_fraction of equity. |
| POST | `/v1/risk/reinstate` | admin |  | Clear the trading halt (admin scope; persisted; audited). |
| GET | `/v1/risk/status` | read |  | Trading halt signal — poll this before entering any position. |
| GET | `/v1/session/dates` | read |  | List session dates that have intelligence records — use to populate a date picker. |
| GET | `/v1/session/events/stats` | read |  | SSE event bus statistics — active subscriber connections and ring buffer state. |
| GET | `/v1/session/history` | read |  | Same shape as /today but for any past session date. |
| GET | `/v1/session/stream` | read |  | Server-Sent Events stream for real-time session updates. |
| GET | `/v1/session/today` | read | holmesgpt | Single-call session dashboard for a UI. |
| GET | `/v1/session/{session_date}/explanations` | read |  | "Explain my day": the latest VERIFIED session-debrief's per-trade explanations. |
| GET | `/v1/skills` | read |  |  |
| GET | `/v1/skills/{name}` | read |  |  |
| GET | `/v1/snapshots` | read |  | List snapshots (newest recorded first) with environment isolation. |
| POST | `/v1/snapshots` | write |  |  |
| GET | `/v1/snapshots/{snapshot_id}` | read |  |  |
| GET | `/v1/strategies` | read |  | Every strategy on the shelf with its stage (research → backtest → paper → live) and a plain summary. |
| GET | `/v1/strategies/{strategy_id}` | read |  | The strategy's tear sheet: configuration, backtest (in / out of sample, replication), forward record, the AI layer's measured value, the improvement loop, and… |
| PUT | `/v1/strategies/{strategy_id}/live-criteria` | write |  | Set the person's own paper -> live criteria for this strategy (a UI principal or an admin, never an agent). |
<!-- END GENERATED: endpoints -->

Every `/v1/market-data/*` response carries `data_errors [{provider, kind, retryable, message}]` and
`data_status` (ok|partial|unavailable). A provider failure is a data gap, never "no news / no movers";
failures are negative-cached (45 s, or 5 min / Retry-After for rate limits).

---

## Worker contract (alt-backend)

Every caller of alt-agi (worker, experiment runner / promoter, alt-ui, Hermes, monitoring, host
jobs) and everything alt-agi runs by itself: `docs/reference/integrations.md` (CI-checked against the
API).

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
runs, tokens, gateway up, tier required, findings
(total, oldest open age), scheduled run missing/failed, value verdict, confirmed defects, escalations
pending / oldest pending age; ops alerts firing by severity, monitoring heartbeat age.

**Alerts** (details: `docs/reference/metrics-and-alerts.md`):

<!-- BEGIN GENERATED: alerts -->
<!-- generated by scripts/gen_docs.py from the code — do not edit by hand -->
`deploy/alerts/alt-agi.rules.yml` (23 alerts):

| Group | Alert | Severity | Summary |
|---|---|---|---|
| alt-agi-pipeline | `AltAgiPipelineErrorStreak` | critical | alt-agi snapshot skill chain failed {{ $value }} times in a row |
| alt-agi-pipeline | `AltAgiPipelineJobFailing` | warning | alt-agi pipeline job {{ $labels.task }} keeps failing |
| alt-agi-pipeline | `AltAgiFreshnessMonitorStale` | warning | alt-agi freshness monitor has not run for 5 minutes |
| alt-agi-premarket-freshness | `AltAgiPremarketScanMissing` | critical | No premarket scan by 09:28 ET |
| alt-agi-premarket-freshness | `AltAgiLateRescanMissing` | warning | No late (09:15+) premarket re-scan by 09:28 ET |
| alt-agi-premarket-freshness | `AltAgiPremarketRegimeMissing` | critical | No premarket market regime by 08:55 ET |
| alt-agi-premarket-freshness | `AltAgiEventCalendarMissing` | warning | No EventCalendar by 09:00 ET |
| alt-agi-premarket-freshness | `AltAgiRankingMissingAfterSnapshot` | critical | CandidateRanking missing >5 min after a CANDIDATES snapshot |
| alt-agi-premarket-freshness | `AltAgiSessionRankingMissing` | critical | No CandidateRanking for the session by 09:45 ET |
| alt-agi-premarket-freshness | `AltAgiPremarketRecordDegraded` | info | {{ $labels.type }} arrived late or only as INSUFFICIENT_DATA |
| alt-agi-providers | `AltAgiProviderDown` | warning | Public data provider {{ $labels.provider }} failing for 1h |
| alt-agi-storage-risk | `AltAgiDbRowThreshold` | warning | DuckDB table {{ $labels.table }} above ALT_AGI_DB_ALERT_ROW_THRESHOLD |
| alt-agi-storage-risk | `AltAgiDbVolumeNearlyFull` | warning | alt-agi DuckDB volume nearly full (file > 80% of volume or < 10% free) |
| alt-agi-storage-risk | `AltAgiPurgeFailing` | warning | alt-agi scheduled retention purge failed or was skipped (no backup today) |
| alt-agi-storage-risk | `AltAgiKillSwitchHalted` | critical | alt-agi kill switch is HALTED — strategy engines must not enter positions |
| alt-agi-storage-risk | `AltAgiBackupStale` | warning | alt-agi DuckDB backup older than 26h and the last scheduled backup did not complete |
| alt-agi-storage-risk | `AltAgiBackupNeverCompleted` | warning | Scheduled backups are enabled but no completed backup exists |
| alt-agi-agent-tier | `AltAgiAgentScheduledRunMissing` | warning | Scheduled agent run {{ $labels.skill }} has not started today |
| alt-agi-agent-tier | `AltAgiAgentScheduledRunFailed` | warning | Today's scheduled agent run {{ $labels.skill }} did not finish verified |
| alt-agi-agent-tier | `AltAgiAgentGatewayDown` | critical | Agent gateway unreachable for 15 minutes |
| alt-agi-agent-tier | `AltAgiAgentFindingsUnreviewed` | warning | Agent findings unreviewed for more than 7 days |
| alt-agi-agent-tier | `AltAgiAgentEscalationsNotFiled` | warning | Auto-escalated agent defects not filed as GitHub issues for more than 24h |
| alt-agi-agent-tier | `AltAgiAgentNoValueYet` | info | Agent tier has shown no automatically confirmed value after the assessment window |
<!-- END GENERATED: alerts -->

**Kill switch:** `/v1/risk/status|halt|reinstate|halt-events`, persisted in DuckDB and restored at
startup; a consumer should treat any non-200 as HALTED. **No consumer reads it today**: the alt-backend
worker uses its own kill switch (verified 2026-12-19, `docs/reference/integrations.md`).

**Deployment.** alt-agi is **source code only**; everything about running it lives in the private ops
repository **rrbanda/alt-infra** (pinned image digests with provenance verification, a boot test of the
exact digest with the rendered config, deploys refused during market hours 07:30–16:15 ET weekdays,
vault secrets, the Hermes / engineer pods, host jobs). alt-infra consumes app-owned content from
the PINNED image, never a hand copy: `python -m alt_agi export-hermes-config DEST`,
`export-alert-rules DEST` (DEST/alt-agi.rules.yml), `export-issue-filer DEST` (DEST/file_agent_issues.py,
stdlib + the host's gh) and `hermes-cron-sync`. A guard test (`tests/contract/test_source_only.py`)
keeps deploy files out of this repo. Local development stack, smoke test and deployment docs: rrbanda/alt-infra
(`dev/alt-agi/`, `scripts/smoke_test.sh`, `ops/`). Images:
`ghcr.io/rrbanda/alt-agi`, `ghcr.io/rrbanda/alt-backend-reader`; Hermes
`docker.io/nousresearch/hermes-agent@sha256:26b503759c276c8cfee55026e47d3153226f9c82ee6d5eec9c6be4ec4e79588a`
(v1.0.5; the profile's `_config_version: 59` matches — bump both together). Hermes env:
`API_SERVER_ENABLED=true`, `API_SERVER_KEY` (= `ALT_AGI_AGENT_API_KEY`), `ALT_AGI_MCP_URL`,
`ALT_AGI_HERMES_TOKEN` (plaintext of the `hermes` `["write"]` entry); profile mounted at
`/opt/data/config.yaml` with terminal/code/file/web and skills toolsets disabled and the MCP server at
`trust: full`. Operations: rrbanda/alt-infra (`ops/DEPLOYMENT.md`).

---

## Running tests

```bash
uv run pytest tests/unit tests/contract tests/integration tests/workflows tests/golden -q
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
- Do not give the public Hermes profile a token that can read paper/live data, and do not turn
  `AGENT_MEMORY_ENABLED` off while the profiles have memory on. Memory is never evidence.
- Do not give alt-agi a GitHub token or let automation merge promotion / revert PRs.
- Do not share the trading PostgreSQL database or import alt-backend Python modules — HTTP only.
- Do not submit broker orders or modify the trading strategy from alt-agi.
- Do not run more than one alt-agi process (or uvicorn worker) against the same DuckDB file.
- Do not call yfinance, SEC EDGAR, Marketaux or the Yahoo RSS from outside alt-agi — use `/v1/market-data/*`.
- Do not let fallback (Yahoo RSS) news drive the catalyst decision until its `news_shadow_*` record shows it helps.
- Do not edit `_SCHEMA` or hand-edit `metadata.schema_version` — add a migration.
- Do not DELETE from DuckDB tables directly — use `POST /v1/db/purge` (`dry_run=true` first).
- Do not set the worker to `active_paper` until shadow mode has validated the deterministic pipeline.
