# Shared Context — ALT-AGI Skill Library

## Strategy identity

- Strategy: ALT-ORB-01
- Version: 1.0.0
- Description: Autonomous long-only intraday Opening Range Breakout
- Opening range: 09:30–09:35 ET

## How skills call alt-agi

All skills interact with the alt-agi REST API using `execute_code` with httpx.
Never write raw DuckDB queries or SQL — all database access goes through REST endpoints.

### Standard Python snippet for all API calls

```python
import httpx, os, json

BASE = os.environ.get("ALT_AGI_API_URL", "http://127.0.0.1:8090")
TOKEN = os.environ.get("ALT_AGI_API_TOKEN", "")
HEADERS = {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"}

# GET example
r = httpx.get(f"{BASE}/v1/intelligence/skill-coverage",
              params={"strategy_id": "ALT-ORB-01"},
              headers=HEADERS, timeout=15)
print(json.dumps(r.json(), indent=2))

# POST example
r = httpx.post(f"{BASE}/v1/analytics/market",
               json={"spy_returns": [0.012, -0.004], "advance": 1800, "decline": 900},
               headers=HEADERS, timeout=15)
print(json.dumps(r.json(), indent=2))
```

## Available alt-agi REST endpoints

### Analytics (deterministic, no LLM)
- `POST /v1/analytics/market` — SPY returns, breadth, gap, intraday trend
- `POST /v1/analytics/ranking` — Rank candidates by features with weights
- `POST /v1/analytics/portfolio` — Exposure, concentration, sector weights
- `POST /v1/analytics/execution` — Fill ratios, slippage, latency
- `POST /v1/analytics/performance` — Win rate, expectancy, drawdown, Dietz return

### Intelligence store
- `POST /v1/snapshots` — Publish a snapshot
- `GET  /v1/snapshots` — List snapshots (params: snapshot_type, session_date, source_type)
- `GET  /v1/snapshots/{id}` — Get snapshot by ID
- `POST /v1/intelligence` — Publish a typed intelligence record
- `GET  /v1/intelligence` — List records (params: skill_name, typed_output_type, session_date, exclude_expired, exclude_fixtures)
- `GET  /v1/intelligence/{id}` — Get record by ID
- `GET  /v1/intelligence/history` — Historical audit (all records, no expiry filter)
- `GET  /v1/intelligence/skill-coverage` — Record counts per skill (params: strategy_id)

### Experiments
- `POST /v1/experiments` — Register experiment specification
- `POST /v1/experiments/{id}/results` — Submit experiment results
- `GET  /v1/experiments/{id}` — Get experiment with results

### Backend import (Paper observations)
- `POST /v1/import/backend` — Import from alt-backend reader

## Replay limitations (backend orb_replay.py, commit d3c53dd)

1. BAR_MODELED: fills use next-bar open as conservative fill proxy
2. VOLUME_APPROXIMATED: opening-range volume estimated as 3% of daily volume
3. NO_INTRADAY_CAPITAL_REUSE: capital released by stops not reallocated within-session
