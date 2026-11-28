# Shared Context — Altoguarda Intelligence Engine Skill Library

## How skills call alt-agi

All skills interact with the alt-agi REST API using `execute_code` with httpx.
Never write raw DuckDB queries or SQL — all database access goes through REST endpoints.
Never call yfinance, SEC EDGAR, or Marketaux directly — use the `/v1/market-data/` proxy endpoints.

### Standard Python snippet for all API calls

```python
import httpx, os, json

BASE = os.environ.get("ALT_AGI_API_URL", "http://127.0.0.1:8090")
TOKEN = os.environ.get("ALT_AGI_API_TOKEN", "")
HEADERS = {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"}

# GET example
r = httpx.get(f"{BASE}/v1/intelligence/skill-coverage",
              params={"strategy_id": os.environ.get("ALT_AGI_STRATEGY_ID", "ALT-ORB-01")},
              headers=HEADERS, timeout=15)
print(json.dumps(r.json(), indent=2))

# POST example
r = httpx.post(f"{BASE}/v1/analytics/market",
               json={"spy_returns": [0.012, -0.004], "advance": 1800, "decline": 900},
               headers=HEADERS, timeout=15)
print(json.dumps(r.json(), indent=2))
```

### Parallel calls for multiple symbols (use when researching >3 symbols)

```python
from concurrent.futures import ThreadPoolExecutor, as_completed
import httpx, os

BASE = os.environ.get("ALT_AGI_API_URL", "http://127.0.0.1:8090")
HEADERS = {"Authorization": f"Bearer {os.environ.get('ALT_AGI_API_TOKEN','')}",
           "Content-Type": "application/json"}

def fetch_filings(symbol):
    r = httpx.get(f"{BASE}/v1/market-data/sec-filings",
                  params={"symbol": symbol, "forms": "8-K", "max_results": "5"},
                  headers=HEADERS, timeout=30)
    return symbol, r.json()

symbols = ["NVDA", "AAPL", "TSLA", "AMD", "MSFT"]
results = {}
with ThreadPoolExecutor(max_workers=5) as executor:
    futures = {executor.submit(fetch_filings, sym): sym for sym in symbols}
    for future in as_completed(futures):
        sym, data = future.result()
        results[sym] = data
print(json.dumps(results, indent=2))
```

## Available alt-agi REST endpoints

### Analytics (deterministic, no LLM)
- `POST /v1/analytics/market` — SPY returns, breadth, gap, intraday trend
- `POST /v1/analytics/ranking` — Rank candidates by features with weights
- `POST /v1/analytics/portfolio` — Exposure, concentration, sector weights
- `POST /v1/analytics/execution` — Fill ratios, slippage, latency
- `POST /v1/analytics/performance` — Win rate, expectancy, drawdown, Sortino, Calmar, VaR, IR
  - Optional: `returns[]`, `benchmark_returns[]`, `risk_free_rate`, `periods_per_year`
  - Returns: `sortino_ratio`, `calmar_ratio`, `historical_var_95`, `information_ratio` when returns provided

### Market data (public, source_type=PUBLIC_OBSERVATION, cached 5 minutes)
- `GET /v1/market-data/daily` — Yahoo Finance daily OHLCV bars (params: symbols, days)
  - Returns: closes, opens, highs, lows, volumes, returns, realized_vol_annualized, sma_50, sma_200
- `GET /v1/market-data/regime-inputs` — Pre-formatted SPY+QQQ+VIX for market-regime skill
  - Returns: spy_returns, qqq_returns, spy_sma_50/200, spy_above_sma_50/200, vix_latest_close
- `GET /v1/market-data/sec-filings` — SEC EDGAR filings (params: symbol, forms, max_results)
  - Returns: filings with accession_no, form, filed_at; available=False if CIK not found
- `GET /v1/market-data/news` — Marketaux financial news (params: symbols, max_articles)
  - Returns: articles list; available=False with limitation note if MARKETAUX_API_TOKEN absent

### Intelligence store
- `POST /v1/snapshots` — Publish a snapshot
- `GET  /v1/snapshots` — List snapshots (params: snapshot_type, session_date, source_type, strategy_id)
- `GET  /v1/snapshots/{id}` — Get snapshot by ID
- `POST /v1/intelligence` — Publish a typed intelligence record
- `GET  /v1/intelligence` — List records
  - params: skill_name, typed_output_type, strategy_id, environment, session_date,
             exclude_expired (default true), exclude_fixtures (default true)
- `GET  /v1/intelligence/{id}` — Get record by ID
- `GET  /v1/intelligence/history` — Historical audit (all records, no expiry filter)
- `GET  /v1/intelligence/skill-coverage` — Record counts per skill (params: strategy_id required)

### Experiments
- `POST /v1/experiments` — Register experiment specification
- `POST /v1/experiments/{id}/results` — Submit experiment results
- `GET  /v1/experiments/{id}` — Get experiment with results

### Backend import (Paper/Live observations)
- `POST /v1/import/backend` — Import from alt-backend reader

## Reasoning discipline (apply in every skill)

**Inference labelling:** Distinguish observations from inferences. Facts are stated as facts;
conclusions drawn from them are labelled as inferences.
Example: "The 5-day realized vol is 0.18 (observation). This falls in the NORMAL band per the
threshold table (classification). Whether this regime persists into tomorrow's session is an
inference, not a measured fact."

**Missing data naming:** When a source is unavailable or a computation cannot complete, name
exactly what is missing. Do not only set status=INSUFFICIENT_DATA — state: "Sortino ratio
omitted: fewer than 20 return observations available (3 found). SEC EDGAR filings unavailable:
CIK not found for ACME."

**Report structure:** Structure every intelligence record summary and findings as:
1. Conclusion first (one sentence)
2. Each finding, with the evidence_id it rests on
3. What was uncertain and why
4. What was missing and why

**Window discipline:** Every computed metric states the observation window it comes from.
"SPY realized vol 0.18 (5-day window, confirmed daily closes through 2026-11-28)"
not "realized vol 0.18".

**Timing qualification:** State whether market data is from confirmed daily closes or pre-market /
intraday quotes. "Opening gap figure is pre-market; it may revise before the OR completes at 09:35 ET."

## Replay limitations (backend orb_replay.py, commit d3c53dd)

1. BAR_MODELED: fills use next-bar open as conservative fill proxy
2. VOLUME_APPROXIMATED: opening-range volume estimated as 3% of daily volume
3. NO_INTRADAY_CAPITAL_REUSE: capital released by stops not reallocated within-session
