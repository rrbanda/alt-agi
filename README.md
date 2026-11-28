# Altoguarda Intelligence Engine (alt-agi)

Operational intelligence service for the ALT-ORB-01 Opening Range Breakout strategy.

## What this is

A FastAPI service that:
- Accepts typed observation snapshots from the trading backend
- Runs deterministic analytical tools without an LLM
- Publishes typed intelligence records for autonomous strategy consumption
- Persists all intelligence to **DuckDB** for audit, replay and historical research
- Exposes an MCP adapter and 17 tools for native Hermes agent integration
- Supports `disabled`, `shadow` and `active_paper` intelligence modes in the ORB worker

## What this is NOT

- Not a trading executor
- Not a chatbot or dashboard
- Not a copy of the backend strategy engine
- Hermes is not embedded here — it connects externally via MCP

## Quick start

```bash
uv pip install -e ".[dev]"
cp .env.example .env
# Set ALT_AGI_API_TOKEN for authenticated use (required outside test mode)
alt-agi serve
# Health check
curl http://localhost:8090/health
# → {"status":"ok","database":"ready","schema_version":"v1","db_engine":"duckdb"}
```

## Deployment (Podman)

```bash
# Build
podman build -f Containerfile -t alt-agi:current .

# Run with persistent DuckDB volume
podman run -d --name alt-agi-prod \
  -p 127.0.0.1:8090:8090 \
  -v alt-agi-data:/data \
  -e ALT_AGI_ENVIRONMENT=production \
  -e ALT_AGI_API_TOKEN=<your-token> \
  alt-agi:current
```

## Running tests

```bash
uv run pytest tests/ -v   # 122 tests
```

## API routes

```
GET  /health

# Snapshots
POST /v1/snapshots
GET  /v1/snapshots
GET  /v1/snapshots/{id}

# Intelligence records
POST /v1/intelligence
GET  /v1/intelligence
GET  /v1/intelligence/{id}
GET  /v1/intelligence/history          # historical audit (all records, no expiry filter)
GET  /v1/intelligence/skill-coverage   # DuckDB analytical: record counts per skill

# Deterministic analytics (no LLM)
POST /v1/analytics/market
POST /v1/analytics/ranking
POST /v1/analytics/portfolio
POST /v1/analytics/execution
POST /v1/analytics/performance

# Experiments
POST /v1/experiments
POST /v1/experiments/{id}/results
GET  /v1/experiments
GET  /v1/experiments/{id}

# Backend import (from alt-backend read-only export API)
POST /v1/import/backend

# Quarantine (audit-only reclassification of mislabeled observations)
POST /v1/quarantine/snapshots/{id}
GET  /v1/quarantine/log

# Skills (repository metadata — runtime discovery is via native Hermes)
GET  /v1/skills
GET  /v1/skills/{name}
```

## Eight intelligence skills

Skills are loaded by Hermes from `skills/` and selected based on their `description`.

| Skill | Output type | When Hermes loads it |
|---|---|---|
| `market-regime` | MarketRegimeAssessment | Pre-session market context |
| `catalyst-research` | CatalystAssessment | Company-specific catalysts for candidates |
| `opportunity-ranking` | CandidateRanking | Contextual ranking after candidate freeze |
| `portfolio-analysis` | PortfolioContext | Session exposure and concentration |
| `execution-analysis` | ExecutionAnalysis | Fill quality and slippage |
| `performance-evaluation` | PerformanceEvaluation | Closed-trade statistics |
| `strategy-optimization` | ExperimentSpecification | Hypothesis generation from history |
| `quantitative-research` | ExperimentResult | Baseline vs variant comparison |

## MCP adapter (17 tools)

The MCP server (`alt_agi/tools/mcp_adapter.py`) exposes 17 tools to Hermes.
Analytics run as direct Python calls; intelligence store operations use HTTP.

Configure in `~/.hermes/config.yaml`:

```yaml
mcp_servers:
  alt-agi:
    command: python
    args: ["-m", "alt_agi.tools.mcp_adapter"]
    env:
      ALT_AGI_API_URL: "http://localhost:8090"
      ALT_AGI_API_TOKEN: ""
```

## Hermes integration (MAAS GLM-53-flash)

Profile: `~/.hermes/profiles/maas-test/`  
Provider: `publishers/prelude-maas/models/glm-53-flash`  
Credentials: `MAAS_API_KEY` in `~/.hermes/profiles/maas-test/.env`

See `hermes-integration.yaml.example` for the full configuration template including
`skills.external_dirs`, `mcp_servers`, scheduled workflows and skill bundles.

## Intelligence protocol

Schemas in `contracts/v1/` (12 JSON Schema files).  
Source types: `PAPER_ACTUAL`, `HISTORICAL_REPLAY`, `SHADOW_SIMULATION`, `PUBLIC_OBSERVATION`, `SYNTHETIC_FIXTURE`.  
Quarantined observations are reclassified as `QUARANTINED_FIXTURE` and excluded from operational retrieval.

## Backend interoperability

The read-only export API is implemented in alt-backend (`scripts/deploy_reader.sh`):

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
ALT_AGI_BACKEND_BASE_URL=http://alt-paper-reader:8000
ALT_AGI_BACKEND_READ_TOKEN=<AGENT_API_KEY>
```

Import requires `is_production_deployment: true` from the capabilities endpoint.
Test deployments are rejected with HTTP 422 `PROVENANCE_REJECTED`.

## Active Paper intelligence mode

The ORB worker (`app/orb_worker.py` in alt-backend) supports three modes:

| Mode | Actual order | Shadow qty recorded |
|---|---|---|
| `disabled` | Baseline (default) | No |
| `shadow` | Baseline | Yes (hypothetical) |
| `active_paper` | Intelligence-adjusted (≤ baseline) | Yes (applied) |

Set in the worker's environment:
```
ALT_AGI_CONSUMER_MODE=active_paper
ALT_AGI_API_URL=http://alt-agi:8090
ALT_AGI_API_TOKEN=<token>
```

Intelligence can only reduce the per-trade risk budget — never increase it.
Baseline execution is preserved whenever applicable intelligence is unavailable.

## Configuration reference

```
ALT_AGI_ENVIRONMENT=development     # development | production | test
ALT_AGI_HOST=0.0.0.0
ALT_AGI_PORT=8090
ALT_AGI_DB_PATH=/data/intelligence.duckdb
ALT_AGI_API_TOKEN=                  # required outside test mode
ALT_AGI_API_URL=http://localhost:8090
ALT_AGI_BACKEND_BASE_URL=           # alt-backend read-only export base URL
ALT_AGI_BACKEND_READ_TOKEN=         # AGENT_API_KEY from alt-backend
ALT_AGI_HTTP_TIMEOUT_SECONDS=15
ALT_AGI_LOG_LEVEL=INFO
MARKETAUX_API_TOKEN=                # optional financial news
SEC_EDGAR_USER_AGENT=               # required for SEC EDGAR adapter
```
