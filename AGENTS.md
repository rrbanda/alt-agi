# AGENTS.md — Altoguarda Intelligence Engine

## Repository identity

- Repository: alt-agi
- Remote: https://github.com/rrbanda/alt-agi.git
- Purpose: Agentic Intelligence Engine for ALT-ORB-01 strategy

## Architecture

```
alt-backend (PostgreSQL, Alpaca)       alt-agi (SQLite, Intelligence API)
  ├── Trading strategies           ←→     ├── Agent skill definitions
  ├── Position sizing                      ├── Intelligence snapshots
  ├── Broker execution                     ├── Deterministic analytics
  └── Authoritative records               └── Typed intelligence output

                 External Hermes Agent (future phase)
                   ├── LLM inference
                   ├── Skill invocation
                   └── Tool calling
```

## Key boundaries

- alt-agi NEVER submits broker orders or manages positions
- alt-agi NEVER imports from alt-backend private modules
- alt-agi NEVER shares the trading PostgreSQL database
- alt-backend NEVER depends on alt-agi being available

## Eight agent skills

| Skill | Output Type | Skill ID |
|---|---|---|
| market-regime | MarketRegimeAssessment | ALT-AGI-SKILL-01 |
| catalyst-research | CatalystAssessment | ALT-AGI-SKILL-02 |
| opportunity-ranking | CandidateRanking | ALT-AGI-SKILL-03 |
| portfolio-analysis | PortfolioContext | ALT-AGI-SKILL-04 |
| execution-analysis | ExecutionAnalysis | ALT-AGI-SKILL-05 |
| performance-evaluation | PerformanceEvaluation | ALT-AGI-SKILL-06 |
| strategy-optimization | ExperimentSpecification | ALT-AGI-SKILL-07 |
| quantitative-research | ExperimentResult | ALT-AGI-SKILL-08 |

## Intelligence protocol version

Schema version: v1
Contracts: `contracts/v1/`

## Intelligence consumption flow (future)

```
Backend observations
  → POST /v1/snapshots
  → External agent skill invocation (Hermes, future)
  → Deterministic analytical tools (implemented)
  → POST /v1/intelligence
  → Backend async intelligence consumer (future)
  → Local deterministic strategy policy (future)
  → Broker execution (alt-backend)
  → POST /v1/import/backend (outcome feedback, future)
```

## Backend integration status

The proposed backend read-only endpoints are PENDING:
  GET /api/v1/intelligence-export/capabilities
  GET /api/v1/intelligence-export/sessions/current
  GET /api/v1/intelligence-export/snapshots
  GET /api/v1/intelligence-export/snapshots/{id}

The alt-agi backend adapter is implemented but marks integration as pending
until alt-backend implements these endpoints.

## Running the service

```bash
# Install dependencies
pip install -e ".[dev]"

# Configure
cp .env.example .env
# Set ALT_AGI_API_TOKEN and optional MARKETAUX_API_TOKEN

# Run
alt-agi serve

# Test
pytest tests/

# Container (Podman)
podman build -f Containerfile -t alt-agi:latest .
podman run -p 127.0.0.1:8090:8090 -v alt-agi-data:/data alt-agi:latest
```

## Hermes integration (future phase)

Do NOT implement Hermes functionality in this repository.
Use Hermes out-of-the-box when integration occurs.
The MCP adapter (`alt_agi/tools/mcp_adapter.py`) provides the tool interface.
