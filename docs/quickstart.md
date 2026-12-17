---
title: Quickstart
description: Get alt-agi running and publish your first intelligence record in 10 minutes.
---

# Quickstart

Get alt-agi running and publish your first intelligence record in 10 minutes.

## Prerequisites

- Python 3.11+ with [uv](https://docs.astral.sh/uv/)
- Docker or Podman (optional — for containerized run)
- `curl` and `jq` (for the examples below)

---

## 1. Clone and install

```bash
git clone https://github.com/rrbanda/alt-agi.git
cd alt-agi
uv sync
```

---

## 2. Start the service (no-auth development mode)

```bash
ALT_AGI_ENVIRONMENT=test ALT_AGI_DB_PATH=:memory: uv run alt-agi serve
```

The service starts on `http://localhost:8090`. In `test` mode, `ALT_AGI_API_TOKEN` is not required and the database lives in memory — perfect for local exploration.

---

## 3. Verify it is running

```bash
curl http://localhost:8090/health
# {"status":"ok","database":"ready","schema_version":17,"contract_version":"v1","db_engine":"duckdb","agent_tier":{...}}
```

---

## 4. Create a snapshot (observation container)

Every intelligence record references at least one source snapshot. Create one first:

```bash
NOW=$(date -u +%Y-%m-%dT%H:%M:%SZ)
VALID=$(date -u -v+8H +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || date -u -d '+8 hours' +%Y-%m-%dT%H:%M:%SZ)

curl -s -X POST http://localhost:8090/v1/snapshots \
  -H "Content-Type: application/json" \
  -d "{
    \"snapshot_id\": \"snap-quickstart-001\",
    \"snapshot_type\": \"MARKET\",
    \"context\": {
      \"installation_id\": \"local-dev\",
      \"environment\": \"paper\",
      \"account_ref\": \"dev\",
      \"strategy_id\": \"MY-STRATEGY\",
      \"strategy_version\": \"1.0.0\",
      \"config_digest\": \"dev-digest\",
      \"data_feed\": \"public\",
      \"source_type\": \"SYNTHETIC_FIXTURE\"
    },
    \"observed_at\": \"${NOW}\",
    \"available_at\": \"${NOW}\",
    \"quality\": \"COMPLETE\",
    \"payload\": {\"spy_close\": 520.5, \"advance\": 1800, \"decline\": 900}
  }"
# → {"snapshot_id":"snap-quickstart-001","created":true}
```

---

## 5. Publish your first intelligence record

This publishes a `MarketRegimeAssessment` — the most common typed output. The `typed_output` is validated against the Pydantic schema at write time.

```bash
curl -s -X POST http://localhost:8090/v1/intelligence \
  -H "Content-Type: application/json" \
  -d "{
    \"intelligence_id\": \"regime-quickstart-001\",
    \"producer_run_id\": \"local-run-001\",
    \"skill_name\": \"market-regime\",
    \"skill_version\": \"1.0.0\",
    \"model_id\": \"deterministic\",
    \"context\": {
      \"installation_id\": \"local-dev\",
      \"environment\": \"paper\",
      \"account_ref\": \"dev\",
      \"strategy_id\": \"MY-STRATEGY\",
      \"strategy_version\": \"1.0.0\",
      \"config_digest\": \"dev-digest\",
      \"data_feed\": \"public\",
      \"source_type\": \"SYNTHETIC_FIXTURE\"
    },
    \"input_snapshot_ids\": [\"snap-quickstart-001\"],
    \"as_of\": \"${NOW}\",
    \"valid_until\": \"${VALID}\",
    \"status\": \"COMPLETE\",
    \"evidence\": [{
      \"evidence_id\": \"ev-qs-001\",
      \"source\": \"yahoo-finance\",
      \"source_reference\": \"/v1/market-data/regime-inputs\",
      \"observed_at\": \"${NOW}\",
      \"available_at\": \"${NOW}\",
      \"description\": \"SPY 10-day returns, VIX latest close\"
    }],
    \"findings\": [{\"finding\": \"SPY above SMA200, breadth 1800:900 favorable\", \"evidence_ids\": [\"ev-qs-001\"]}],
    \"metrics\": {\"spy_realized_vol_annualized\": \"0.18\"},
    \"typed_output\": {
      \"direction\": \"BULLISH\",
      \"structure\": \"TRENDING\",
      \"volatility\": \"NORMAL\",
      \"methodology_id\": \"market-regime-v1\",
      \"methodology_version\": \"1.0.0\",
      \"observation_window_days\": 10,
      \"quantitative_features\": {\"spy_vol_ann\": 0.18, \"breadth_ratio\": 0.67},
      \"evidence_ids\": [\"ev-qs-001\"]
    },
    \"typed_output_type\": \"MarketRegimeAssessment\",
    \"summary\": \"BULLISH TRENDING market, NORMAL volatility\",
    \"limitations\": []
  }"
# → {"created":true,"intelligence_id":"regime-quickstart-001"}
```

An invalid `typed_output` (wrong `direction` value, missing required field) returns HTTP 422 immediately — nothing is stored silently malformed.

---

## 6. Read it back

```bash
# List intelligence for your strategy (include fixtures for dev)
curl -s "http://localhost:8090/v1/intelligence?strategy_id=MY-STRATEGY&exclude_fixtures=false" | jq .

# Get the specific record
curl -s "http://localhost:8090/v1/intelligence/regime-quickstart-001" | jq .
```

---

## 7. Run the deterministic analytics

No LLM required. These endpoints compute pure math:

```bash
# Market regime features from return series
curl -s -X POST http://localhost:8090/v1/analytics/market \
  -H "Content-Type: application/json" \
  -d '{"spy_returns":[0.012,-0.004,0.019,0.009,-0.001],"advance":1800,"decline":900}' | jq .

# Or fetch pre-formatted regime inputs directly from Yahoo Finance
curl -s "http://localhost:8090/v1/market-data/regime-inputs?days=10" | jq .
```

---

## 8. Explore in Swagger UI

> [!TIP]
> Open **http://localhost:8090/docs** to explore and call every endpoint interactively in the browser. No curl required.

ReDoc reference: **http://localhost:8090/redoc**

---

## Production configuration

Minimum required environment variables for a production deployment:

```bash
ALT_AGI_ENVIRONMENT=production
ALT_AGI_API_TOKEN=<strong-random-token>          # enforce auth on all endpoints
ALT_AGI_DB_PATH=/data/intelligence.duckdb        # persistent volume path
ALT_AGI_CORS_ORIGINS=https://your-dashboard.com  # never leave * in production
ALT_AGI_LOG_LEVEL=INFO
```

Run behind a TLS-terminating reverse proxy (Caddy or nginx). Never expose port 8090 directly on the internet.

> [!WARNING]
> Never run more than one uvicorn worker (`--workers 1`). DuckDB file locking prevents multiple processes from opening the same database file — the second worker will crash on startup with a DuckDB IOException.

---

## Next steps

- [Architecture](concepts/architecture.md) — understand the two-tier model and why DuckDB is embedded
- [Strategy Integration](guides/strategy-integration.md) — wire your execution engine to consume intelligence
- [Configuration](reference/configuration.md) — set environment variables for production
