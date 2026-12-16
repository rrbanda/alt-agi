# alt-agi — Altoguarda Agentic Intelligence Engine

> Typed, evidence-backed intelligence for any algorithmic trading strategy across Paper and Live environments.

---

## What it does

alt-agi sits between your trading observations and your trading decisions. It receives raw observations (market data, candidate lists, executions, performance) and produces **typed intelligence records** that decision systems can consume — without ever submitting orders itself.

```
Trading backend                alt-agi                      Decision system
─────────────────    →    ─────────────────────    →    ──────────────────────
Candidates frozen         Market regime assessed          Gate activates or not
Executions complete       Catalysts classified            Attribution recorded
Session closes            Rankings produced               Hypothesis generated
                          Performance evaluated
```

The key property: **every intelligence record has a traceable evidence chain.** Each assessment cites which data sources it came from, when they were observed, and which analytics computed them. This makes decisions auditable and reproducible.

---

## Two tiers of intelligence

alt-agi separates intelligence into two tiers that work together:

### Tier 1 — Deterministic (always fires, no LLM)

Pure math and rule-based classification. Always available. Always fast (~25 seconds). No external AI dependency.

| What it computes | How |
|---|---|
| Market regime (BULLISH/BEARISH/NEUTRAL, TRENDING/RANGING, LOW/NORMAL/HIGH vol) | SPY 10-day returns + breadth + VIX from Yahoo Finance → threshold rules |
| Catalyst classification (CONFIRMED, CONFLICTING, NONE_FOUND per symbol) | SEC EDGAR 8-K/10-Q filings → earnings proximity rule (within 2 days → CONFLICTING) |
| Candidate ranking (contextual rank order with feature contributions) | Relative volume + OR volume + ATR + catalyst boost → weighted scoring |
| Risk metrics (Sortino, Calmar, VaR, Information Ratio) | Decimal-precision math on return series |
| FTD + Distribution Day count | O'Neil follow-through day detection and 25-session distribution day count on OHLCV bars |
| GARCH forward vol forecast | GARCH(1,1) + Student-t 1-5 day forward volatility (complements backward realized vol) |
| Sector uptrend participation | % of 15 sector ETFs with Price > SMA50 > SMA200 (structural breadth beyond SPY counts) |
| Institutional ETF flow | TickerTrace: daily holding changes across 71 actively-managed ETFs — 1-day lag vs 90-day 13F |
| TradingView gap scanner | Stocks gapping >N% with elevated relative volume — direct ORB candidate pre-filter |

Records published by the deterministic tier are labelled `model_id: "deterministic"` and can be superseded by the LLM tier.

### Tier 2 — Agentic (Hermes, LLM-powered, optional)

The Hermes agent (NousResearch `nousresearch/hermes-agent:stable`) reads SEC filing content, interprets news articles, and reasons over patterns in performance history. It publishes richer intelligence records that supersede the deterministic floor via `supersedes_id`.

Hermes never imports Python from alt-agi. It calls the REST API via `execute_code` with httpx — fully decoupled. No MCP adapter. No custom tool wrappers.

| What Hermes adds | Why deterministic can't do it |
|---|---|
| "This 8-K is an earnings miss, not a buyback" | Requires reading filing text |
| "Breadth is elevated today due to OPEX, not genuine demand" | Requires contextual judgment |
| "Win rate dropped 12pp when VIX > 22" | Requires cross-session pattern reasoning |
| Hypotheses with predeclared acceptance criteria | Requires structured scientific reasoning |

### How the two tiers interact

```
09:35:30 ET — CANDIDATES snapshot published
      ↓
Deterministic pipeline (always, ~25s):
  market-regime + catalyst-research (parallel) → opportunity-ranking
  → CandidateRanking stored, model_id="deterministic"
      ↓
✅ Intelligence gate can now activate (gate never fails open)
      ↓ (optional, non-blocking)
Hermes (async, 2-5 min):
  Loads market-regime skill → reads SEC filings → reasons with LLM
  → publishes richer records with supersedes_id pointing to deterministic ones
  → gate uses LLM-enhanced intelligence on next reconciliation tick
```

### Architecture overview

```mermaid
graph TD
    A[Trading Backend] -->|POST snapshots/executions| B[alt-agi REST API :8090]
    B --> C[(DuckDB /data/intelligence.duckdb)]
    B -->|analytics| D[Deterministic Pipeline]
    D --> C
    E[Hermes Agent / Any LLM] -->|execute_code + httpx| B
    B -->|GET intelligence| F[Strategy Engine]
    B -->|SSE /v1/session/stream| G[Dashboard UI]
    H[Yahoo Finance / SEC / Marketaux] -->|market-data proxy| B
    B -->|POST webhooks| I[Webhook Consumers]
```

---

## Key features

### Intelligence provenance and isolation

Every record carries a full `StrategyContext`:
- `strategy_id` + `strategy_version` + `config_digest` — exact strategy scope
- `environment` (`paper` / `live`) — strict isolation enforced at retrieval
- `source_type` — provenance tier for every observation

**Source type isolation rules:**
- `LIVE_ACTUAL` intelligence is only consumable when `environment=live` — Paper data never contaminates Live decisions
- `PAPER_ACTUAL` intelligence is only consumable when `environment=paper`
- `PUBLIC_OBSERVATION` (market regime, catalysts from public data) is shareable across all environments
- `SYNTHETIC_FIXTURE` and `QUARANTINED_FIXTURE` are always excluded from operational retrieval

### Structured output validation

Every `POST /v1/intelligence` with a typed output is validated against the declared Pydantic model at write time. A `MarketRegimeAssessment` with an invalid `direction` value returns HTTP 422 with the specific field error — it is never stored silently malformed.

### Evidence chain

Every intelligence record includes an `evidence` list: each item records which data source was used, when it was observed, when it became available, and a content digest. This makes every assessment fully reproducible.

### Generation visibility

The `GET /v1/intelligence/generating` endpoint shows what intelligence is currently being produced (120s TTL). Decision systems can distinguish "CandidateRanking is being generated" from "it was never requested."

### Eight Hermes skills

| Skill | Typed output | Purpose |
|---|---|---|
| `market-regime` | `MarketRegimeAssessment` | Broad market direction, structure, volatility |
| `catalyst-research` | `CatalystAssessment` | Symbol-level SEC filings and news events |
| `opportunity-ranking` | `CandidateRanking` | Contextual rank with feature contributions |
| `portfolio-analysis` | `PortfolioContext` | Exposure, concentration, sector weights |
| `execution-analysis` | `ExecutionAnalysis` | Fill quality, slippage, latency |
| `performance-evaluation` | `PerformanceEvaluation` | Win rate, drawdown, Sortino, Calmar, VaR |
| `strategy-optimization` | `ExperimentSpecification` | Falsifiable improvement hypotheses |
| `quantitative-research` | `ExperimentResult` | Baseline vs variant comparison with limitations |

### Production-grade database

DuckDB embedded (single-writer, no separate server). Named Podman volume for persistence.
- Explicit `BEGIN/COMMIT/ROLLBACK` on all multi-statement operations
- Reconnect on transient `IOException` with one retry
- `POST /v1/db/purge` — parameterized retention windows, `dry_run=true` default
- `POST /v1/db/checkpoint` — explicit WAL flush
- `GET /v1/db/stats` — row counts, file size, alert threshold status

---

## Operational modes

| Mode | What runs | Gate behaviour |
|---|---|---|
| `PIPELINE_ENABLED=false` (default) | Nothing automatic | Always fails open — correct for shadow mode |
| `PIPELINE_ENABLED=true` | Deterministic pipeline | Gate fires in ~30s, `model_id=deterministic` |
| + `PIPELINE_HERMES_URL=<url>` | Pipeline + Hermes async | Gate fires in 30s; Hermes supersedes with LLM analysis |
| Hermes prompted manually | Hermes only | Gate gets LLM intelligence; timing unpredictable |

**Shadow mode** (recommended starting point): all candidates always watched, attribution recorded per signal, no intelligence required for execution. Use this to measure whether approved symbols outperform doubtful ones before enabling `active_paper`.

---

## Quick start

```bash
git clone https://github.com/rrbanda/alt-agi.git
cd alt-agi

podman compose -f compose.dev.yaml up -d
# PostgreSQL, migrations, alt-agi + alt-backend reader start

curl http://127.0.0.1:8090/health
# {"status":"ok","database":"ready","schema_version":"v1","db_engine":"duckdb"}
```

Interactive API explorer (live when running):
- **http://127.0.0.1:8090/redoc** — clean reference docs, all 56 endpoints including SSE schema
- **http://127.0.0.1:8090/docs** — Swagger UI, call endpoints from the browser
- **http://127.0.0.1:8090/openapi.json** — OpenAPI 3.1.0 spec for code generation

---

## Documentation

| Section | Description |
|---|---|
| [Quickstart](docs/quickstart.md) | Up and running in 5 minutes |
| [Architecture](docs/concepts/architecture.md) | Two-tier model, DuckDB constraints, data flow |
| [Intelligence lifecycle](docs/concepts/intelligence-lifecycle.md) | Publish → supersede → expire → purge |
| [Source isolation](docs/concepts/source-isolation.md) | LIVE_ACTUAL vs PAPER_ACTUAL vs PUBLIC_OBSERVATION |
| [Typed outputs](docs/concepts/typed-outputs.md) | All 16 output types with field reference |
| [Strategy integration guide](docs/guides/strategy-integration.md) | Connect any execution engine |
| [Dashboard integration guide](docs/guides/dashboard-integration.md) | SSE, timeseries, skill coverage |
| [Pipeline setup guide](docs/guides/pipeline-setup.md) | Autonomous pipeline + LLM provider config |
| [Skill development guide](docs/guides/skill-development.md) | Write custom Hermes skills |
| [Configuration reference](docs/reference/configuration.md) | All env vars with defaults |
| [API reference](docs/reference/api.md) | All 56 endpoints grouped by domain |
| [Error codes](docs/reference/error-codes.md) | HTTP status codes, validation envelope |
| [Production deployment](docs/deployment/production.md) | Podman Compose, TLS, backup |
| [Monitoring](docs/deployment/monitoring.md) | Prometheus, Grafana, alerting |

---

## Running tests

```bash
uv pip install -e ".[dev]"
uv run pytest tests/ -v
```

**252 tests pass, 0 failures:**

| Category | Count | What they test |
|---|---|---|
| `tests/contract/` | 57 | Pydantic validation, API contract enforcement, schema drift, skill structure |
| `tests/unit/` | 149 | Analytics math: ATR, RSI, MACD, Bollinger, Sortino, Calmar, VaR, IR, GARCH, FTD, distribution day, sector uptrend, Nemotron decision adapter, event bus |
| `tests/integration/` | 46 | Full API lifecycle, typed_output validation, superseded record filtering, purge deletion, session dashboard, db-admin, pipeline, market-data, SSE, CORS |

Tests use in-memory DuckDB — no external services required.

---

## API reference

All endpoints require `Authorization: Bearer <ALT_AGI_API_TOKEN>` (skipped in dev/test mode).

### Health

```bash
curl http://127.0.0.1:8090/health
# {"status":"ok","database":"ready","schema_version":"v1","db_engine":"duckdb"}
```

### Deterministic analytics (pure math — no LLM)

```bash
# Market regime inputs: SPY+QQQ+VIX from Yahoo Finance (PUBLIC_OBSERVATION)
curl -s "http://127.0.0.1:8090/v1/market-data/regime-inputs?days=10" \
  -H "Authorization: Bearer altagi-dev-token"
# → {"spy_returns":[...],"spy_realized_vol_annualized":"0.38...","spy_sma_50":null,
#    "spy_above_sma_200":true,"vix_latest_close":"18.4","source_type":"PUBLIC_OBSERVATION"}

# Market analytics from return series
curl -s -X POST http://127.0.0.1:8090/v1/analytics/market \
  -H "Authorization: Bearer altagi-dev-token" -H "Content-Type: application/json" \
  -d '{"spy_returns":[0.012,-0.004,0.019,0.009,-0.001],
       "advance":1800,"decline":900,"or_open":522.0,"prev_close":520.5}'
# → {"spy_realized_vol_annualized":"0.1340...","opening_gap":"0.00288...","breadth":{...}}

# Performance with extended risk metrics (pass returns[] to unlock Sortino/VaR/Calmar/IR)
curl -s -X POST http://127.0.0.1:8090/v1/analytics/performance \
  -H "Authorization: Bearer altagi-dev-token" -H "Content-Type: application/json" \
  -d '{"trades":[{"gross_pnl":"100","costs_known":false},{"gross_pnl":"-50","costs_known":false},
                  {"gross_pnl":"75","costs_known":false},{"gross_pnl":"-25","costs_known":false}],
       "equity_curve":[100000,105000,94500,110000],
       "returns":[0.012,-0.004,0.019,0.009,-0.001,0.015,-0.008,0.011,0.003,-0.006,
                  0.014,-0.002,0.008,0.016,-0.005,0.010,0.002,-0.009,0.013,-0.007,
                  0.011,-0.003,0.017,-0.001,0.008],
       "risk_free_rate":"0","periods_per_year":252}'
# → {"win_rate":"0.5","expectancy_gross":"25","sortino_ratio":"22.90...",
#    "historical_var_95":"0.008","calmar_ratio":"12.29...","max_drawdown":"0.1"}

# Market analytics with FTD + Distribution Day (pass bar_highs, bar_lows, bar_volumes)
curl -s -X POST http://127.0.0.1:8090/v1/analytics/market \
  -H "Authorization: Bearer altagi-dev-token" -H "Content-Type: application/json" \
  -d '{"spy_returns":[0.012,-0.004,0.019],"bar_closes":[...],"bar_highs":[...],"bar_lows":[...],"bar_volumes":[...]}'
# → {...,"follow_through_day":{"status":"RALLY_ATTEMPT","rally_day":3,"recent_low_index":12},
#         "distribution_day_count":{"verdict":"HEALTHY","distribution_days":1,"score":10}}

# Performance with GARCH forward vol (add forecast_horizon to get it)
curl -s -X POST http://127.0.0.1:8090/v1/analytics/performance \
  -H "Authorization: Bearer altagi-dev-token" -H "Content-Type: application/json" \
  -d '{"trades":[...],"returns":[...],"forecast_horizon":5}'
# → {...,"garch_forecast":{"available":true,"garch_vol_ann":"0.2841","garch_vol_pct":"28.41",
#                           "persistence":"0.9823","converged":true,"horizon_days":5}}

# SEC EDGAR filings (rate-throttled, 100ms between requests)
curl -s "http://127.0.0.1:8090/v1/market-data/sec-filings?symbol=NVDA&forms=8-K&max_results=5" \
  -H "Authorization: Bearer altagi-dev-token"
# → {"available":true,"cik":"0001045810","filings":[{"accession_no":"...","filed_at":"2026-11-23"},...]}

# Institutional ETF flow — 71 actively-managed ETFs, 1-day lag (not 90-day 13F)
curl -s "http://127.0.0.1:8090/v1/market-data/etf-flow?symbol=NVDA" \
  -H "Authorization: Bearer altagi-dev-token"
# → {"available":true,"data":{...funds_buying:[],funds_selling:[],...},"source_type":"PUBLIC_OBSERVATION"}

curl -s "http://127.0.0.1:8090/v1/market-data/etf-flow?period=daily&limit=10" \
  -H "Authorization: Bearer altagi-dev-token"
# → {"available":true,"data":[{"ticker":"NVDA","funds_buying":4,"funds_selling":1,...},...]}

# TradingView gap scanner — ORB candidate pre-filter at market open
curl -s "http://127.0.0.1:8090/v1/market-data/gap-scanner?min_gap_pct=3&min_rvol=2&limit=20" \
  -H "Authorization: Bearer altagi-dev-token"
# → {"results":[{"symbol":"NVDA","gap_pct":4.2,"relative_volume":3.1,"rsi":62,"atr":4.8,...}],
#    "total_matching":47,"source_type":"PUBLIC_OBSERVATION"}

# Sector uptrend participation — structural market breadth
curl -s "http://127.0.0.1:8090/v1/market-data/sector-uptrend" \
  -H "Authorization: Bearer altagi-dev-token"
# → {"uptrend_pct":"73.3","verdict":"HEALTHY","confirmed_count":11,"total_sectors":15,
#    "sectors":{"XLK":"CONFIRMED_UPTREND","XLF":"CONFIRMED_UPTREND","XLU":"NO_UPTREND",...}}
```

### Intelligence store

```bash
# Publish a typed intelligence record (typed_output Pydantic-validated at write)
curl -s -X POST http://127.0.0.1:8090/v1/intelligence \
  -H "Authorization: Bearer altagi-dev-token" -H "Content-Type: application/json" \
  -d '{"intelligence_id":"regime-20261128-0935",
       "producer_run_id":"hermes-run-001",
       "skill_name":"market-regime","skill_version":"1.0.0",
       "model_id":"publishers/prelude-maas/models/glm-53-flash",
       "context":{"installation_id":"prod-01","environment":"paper","account_ref":"87a5...",
                  "strategy_id":"ALT-ORB-01","strategy_version":"1.0.0",
                  "config_digest":"abc123","data_feed":"iex","source_type":"PAPER_ACTUAL"},
       "input_snapshot_ids":["mkt-20261128-0935"],
       "as_of":"2026-11-28T09:35:00+00:00","valid_until":"2026-11-28T13:35:00+00:00",
       "status":"COMPLETE",
       "evidence":[{"evidence_id":"ev-01","source":"alt-agi-analytics",
                    "source_reference":"/v1/analytics/market",
                    "observed_at":"2026-11-28T09:35:00+00:00",
                    "available_at":"2026-11-28T09:35:00+00:00",
                    "description":"SPY 5-day realized vol 0.18 (confirmed closes)"}],
       "findings":[],"metrics":{"opening_gap":"0.003"},
       "typed_output":{"direction":"BULLISH","structure":"TRENDING","volatility":"NORMAL",
                       "methodology_id":"market-regime-v1","methodology_version":"1.0.0",
                       "observation_window_days":5,"quantitative_features":{},"evidence_ids":["ev-01"]},
       "typed_output_type":"MarketRegimeAssessment",
       "summary":"BULLISH TRENDING market, NORMAL volatility"}'
# → {"created":true,"intelligence_id":"regime-20261128-0935"}
# Invalid typed_output returns HTTP 422 with specific Pydantic field error

# List current intelligence (excludes expired and fixtures by default)
curl -s "http://127.0.0.1:8090/v1/intelligence?strategy_id=ALT-ORB-01&environment=paper&skill_name=market-regime" \
  -H "Authorization: Bearer altagi-dev-token"

# Check what's currently being generated
curl -s "http://127.0.0.1:8090/v1/intelligence/generating" \
  -H "Authorization: Bearer altagi-dev-token"
# → {"generating":[{"typed_output_type":"CandidateRanking","started_at":"...","producer":"pipeline-runner-01"}],"count":1}

# Skill run history
curl -s "http://127.0.0.1:8090/v1/intelligence/skill-coverage?strategy_id=ALT-ORB-01" \
  -H "Authorization: Bearer altagi-dev-token"
# → {"skills":[{"skill_name":"market-regime","record_count":23,"last_run":"..."}],...}
```

### Session dashboard (single call)

```bash
# Full session dashboard — one call replaces 6 separate calls for a UI
curl -s "http://127.0.0.1:8090/v1/session/today?strategy_id=ALT-ORB-01&environment=paper" \
  -H "Authorization: Bearer altagi-dev-token"
# → {"session_date":"2026-11-28","readiness":{"ranking_ready":false,"skills_complete":0},
#    "candidates":{"available":false},"skills":{"market-regime":{"has_record":false},...},
#    "pipeline":{"enabled":false,"total_runs":0},"db":{"intelligence_records":4}}

# SSE stream — real-time push events, no polling
# Browser JavaScript:
#   const es = new EventSource('/v1/session/stream?strategy_id=ALT-ORB-01',
#                              {headers: {Authorization: 'Bearer token'}})
#   es.addEventListener('pipeline_complete', e => updateDashboard(JSON.parse(e.data)))
#   es.addEventListener('intelligence_published', e => refreshSkillCard(JSON.parse(e.data)))

# Event types: intelligence_published, pipeline_started, pipeline_step_started,
#              pipeline_step_complete, pipeline_complete, pipeline_error, heartbeat (15s)
# Reconnect: pass Last-Event-ID to replay up to 50 buffered events
# Active connections: GET /v1/session/events/stats
curl -s "http://127.0.0.1:8090/v1/session/events/stats" \
  -H "Authorization: Bearer altagi-dev-token"
# → {"active_subscribers":2,"max_subscribers":100,"history_size":12,"history_max":50}
```

Every response includes `X-Request-ID` for log correlation. Pass your own ID:
```bash
curl -H "X-Request-ID: my-trace-id-001" http://127.0.0.1:8090/health
# Response header: X-Request-ID: my-trace-id-001
```

### Autonomous pipeline

```bash
# Pipeline status and config
curl -s http://127.0.0.1:8090/v1/pipeline/status \
  -H "Authorization: Bearer altagi-dev-token"
# → {"enabled":false,"total_runs":0,"config":{"poll_interval_seconds":30,"max_runtime_seconds":90}}

# Manual trigger (idempotent — safe to call multiple times)
curl -s -X POST "http://127.0.0.1:8090/v1/pipeline/trigger?session_date=2026-11-28" \
  -H "Authorization: Bearer altagi-dev-token"
# → {"triggered":true,"snapshots_found":1,"message":"Pipeline triggered — check /v1/pipeline/status"}

# Run history with per-step elapsed times
curl -s "http://127.0.0.1:8090/v1/pipeline/runs?limit=5" \
  -H "Authorization: Bearer altagi-dev-token"
# → {"runs":[{"status":"complete","elapsed_seconds":23.4,
#             "steps":{"market_regime":{"status":"ok"},"catalyst_research":{"status":"ok"},
#                      "opportunity_ranking":{"status":"ok","completeness":"COMPLETE"}}}]}
```

### Database administration

```bash
# Health: row counts, file size, alert status
curl -s http://127.0.0.1:8090/v1/db/stats -H "Authorization: Bearer altagi-dev-token"
# → {"tables":{"intelligence":1240,"snapshots":980,...},"file_size_mb":4.2,"has_alerts":false}

# Preview purge (dry_run=true is default — safe)
curl -s -X POST "http://127.0.0.1:8090/v1/db/purge?dry_run=true" \
  -H "Authorization: Bearer altagi-dev-token"
# → {"dry_run":true,"total_eligible":142,...}

# Commit purge + auto-checkpoint
curl -s -X POST "http://127.0.0.1:8090/v1/db/purge?dry_run=false" \
  -H "Authorization: Bearer altagi-dev-token"
```

### Quarantine

```bash
# Reclassify mislabeled data (audit preserved, excluded from retrieval)
curl -s -X POST "http://127.0.0.1:8090/v1/quarantine/snapshots/snap-id-here" \
  -H "Authorization: Bearer altagi-dev-token" -H "Content-Type: application/json" \
  -d '{"reason":"SEEDED_TEST_DATA","note":"Imported from test database"}'

curl -s http://127.0.0.1:8090/v1/quarantine/log -H "Authorization: Bearer altagi-dev-token"
```

---

### Risk endpoints (strategy engines)

```bash
# Kill switch — poll before entering any position
curl -s "http://127.0.0.1:8090/v1/risk/status" \
  -H "Authorization: Bearer altagi-dev-token"
# → {"trading_allowed":true,"halt_reason":null,"reinstated_at":null,"checked_at":"..."}

# ATR-based position sizing (Kelly-fraction limited)
curl -s "http://127.0.0.1:8090/v1/risk/position-size?symbol=NVDA&account_equity=50000&risk_pct=1&atr=12.5&entry_price=890.00" \
  -H "Authorization: Bearer altagi-dev-token"
# → {"symbol":"NVDA","max_shares":4,"max_notional":"3560.00","stop_distance":"12.50","risk_per_share":"12.50"}
```

### Bulk export and incremental sync

```bash
# Bulk export as JSONL for offline analysis (Pandas, notebooks, backtesting)
curl -s "http://127.0.0.1:8090/v1/intelligence/export?strategy_id=ALT-ORB-01&days=30" \
  -H "Authorization: Bearer altagi-dev-token" > intelligence.jsonl

# Incremental sync — only records updated since your last poll
curl -s "http://127.0.0.1:8090/v1/intelligence?strategy_id=ALT-ORB-01&updated_since=2026-11-28T09:00:00Z" \
  -H "Authorization: Bearer altagi-dev-token"
```

### Time-series for dashboards

```bash
# Market direction over the past 30 sessions — ready for charting
curl -s "http://127.0.0.1:8090/v1/analytics/timeseries?skill=market-regime&field=direction&strategy_id=ALT-ORB-01&days=30" \
  -H "Authorization: Bearer altagi-dev-token"
# → {"series":[{"date":"2026-11-01","value":"BULLISH"},{"date":"2026-11-04","value":"NEUTRAL"},...]}
```

### Intraday and calendar data

```bash
# 5-minute OHLCV bars (yfinance)
curl -s "http://127.0.0.1:8090/v1/market-data/intraday?symbol=SPY&interval=5m&days=2" \
  -H "Authorization: Bearer altagi-dev-token"

# Earnings calendar
curl -s "http://127.0.0.1:8090/v1/market-data/earnings-calendar?symbols=NVDA,AMD&days=14" \
  -H "Authorization: Bearer altagi-dev-token"

# Economic calendar (FOMC meetings, scheduled high-impact events)
curl -s "http://127.0.0.1:8090/v1/market-data/economic-calendar?days=30" \
  -H "Authorization: Bearer altagi-dev-token"
```

---

## Intelligence contracts

16 Pydantic models exported as JSON Schemas to `contracts/v1/` with SHA-256 hashes. Schema drift detected automatically by `tests/contract/test_schema_drift.py`.

Key typed output types:
- `MarketRegimeAssessment` — BULLISH/BEARISH/NEUTRAL + TRENDING/RANGING + LOW/NORMAL/HIGH vol
- `CatalystAssessment` — CONFIRMED/UNVERIFIED/CONFLICTING/NONE_FOUND per symbol with evidence
- `CandidateRanking` — contextual rank order, feature contributions, `candidate_content_digest`
- `TradeSignal` — entry price, stop loss, target, max position fraction, signal expiry
- `PositionSizeRecommendation` — per-symbol allocation, risk budget consumed, methodology
- `PortfolioContext` — exposure, concentration, sector weights, cash available
- `PerformanceEvaluation` — win rate, drawdown, Sortino, Calmar, VaR, IR
- `PremktScanResult` — pre-market gap scanner candidates with rank and eligibility
- `ExperimentSpecification` — falsifiable hypothesis with predeclared acceptance criteria
- `ExperimentResult` — baseline vs variant metrics with BAR_MODELED limitations documented

---

## Production deployment

```bash
cp .env.example .env
# Set: ALT_AGI_API_TOKEN, ALT_AGI_PIPELINE_ENABLED=true (when ready)
podman compose up -d alt-agi alt-backend
```

GHCR images built on every push to main:
- `ghcr.io/rrbanda/alt-agi:latest`
- `ghcr.io/rrbanda/alt-backend-reader:latest`

Hermes: `nousresearch/hermes-agent:stable` — no custom build. Profile config: `hermes-profiles/maas-test/config.yaml`.

---

## Configuration reference

```bash
# Core
ALT_AGI_API_TOKEN=altagi-...        # required in production
ALT_AGI_ENVIRONMENT=production      # production|development|test
ALT_AGI_PORT=8090
ALT_AGI_DB_PATH=/data/intelligence.duckdb

# External data (all optional — endpoints degrade gracefully)
ALT_AGI_BACKEND_BASE_URL=http://alt-backend:8000
ALT_AGI_BACKEND_READ_TOKEN=
SEC_EDGAR_USER_AGENT=yourapp/1.0 contact@example.com
MARKETAUX_API_TOKEN=

# UI / consumers
ALT_AGI_CORS_ORIGINS=*                     # restrict to specific origins in production — IMPORTANT
ALT_AGI_STRATEGY_ID=ALT-ORB-01            # used by Hermes skills and pipeline runner

# Autonomous pipeline (opt-in)
ALT_AGI_PIPELINE_ENABLED=false
ALT_AGI_PIPELINE_POLL_INTERVAL_SECONDS=30
ALT_AGI_PIPELINE_MAX_RUNTIME_SECONDS=90
ALT_AGI_PIPELINE_INSTALLATION_ID=pipeline-runner-01
# Optional Nemotron Decision model (catalyst classification inside deterministic tier)
ALT_AGI_PIPELINE_NEMOTRON_URL=
ALT_AGI_PIPELINE_NEMOTRON_CONFIDENCE_THRESHOLD=0.75

# LLM enhancement — any OpenAI-compatible provider (Hermes, OpenAI, Anthropic, Ollama)
ALT_AGI_LLM_PROVIDER=hermes        # hermes | openai | anthropic | ollama
ALT_AGI_LLM_API_URL=               # provider base URL (overrides provider default)
ALT_AGI_LLM_API_KEY=               # provider API key
ALT_AGI_LLM_MODEL=                 # model name (required for openai/anthropic/ollama)

# Data retention
ALT_AGI_INTEL_RETENTION_DAYS=90
ALT_AGI_SNAPSHOT_RETENTION_DAYS=90
ALT_AGI_FIXTURE_RETENTION_DAYS=7
ALT_AGI_DB_ALERT_ROW_THRESHOLD=100000
```

---

## Related repository

**alt-backend** (`github.com/rrbanda/alt-backend`) — the ALT-ORB-01 trading engine. Provides read-only Paper observation export and consumes intelligence via `app/services/intelligence_consumer.py` (shadow/active_paper modes). Never modified by alt-agi.
