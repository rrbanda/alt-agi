# alt-agi — Altoguarda Intelligence Engine

> Autonomous agentic intelligence for the ALT-ORB-01 Opening Range Breakout Paper trading strategy.
> Runs alongside the trading backend, never touching orders or positions.

---

## What it does

alt-agi is a FastAPI service that lets a Hermes AI agent (GLM-53-flash) reason over trading observations and publish structured intelligence that the ORB strategy worker can consume in shadow or active-paper mode.

**The agent uses `execute_code` to call this service's REST API directly — no MCP adapter, no custom tool wrappers.**

```
Hermes agent
  → execute_code(httpx.post("http://alt-agi:8090/v1/analytics/market", ...))
  → alt-agi REST API (FastAPI)
  → DuckDB (embedded, file on named volume)

alt-backend reader
  → reads PostgreSQL (Paper trading DB, read-only role)
  → exposes /api/v1/intelligence-export/* for alt-agi to import
```

---

## Repository layout

```
alt-agi/
├── alt_agi/
│   ├── api/              # FastAPI routes (snapshots, intelligence, analytics, experiments)
│   ├── analytics/        # Deterministic math: market, ranking, portfolio, execution, performance
│   ├── adapters/         # Backend HTTP adapter, SEC EDGAR, Marketaux
│   ├── contracts/        # Pydantic v2 models + JSON Schema export
│   ├── storage/          # DuckDB persistence layer (thread-pool, single-writer)
│   └── config.py         # All settings (ALT_AGI_* env vars)
├── skills/               # Hermes agent skill definitions (SKILL.md files)
│   ├── _shared/context.md        ← read this first — explains all REST endpoints
│   ├── market-regime/
│   ├── catalyst-research/
│   ├── opportunity-ranking/
│   ├── portfolio-analysis/
│   ├── execution-analysis/
│   ├── performance-evaluation/
│   ├── strategy-optimization/
│   └── quantitative-research/
├── contracts/v1/         # Published JSON Schemas (12 types)
├── postgres-init/        # PostgreSQL role init scripts for fresh start
├── compose.dev.yaml      # Full local stack (postgres + migrate + alt-agi + alt-backend + hermes)
├── compose.yaml          # Production stack (connects to existing postgres)
├── Containerfile         # alt-agi image (Python 3.11 + DuckDB)
└── tests/                # 122 tests (unit, integration, contract)
```

---

## Running locally (fresh start — no existing credentials needed)

```bash
git clone https://github.com/rrbanda/alt-agi.git
cd alt-agi

# Start the full stack: postgres → migrations → alt-agi + alt-backend
podman compose -f compose.dev.yaml up -d

# Wait ~30s for migrations, then verify:
curl http://127.0.0.1:8090/health
# → {"status":"ok","database":"ready","db_engine":"duckdb"}
```

Default credentials (set in compose.dev.yaml, no .env needed):
- alt-agi API token: `altagi-dev-token`
- PostgreSQL reader: `altagi-reader-dev`
- PostgreSQL executor: `altagi-executor-dev`

---

## Running tests

```bash
uv pip install -e ".[dev]"
uv run pytest tests/ -v        # 122 tests
```

---

## REST API

All calls require `Authorization: Bearer <ALT_AGI_API_TOKEN>`.

### Health
```
GET /health
→ {"status":"ok","database":"ready","schema_version":"v1","db_engine":"duckdb"}
```

### Deterministic analytics (no LLM — always returns numbers)
```
POST /v1/analytics/market        # SPY returns, breadth, gap, intraday trend
POST /v1/analytics/ranking       # Rank candidates by RVOL, volume, ATR, catalyst_boost
POST /v1/analytics/portfolio     # Exposure, concentration, sector weights
POST /v1/analytics/execution     # Fill ratios, slippage bps, latency
POST /v1/analytics/performance   # Win rate, expectancy, drawdown, Dietz return
```

### Intelligence store (DuckDB backed)
```
POST /v1/snapshots               # Publish a typed observation snapshot
GET  /v1/snapshots               # List (params: snapshot_type, session_date, source_type)
GET  /v1/snapshots/{id}

POST /v1/intelligence            # Publish a typed intelligence record
GET  /v1/intelligence            # List (params: skill_name, typed_output_type, exclude_expired)
GET  /v1/intelligence/{id}
GET  /v1/intelligence/history    # Audit: all records, no expiry filter
GET  /v1/intelligence/skill-coverage  # DuckDB analytical: record counts per skill

POST /v1/experiments             # Register experiment specification
POST /v1/experiments/{id}/results
GET  /v1/experiments/{id}
```

### Backend import (Paper trading observations)
```
POST /v1/import/backend          # Import from alt-backend reader (provenance-verified)
```

### Quarantine (mislabeled data correction)
```
POST /v1/quarantine/snapshots/{id}
GET  /v1/quarantine/log
```

---

## How the Hermes agent calls this API

Skills use `execute_code` with httpx — no MCP adapter, no custom tool wrappers.
The agent calls pre-defined REST endpoints; it never writes SQL or invents queries.

Standard pattern (from `skills/_shared/context.md`):

```python
import httpx, os, json

BASE = os.environ.get("ALT_AGI_API_URL", "http://127.0.0.1:8090")
TOKEN = os.environ.get("ALT_AGI_API_TOKEN", "")
HEADERS = {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"}

# Run analytics
r = httpx.post(f"{BASE}/v1/analytics/market",
               json={"spy_returns": [0.012, -0.004, 0.019],
                     "advance": 1800, "decline": 900},
               headers=HEADERS, timeout=15)
analytics = r.json()

# Publish intelligence
r = httpx.post(f"{BASE}/v1/intelligence", json={...}, headers=HEADERS, timeout=30)
print(r.json())  # {"created": true, "intelligence_id": "..."}
```

---

## Eight agent skills

Hermes loads the relevant skill from `skills/` based on its task. Each SKILL.md defines:
- When to load it
- Exact REST endpoints to call (with example payloads)
- How to classify and reason over the results
- How to publish a typed intelligence record

| Skill | Output type | Trigger |
|---|---|---|
| `market-regime` | MarketRegimeAssessment | Pre-session market context |
| `catalyst-research` | CatalystAssessment | Company catalysts for candidates |
| `opportunity-ranking` | CandidateRanking | After candidate freeze |
| `portfolio-analysis` | PortfolioContext | Session exposure check |
| `execution-analysis` | ExecutionAnalysis | Post-session fill quality |
| `performance-evaluation` | PerformanceEvaluation | P&L and trade statistics |
| `strategy-optimization` | ExperimentSpecification | Hypothesis generation |
| `quantitative-research` | ExperimentResult | Baseline vs variant comparison |

---

## Intelligence contracts (versioned JSON Schemas)

Schemas are in `contracts/v1/`. Key types:

- **SourceSnapshot** — immutable observation (SESSION, CANDIDATES, MARKET, PORTFOLIO, EXECUTIONS, PERFORMANCE)
- **IntelligenceRecord** — typed intelligence with evidence, findings, and applicable scope
- **CandidateRanking** — contextual rank order for frozen ORB candidates
- **MarketRegimeAssessment** — BULLISH/BEARISH/NEUTRAL + TRENDING/RANGING + LOW/NORMAL/HIGH volatility

Source types: `PAPER_ACTUAL` | `HISTORICAL_REPLAY` | `SHADOW_SIMULATION` | `PUBLIC_OBSERVATION` | `SYNTHETIC_FIXTURE`

Quarantined records: `QUARANTINED_FIXTURE` — preserved for audit, excluded from operational retrieval.

---

## Connecting to the Paper trading backend

The `alt-backend` reader exposes Paper trading observations:

```
GET /api/v1/intelligence-export/capabilities
GET /api/v1/intelligence-export/sessions/current
GET /api/v1/intelligence-export/snapshots
GET /api/v1/intelligence-export/snapshots/{id}
GET /api/v1/intelligence-export/executions?session_id=
GET /api/v1/intelligence-export/performance?session_id=
GET /api/v1/intelligence-export/decisions?session_id=
```

Configure in `.env`:
```
ALT_AGI_BACKEND_BASE_URL=http://alt-backend:8000
ALT_AGI_BACKEND_READ_TOKEN=<AGENT_API_KEY>
```

Import requires `is_production_deployment: true`. Test deployments are rejected with 422.

---

## ORB worker intelligence integration

The `altoguarda-orb-worker` supports three intelligence modes (set via env):

```
ALT_AGI_CONSUMER_MODE=disabled      # no intelligence (default)
ALT_AGI_CONSUMER_MODE=shadow        # intelligence evaluated, baseline order submitted
ALT_AGI_CONSUMER_MODE=active_paper  # intelligence-adjusted quantity submitted (Paper only)
```

In all modes: baseline order is preserved when intelligence is unavailable, expired, or malformed.
The worker never waits for Hermes in the order-critical path — it reads from an already-populated local cache.

**`LIVE_EXECUTION_ENABLED = FALSE`** — always.

---

## Configuration

```
ALT_AGI_ENVIRONMENT=production      # production | test
ALT_AGI_API_TOKEN=                  # required; generate: python3 -c "import secrets; print('altagi-' + secrets.token_urlsafe(32))"
ALT_AGI_DB_PATH=/data/intelligence.duckdb
ALT_AGI_BACKEND_BASE_URL=           # optional: alt-backend reader URL
ALT_AGI_BACKEND_READ_TOKEN=         # optional: matches AGENT_API_KEY in reader
ALT_AGI_LOG_LEVEL=INFO
```

---

## CI/CD

GitHub Actions builds and pushes to GHCR on every push to `main`:
- `ghcr.io/rrbanda/alt-agi:latest` — intelligence service image
- `ghcr.io/rrbanda/alt-backend-reader:latest` — Paper observation reader image

Hermes uses the official `nousresearch/hermes-agent:stable` image — no custom build needed.
