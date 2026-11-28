# Altoguarda Intelligence Engine (alt-agi)

Operational intelligence service for the ALT-ORB-01 Opening Range Breakout strategy.

## What this is

A FastAPI service that:
- Accepts typed observation snapshots from the trading backend
- Runs deterministic analytical tools (no LLM required)
- Publishes typed intelligence records for consumption by strategy policies
- Persists all intelligence to SQLite (WAL mode) for audit and replay

## What this is NOT

- Not a trading executor
- Not a chatbot or dashboard
- Not a copy of the backend strategy engine
- Hermes is not embedded here (future integration phase)

## Quick start

```bash
pip install -e ".[dev]"
cp .env.example .env
# Optional: set ALT_AGI_API_TOKEN for authenticated use
alt-agi serve
# Health check
curl http://localhost:8090/health
```

## API routes

```
GET  /health
GET  /v1/skills
GET  /v1/skills/{name}
POST /v1/snapshots
GET  /v1/snapshots
GET  /v1/snapshots/{id}
POST /v1/intelligence
GET  /v1/intelligence
GET  /v1/intelligence/{id}
POST /v1/analytics/market
POST /v1/analytics/ranking
POST /v1/analytics/portfolio
POST /v1/analytics/execution
POST /v1/analytics/performance
POST /v1/experiments
POST /v1/experiments/{id}/results
GET  /v1/experiments
GET  /v1/experiments/{id}
POST /v1/import/backend
```

## Running tests

```bash
pytest tests/ -v
```

## Container (Podman)

```bash
podman build -f Containerfile -t alt-agi:latest .
podman-compose up
```

## Intelligence protocol

Schemas: `contracts/v1/`  
See `docs/architecture.md` for the full intelligence flow.

## Backend interoperability

Backend integration is **pending** — the read-only export endpoints listed in
`AGENTS.md` have not yet been implemented in alt-backend.
See `alt_agi/adapters/backend.py` for the proposed interface.
