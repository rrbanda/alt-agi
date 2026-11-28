# alt-agi — Altoguarda Agentic Intelligence Engine

> Typed, evidence-backed intelligence for any algorithmic trading strategy across Paper and Live environments.
> The Hermes agent reasons over trading observations and publishes structured intelligence.
> Any backend, UI, or worker consumes it via the same REST API.

---

## Purpose

alt-agi is a **generic intelligence layer** — not tied to any single strategy or execution environment. Any strategy (ALT-ORB-01, ALT-TREND-01, …) in any environment (paper, live) can publish observations and consume intelligence through the same API.

```
Trading backend (any strategy, paper or live)
  → observation snapshots (sessions, candidates, executions)
    → Hermes agent reasoning (market regime, catalyst analysis, candidate ranking)
      → typed intelligence records (DuckDB, scoped by strategy + environment)
        → REST API consumers: ORB worker, dashboard UI, backend services
          → intelligence-adjusted decisions (shadow, active_paper, or live modes)
```

alt-agi **never** submits orders, reads secrets, or touches the trading database directly.

---

## API explorer (live when running)

FastAPI generates interactive documentation automatically:

| URL | What it is |
|---|---|
| `http://127.0.0.1:8090/docs` | Swagger UI — explore and call every endpoint in the browser |
| `http://127.0.0.1:8090/redoc` | ReDoc — clean reference documentation |
| `http://127.0.0.1:8090/openapi.json` | OpenAPI 3.1.0 machine-readable spec |

Any UI, backend service, or code generator can consume the OpenAPI spec directly.

---

## Who can call this API

There is **one API** — any authorized consumer uses it identically with a Bearer token:

| Consumer | How it uses alt-agi |
|---|---|
| **Hermes agent** | Publishes intelligence via `POST /v1/intelligence` after reasoning over snapshots |
| **ORB worker / trading backend** | Reads current intelligence via `GET /v1/intelligence` to adjust decisions |
| **Dashboard / UI** | Reads intelligence, skill coverage, experiment results for display |
| **Backend services** | Calls `POST /v1/analytics/*` for deterministic math (no LLM required) |
| **Import job** | Calls `POST /v1/import/backend` to pull observations from alt-backend reader |

---

## How the agent calls this service

Hermes uses `execute_code` with httpx — no MCP adapter, no custom tool wrappers:

```python
import httpx, os, json
BASE = os.environ.get("ALT_AGI_API_URL", "http://127.0.0.1:8090")
HEADERS = {"Authorization": f"Bearer {os.environ.get('ALT_AGI_API_TOKEN','')}"}

# Run market analytics
analytics = httpx.post(f"{BASE}/v1/analytics/market",
    json={"spy_returns": [0.012, -0.004, 0.019], "advance": 1800, "decline": 900,
          "or_open": 522.0, "prev_close": 520.5},
    headers=HEADERS, timeout=15).json()

# Publish intelligence
result = httpx.post(f"{BASE}/v1/intelligence",
    json={"intelligence_id": "regime-20261128-0935", "skill_name": "market-regime", ...},
    headers={**HEADERS, "Content-Type": "application/json"}, timeout=30).json()
```

Skills define exactly which endpoints to call. See `skills/_shared/context.md`.

---

## Quick start (fresh machine, no existing credentials)

```bash
git clone https://github.com/rrbanda/alt-agi.git
cd alt-agi

podman compose -f compose.dev.yaml up -d
# PostgreSQL initialises, 67 migrations run, alt-agi + alt-backend reader start

# Verify (~30s):
curl http://127.0.0.1:8090/health
```

Expected: `{"status":"ok","database":"ready","schema_version":"v1","db_engine":"duckdb"}`

Default dev credentials (no `.env` needed):
- alt-agi API token: `altagi-dev-token`
- PostgreSQL roles created automatically with known dev passwords

---

## Running tests

```bash
uv pip install -e ".[dev]"
uv run pytest tests/ -v
```

**153 tests pass, 0 failures:**

| Category | Count | What they test |
|---|---|---|
| `tests/contract/` | 57 | Pydantic validation, API contract enforcement, schema drift detection, skill structure |
| `tests/unit/` | 67 | Analytics math: Wilder ATR, RSI, MACD, Bollinger Bands, ranking, Sortino, Calmar, VaR, IR |
| `tests/integration/` | 29 | Full API lifecycle with in-memory DuckDB, idempotency, fixture isolation, market-data, db-admin, pipeline |

Tests use in-memory DuckDB — no external services required. yfinance is optional; market-data endpoints degrade gracefully when unavailable.

---

## API reference

All endpoints require `Authorization: Bearer <ALT_AGI_API_TOKEN>` (except in test/development mode).

### Health

```bash
curl http://127.0.0.1:8090/health
# {"status":"ok","database":"ready","schema_version":"v1","db_engine":"duckdb"}
```

### Deterministic analytics (pure math — no LLM, always returns numbers)

```bash
# Market analytics: volatility, breadth, opening gap, intraday trend
curl -s -X POST http://127.0.0.1:8090/v1/analytics/market \
  -H "Authorization: Bearer altagi-dev-token" \
  -H "Content-Type: application/json" \
  -d '{"spy_returns":[0.012,-0.004,0.019,0.009,-0.001],
       "advance":1800,"decline":900,
       "or_open":522.0,"prev_close":520.5}'
# → {"spy_realized_vol_annualized":"0.1340...","opening_gap":"0.00288...","breadth":{...}}

# Candidate ranking
curl -s -X POST http://127.0.0.1:8090/v1/analytics/ranking \
  -H "Authorization: Bearer altagi-dev-token" \
  -H "Content-Type: application/json" \
  -d '{"candidates":[{"symbol":"AAPL","baseline_rank":1,"relative_volume":3.2,
                       "or_volume":450000,"atr":2.1,"catalyst_boost":0.15}],
       "weights":{"relative_volume":"1.0","or_volume":"0.5","catalyst_boost":"0.2"}}'
# → {"rankings":[{"symbol":"AAPL","contextual_rank":1,"feature_contributions":{...}}],...}

# Performance statistics — basic
curl -s -X POST http://127.0.0.1:8090/v1/analytics/performance \
  -H "Authorization: Bearer altagi-dev-token" \
  -H "Content-Type: application/json" \
  -d '{"trades":[{"gross_pnl":"100","costs_known":false},
                  {"gross_pnl":"-50","costs_known":false},
                  {"gross_pnl":"75","costs_known":false},
                  {"gross_pnl":"-25","costs_known":false}]}'
# → {"closed_trade_count":4,"win_rate":"0.5","expectancy_gross":"25",
#    "profit_factor":"2.333...","net_realized_pnl":null}
# Note: net_realized_pnl is null when costs_known=false — never coerced to zero

# Performance statistics — extended risk metrics (pass returns[] to unlock)
curl -s -X POST http://127.0.0.1:8090/v1/analytics/performance \
  -H "Authorization: Bearer altagi-dev-token" \
  -H "Content-Type: application/json" \
  -d '{"trades":[...],
       "equity_curve":[100000,105000,94500,110000],
       "returns":[0.012,-0.004,0.019,0.009,-0.001,0.015,-0.008,0.011,0.003,-0.006,
                  0.014,-0.002,0.008,0.016,-0.005,0.010,0.002,-0.009,0.013,-0.007,
                  0.011,-0.003,0.017,-0.001,0.008],
       "benchmark_returns":[...],
       "risk_free_rate":"0","periods_per_year":252}'
# → adds: "sortino_ratio":"22.90...", "historical_var_95":"0.008",
#         "calmar_ratio":"12.29...", "information_ratio":"8.02..."
# sortino: downside-only denominator (more appropriate than Sharpe for ORB's asymmetric profile)
# historical_var_95: 1-day loss exceeded only 5% of sessions (requires >=20 observations)
# calmar: annualized_return / max_drawdown — requires equity_curve or returns
# information_ratio: active_return / tracking_error vs benchmark (use shadow counterfactual)
```

### Market data (public, cached 5 minutes, no extra credentials)

```bash
# SPY+QQQ+VIX pre-formatted for the market-regime skill
# Breaks dependency on ORB worker submitting a MARKET snapshot first
curl -s "http://127.0.0.1:8090/v1/market-data/regime-inputs?days=10" \
  -H "Authorization: Bearer altagi-dev-token"
# → {"spy_returns":[...],"spy_realized_vol_annualized":"0.38...","spy_latest_close":"728.32",
#    "spy_sma_50":null,"spy_sma_200":null,"vix_latest_close":"...","source_type":"PUBLIC_OBSERVATION"}

# Daily OHLCV bars for any symbols (SPY, QQQ, IWM, VIX, or any ticker)
curl -s "http://127.0.0.1:8090/v1/market-data/daily?symbols=SPY,QQQ&days=10" \
  -H "Authorization: Bearer altagi-dev-token"
# → {"symbols":{"SPY":{closes,returns,realized_vol_annualized,sma_50,sma_200,...},...},
#    "source_type":"PUBLIC_OBSERVATION"}

# SEC EDGAR filings (rate-throttled, 100ms between requests)
curl -s "http://127.0.0.1:8090/v1/market-data/sec-filings?symbol=NVDA&forms=8-K&max_results=5" \
  -H "Authorization: Bearer altagi-dev-token"
# → {"available":true,"cik":"0001045810","filings":[{"accession_no":"0001045810-26-000090",...}],...}

# Financial news via Marketaux (requires MARKETAUX_API_TOKEN; graceful if absent)
curl -s "http://127.0.0.1:8090/v1/market-data/news?symbols=NVDA,AMD&max_articles=10" \
  -H "Authorization: Bearer altagi-dev-token"
# → {"available":false,"articles":[],"limitations":["MARKETAUX_API_TOKEN not configured..."]}
```

### Intelligence store

```bash
# Publish a snapshot (observation from Paper trading)
curl -s -X POST http://127.0.0.1:8090/v1/snapshots \
  -H "Authorization: Bearer altagi-dev-token" \
  -H "Content-Type: application/json" \
  -d '{"snapshot_id":"mkt-20261128-0935",
       "snapshot_type":"MARKET",
       "context":{"installation_id":"local-strategy-shadow",
                  "environment":"paper","account_ref":"87a55214-...",
                  "strategy_id":"ALT-ORB-01","strategy_version":"1.0.0",
                  "config_digest":"abc123","data_feed":"iex",
                  "source_type":"PAPER_ACTUAL"},
       "source_ref":"orb_sessions/session-id",
       "content_digest":"sha256-of-content",
       "observed_at":"2026-11-28T14:30:00+00:00",
       "available_at":"2026-11-28T14:30:00+00:00",
       "quality":"COMPLETE",
       "payload":{"spy_gap_pct":"0.003"}}'
# → {"created":true,"snapshot_id":"mkt-20261128-0935"}

# List snapshots
curl -s "http://127.0.0.1:8090/v1/snapshots?snapshot_type=MARKET&limit=5" \
  -H "Authorization: Bearer altagi-dev-token"

# Publish intelligence record
curl -s -X POST http://127.0.0.1:8090/v1/intelligence \
  -H "Authorization: Bearer altagi-dev-token" \
  -H "Content-Type: application/json" \
  -d '{"intelligence_id":"regime-20261128-0935",
       "producer_run_id":"hermes-run-001",
       "skill_name":"market-regime","skill_version":"1.0.0",
       "model_id":"publishers/prelude-maas/models/glm-53-flash",
       "context":{...same as snapshot context...},
       "input_snapshot_ids":["mkt-20261128-0935"],
       "as_of":"2026-11-28T09:35:00+00:00",
       "valid_until":"2026-11-28T13:35:00+00:00",
       "status":"COMPLETE",
       "evidence":[{"evidence_id":"ev-01","source":"alt-agi-analytics",
                    "source_reference":"/v1/analytics/market",
                    "observed_at":"2026-11-28T09:35:00+00:00",
                    "available_at":"2026-11-28T09:35:00+00:00",
                    "description":"Market analytics"}],
       "findings":[],"metrics":{"opening_gap":"0.003"},
       "typed_output":{"direction":"BULLISH","structure":"TRENDING",
                       "volatility":"NORMAL","methodology_id":"market-regime-v1",
                       "methodology_version":"1.0.0","observation_window_days":5,
                       "quantitative_features":{},"evidence_ids":["ev-01"]},
       "typed_output_type":"MarketRegimeAssessment",
       "summary":"BULLISH TRENDING market, NORMAL volatility"}'
# → {"created":true,"intelligence_id":"regime-20261128-0935"}

# List intelligence (operational — excludes fixtures and expired)
curl -s "http://127.0.0.1:8090/v1/intelligence?skill_name=market-regime&limit=5" \
  -H "Authorization: Bearer altagi-dev-token"

# Historical audit (all records, no filters)
curl -s "http://127.0.0.1:8090/v1/intelligence/history?limit=20" \
  -H "Authorization: Bearer altagi-dev-token"

# DuckDB analytical: skill coverage
curl -s "http://127.0.0.1:8090/v1/intelligence/skill-coverage?strategy_id=ALT-ORB-01" \
  -H "Authorization: Bearer altagi-dev-token"
# → {"skills":[{"skill_name":"market-regime","record_count":23,...}],...}
```

### Backend import

```bash
# Import Paper trading observations from alt-backend reader
# Requires ALT_AGI_BACKEND_BASE_URL and ALT_AGI_BACKEND_READ_TOKEN to be set
# Rejects test deployments (is_production_deployment must be true)
curl -s -X POST http://127.0.0.1:8090/v1/import/backend \
  -H "Authorization: Bearer altagi-dev-token" \
  -H "Content-Type: application/json" -d '{}'
# → {"imported":3,"skipped":0,"rejected":[],"total":3}
```

### Quarantine

```bash
# Reclassify mislabeled data as QUARANTINED_FIXTURE (audit preserved)
curl -s -X POST "http://127.0.0.1:8090/v1/quarantine/snapshots/snap-id-here" \
  -H "Authorization: Bearer altagi-dev-token" \
  -H "Content-Type: application/json" \
  -d '{"reason":"SEEDED_TEST_DATA: source_database=orb_test not production",
       "note":"Imported from test database, not from production"}'

# View quarantine audit log
curl -s http://127.0.0.1:8090/v1/quarantine/log \
  -H "Authorization: Bearer altagi-dev-token"
```

### Database administration

```bash
# Database health — row counts per table, file size, alert status, retention config
curl -s http://127.0.0.1:8090/v1/db/stats \
  -H "Authorization: Bearer altagi-dev-token"
# → {"tables":{"intelligence":1240,"snapshots":980,"quarantine_log":3,...},
#    "total_rows":2300,"file_size_mb":4.2,"has_alerts":false,
#    "retention_config":{"intel_retention_days":90,"snapshot_retention_days":90,"fixture_retention_days":7}}

# Preview what would be purged — dry_run=true is the default (safe)
curl -s -X POST "http://127.0.0.1:8090/v1/db/purge?dry_run=true" \
  -H "Authorization: Bearer altagi-dev-token"
# → {"dry_run":true,"total_eligible":142,"intelligence":{...},"snapshots":{...}}

# Commit the purge (always preview first with dry_run=true)
curl -s -X POST "http://127.0.0.1:8090/v1/db/purge?dry_run=false" \
  -H "Authorization: Bearer altagi-dev-token"
# → {"dry_run":false,"total_deleted":142,...}
# Note: checkpoint runs automatically after a real purge

# Force checkpoint (after bulk imports or manual maintenance)
curl -s -X POST http://127.0.0.1:8090/v1/db/checkpoint \
  -H "Authorization: Bearer altagi-dev-token"
# → {"status":"ok","message":"Checkpoint completed"}
```

Retention defaults (all configurable via env vars):
- `ALT_AGI_INTEL_RETENTION_DAYS=90` — operational intelligence records
- `ALT_AGI_SNAPSHOT_RETENTION_DAYS=90` — operational snapshots
- `ALT_AGI_FIXTURE_RETENTION_DAYS=7` — SYNTHETIC_FIXTURE and QUARANTINED_FIXTURE
- `ALT_AGI_DB_ALERT_ROW_THRESHOLD=100000` — log WARNING when any table exceeds this

Experiment records and quarantine_log are **never** purged (permanent audit trail).

---

### Autonomous pre-session pipeline

alt-agi includes an autonomous pipeline that runs the full skill chain (market-regime → catalyst-research → opportunity-ranking) automatically when a CANDIDATES snapshot appears — no Hermes prompt required. The pipeline is **deterministic** (no LLM in the critical path), guaranteeing a `CandidateRanking` within ~30 seconds of OR freeze. If `PIPELINE_HERMES_URL` is set, Hermes runs afterwards and supersedes the deterministic records with LLM-enhanced analysis.

```bash
# Check pipeline status
curl -s http://127.0.0.1:8090/v1/pipeline/status \
  -H "Authorization: Bearer altagi-dev-token"
# → {"enabled":false,"running":false,"total_runs":0,"config":{"poll_interval_seconds":30,...}}

# Manually trigger for today (safe to call multiple times — idempotent per candidate_content_digest)
curl -s -X POST http://127.0.0.1:8090/v1/pipeline/trigger \
  -H "Authorization: Bearer altagi-dev-token"
# → {"triggered":true,"session_date":"2026-11-28","snapshots_found":1,...}

# View recent pipeline runs
curl -s "http://127.0.0.1:8090/v1/pipeline/runs?limit=10" \
  -H "Authorization: Bearer altagi-dev-token"
# → {"runs":[{"session_date":"2026-11-28","elapsed_seconds":23.4,"status":"complete",
#             "steps":{"market_regime":{"status":"ok"},"catalyst_research":{"status":"ok"},
#                      "opportunity_ranking":{"status":"ok","completeness":"COMPLETE"}}}],...}
```

Enable in production (all via env vars):
```bash
ALT_AGI_PIPELINE_ENABLED=true              # explicit opt-in required
ALT_AGI_PIPELINE_POLL_INTERVAL_SECONDS=30  # check every 30s
ALT_AGI_PIPELINE_MAX_RUNTIME_SECONDS=90    # circuit breaker
ALT_AGI_PIPELINE_HERMES_URL=              # optional — Hermes LLM enhancement endpoint
ALT_AGI_PIPELINE_INSTALLATION_ID=pipeline-runner-01
```

Pipeline flow:
```
CANDIDATES snapshot published
      ↓ (detected within POLL_INTERVAL_SECONDS)
PARALLEL: market-regime (Yahoo Finance → analytics/market → MarketRegimeAssessment)
          catalyst-research (SEC EDGAR per symbol → CatalystAssessment)
                             ↳ Earnings proximity rule: 8-K within 2 days → CONFLICTING
      ↓ (~15-20s)
opportunity-ranking (analytics/ranking + catalyst boosts → CandidateRanking)
      ↓ (~25-30s total)
✅ CandidateRanking stored — intelligence gate can activate
      ↓ (optional, non-blocking)
Hermes LLM enhancement (supersedes deterministic records if PIPELINE_HERMES_URL set)
```

---

## Eight agent skills

Skills are in `skills/` and loaded by Hermes based on task description. Each SKILL.md defines:
- Exact REST endpoints to call (copy-paste Python snippets)
- How to interpret and reason over results
- How to publish a typed intelligence record
- Missing-data behavior (what to do when data is unavailable)

| Skill | Typed output | When Hermes loads it |
|---|---|---|
| `market-regime` | `MarketRegimeAssessment` | Pre-session, before candidate ranking |
| `catalyst-research` | `CatalystAssessment` | After candidates frozen, SEC + news |
| `opportunity-ranking` | `CandidateRanking` | After market-regime and catalyst research |
| `portfolio-analysis` | `PortfolioContext` | Session exposure and concentration |
| `execution-analysis` | `ExecutionAnalysis` | Post-session fill quality, slippage |
| `performance-evaluation` | `PerformanceEvaluation` | P&L, win rate, drawdown |
| `strategy-optimization` | `ExperimentSpecification` | Hypothesis from performance history |
| `quantitative-research` | `ExperimentResult` | Baseline vs variant comparison |

---

## Intelligence contracts (versioned JSON Schemas)

12 schemas exported to `contracts/v1/index.json` with SHA-256 content hashes.
Schema drift is detected by `tests/contract/test_schema_drift.py`.

Key types:
- `SourceSnapshot` — immutable observation with provenance
- `IntelligenceRecord` — typed intelligence with evidence chain
- `CandidateRanking` — contextual rank order with feature contributions
- `MarketRegimeAssessment` — BULLISH/BEARISH/NEUTRAL + TRENDING/RANGING + LOW/NORMAL/HIGH
- `CatalystAssessment` — CONFIRMED/UNVERIFIED/CONFLICTING/NONE_FOUND per symbol

---

## Production deployment

```bash
# Production (connects to existing alpharadar-basic-observe-db Podman network)
cp .env.example .env
# Fill in: ALT_AGI_API_TOKEN, POSTGRES_PASSWORD, ALT_BACKEND_AGENT_API_KEY, ALTOGUARDA_PAPER_ACCOUNT_ID
podman compose up -d alt-agi alt-backend
```

GHCR images (built on every push to main):
- `ghcr.io/rrbanda/alt-agi:latest`
- `ghcr.io/rrbanda/alt-backend-reader:latest`

Hermes: `nousresearch/hermes-agent:stable` — official image, no custom build.
Hermes profile: `~/.hermes/profiles/maas-test/` — MAAS_API_KEY in profile .env.

---

## Related repository

**alt-backend** (`github.com/rrbanda/alt-backend`) — the ALT-ORB-01 trading engine.
Provides read-only Paper observation export via `app/routers/intelligence_export.py`.
Consumes intelligence via `app/services/intelligence_consumer.py` (shadow/active_paper modes).
Never modified by alt-agi.

---

## Configuration reference

```bash
# Required in production
ALT_AGI_API_TOKEN=altagi-...    # generate: python3 -c "import secrets; print('altagi-'+secrets.token_urlsafe(32))"

# Optional (all have safe defaults)
ALT_AGI_ENVIRONMENT=production  # production|test|development
ALT_AGI_PORT=8090
ALT_AGI_DB_PATH=/data/intelligence.duckdb
ALT_AGI_BACKEND_BASE_URL=http://alt-backend:8000   # connect to Paper observation reader
ALT_AGI_BACKEND_READ_TOKEN=                        # = AGENT_API_KEY in alt-backend
ALT_AGI_LOG_LEVEL=INFO
SEC_EDGAR_USER_AGENT=yourapp/1.0 your@email.com    # required for SEC EDGAR adapter
MARKETAUX_API_TOKEN=                               # optional financial news
```
