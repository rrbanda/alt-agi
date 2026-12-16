# Shared Context — Altoguarda Intelligence Engine Skill Library

## How skills call alt-agi

All skills interact with the alt-agi REST API using the agent's `terminal` tool with httpx.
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
  - Optional: `bar_highs[]`, `bar_lows[]`, `bar_volumes[]` (same length as bar_closes) → adds `follow_through_day` (O'Neil FTD) and `distribution_day_count` (last 25 sessions) to response
- `POST /v1/analytics/ranking` — Rank candidates by features with weights
- `POST /v1/analytics/portfolio` — Exposure, concentration, sector weights
- `POST /v1/analytics/execution` — Fill ratios, slippage, latency
- `POST /v1/analytics/performance` — Win rate, expectancy, drawdown, Sortino, Calmar, VaR, IR
  - Optional: `returns[]`, `benchmark_returns[]`, `risk_free_rate`, `periods_per_year`
  - Optional: `forecast_horizon` (int, default 5) → adds `garch_forecast` (GARCH(1,1) forward vol, requires ≥60 returns and `arch` package)
  - Returns: `sortino_ratio`, `calmar_ratio`, `historical_var_95`, `information_ratio`, `garch_forecast` when returns provided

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

**Always pass `environment`** (`paper` or `live`, from `ALT_AGI_ENVIRONMENT`, default `paper`)
on every read. Isolation is enforced server-side: PAPER_ACTUAL records/snapshots are returned
only for `environment=paper`, LIVE_ACTUAL only for `environment=live`, PUBLIC_OBSERVATION always.
**Without `environment` only PUBLIC_OBSERVATION is returned** (fail closed — the response's
`isolation` field says so). Research/fixture types need `exclude_fixtures=false`.

- `POST /v1/snapshots` — Publish a snapshot (`content_digest` optional; the server computes the canonical digest)
- `GET  /v1/snapshots` — List snapshots (params: environment, snapshot_type, session_date, source_type, strategy_id, exclude_fixtures)
- `GET  /v1/snapshots/{id}` — Get snapshot by ID
- `POST /v1/intelligence` — Publish a typed intelligence record (**typed_output Pydantic-validated**)
  - `context.source_type` is required; LIVE_ACTUAL requires `context.environment=live`, PAPER_ACTUAL requires `paper`
  - `status=COMPLETE` requires a non-null `typed_output`; `findings` must be objects (`{"finding": ..., "evidence_ids": [...]}`)
  - Records are immutable: re-POSTing the same `intelligence_id` with any change returns 409.
    To revise, publish a new id with `supersedes_id` — the superseded record must exist and share
    strategy_id, environment and skill_name (422 otherwise)
- `GET  /v1/intelligence` — List records
  - params: environment, skill_name, typed_output_type, strategy_id, session_date,
             exclude_expired (default true), exclude_fixtures (default true), exclude_superseded (default true)
- `GET  /v1/intelligence/{id}` — Get record by ID
- `GET  /v1/intelligence/history` — Historical audit (no expiry filter; params: environment, exclude_fixtures)
- `GET  /v1/intelligence/skill-coverage` — Record counts per skill (params: strategy_id required)
- `GET  /v1/intelligence/generating` — Active generation entries (TTL=120s); distinguish 'in-progress' from 'never ran'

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

## Structured output discipline

Every `POST /v1/intelligence` call must include `typed_output` that exactly matches the declared
`typed_output_type` schema. The API validates incoming typed_output against the Pydantic model —
invalid structure returns HTTP 422 with the specific validation error. Fix the field and retry.

**Required fields per typed_output_type:**

`MarketRegimeAssessment`:
```json
{
  "direction": "BULLISH|BEARISH|NEUTRAL|UNKNOWN",
  "structure": "TRENDING|RANGING|UNKNOWN",
  "volatility": "LOW|NORMAL|HIGH|UNKNOWN",
  "methodology_id": "market-regime-v1",
  "methodology_version": "1.0.0",
  "observation_window_days": 10,
  "quantitative_features": {},
  "evidence_ids": ["ev-id-1"]
}
```

`CatalystAssessment`:
```json
{
  "catalysts": [{
    "symbol": "NVDA",
    "status": "CONFIRMED|UNVERIFIED|CONFLICTING|NONE_FOUND|UNKNOWN",
    "category": "EARNINGS|GUIDANCE|SEC_FILING|REGULATORY|MACRO|INDUSTRY|OTHER|null",
    "publication_time": "2026-11-28T14:30:00+00:00 or null",
    "availability_time": "2026-11-28T14:30:00+00:00 or null",
    "source_reference": "accession:0001045810-26-000090",
    "factual_summary": "Factual description (required)",
    "evidence_ids": ["ev-edgar-nvda"]
  }]
}
```

`CandidateRanking`:
```json
{
  "candidate_snapshot_id": "snap-id (required)",
  "candidate_content_digest": "sha256-... (required)",
  "ranking_method_id": "deterministic-weighted-v1",
  "ranking_method_version": "1.0.0",
  "feature_definition_version": "1.0.0",
  "completeness": "COMPLETE|PARTIAL|INSUFFICIENT",
  "rankings": [{
    "symbol": "NVDA",
    "baseline_rank": 1,
    "contextual_rank": 1,
    "feature_contributions": {"relative_volume": 0.8},
    "evidence_ids": []
  }]
}
```

`PortfolioContext`:
```json
{
  "account_equity": "12345.67",
  "strategy_exposure": "5000.00",
  "strategy_exposure_pct": "0.41",
  "cash_available": "7000.00",
  "pending_commitments": "0.00",
  "position_count": 2,
  "max_concentration_pct": "0.28",
  "sector_weights": {"Technology": "1.0"},
  "completeness": "COMPLETE|PARTIAL|UNAVAILABLE"
}
```

**model_id convention:**
- Deterministic pipeline records: `"deterministic"`
- Agent tier records: the full model identifier from the provider (e.g. `"gpt-4o"`, `"llama-3.1-70b-instruct"`) — the value passed as `ALT_AGI_AGENT_MODEL` to alt-agi, forwarded as `model_id` in intelligence records
- Do not use `"unknown"`, `"hermes"`, `"agent"`, or vague strings — model_id is used for attribution and audit

## Replay limitations (backend orb_replay.py, commit d3c53dd)

1. BAR_MODELED: fills use next-bar open as conservative fill proxy
2. VOLUME_APPROXIMATED: opening-range volume estimated as 3% of daily volume
3. NO_INTRADAY_CAPITAL_REUSE: capital released by stops not reallocated within-session
