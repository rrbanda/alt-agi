---
name: portfolio-analysis
description: "Analyze exposure, concentration, and sector weights"
version: 1.1.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  agent:
    tags: [trading, portfolio, exposure, concentration, risk]
    category: finance
    related_skills: [execution-analysis, performance-evaluation]
required_environment_variables:
  - name: ALT_AGI_API_URL
    prompt: "alt-agi service URL"
    default: "http://127.0.0.1:8090"
    required_for: all
  - name: ALT_AGI_API_TOKEN
    prompt: "Bearer token for alt-agi API"
    required_for: all
  - name: ALT_AGI_STRATEGY_ID
    prompt: "Strategy identifier"
    default: "ALT-ORB-01"
    required_for: all
---

# Portfolio Analysis

Analyze the strategy's current account exposure, position concentration, sector weights, and
available capital commitments. Publish a typed `PortfolioContext` to the intelligence store.

**Unknown protection coverage remains unknown — it is never classified as zero risk.
The entire broker account is not assumed to belong to the strategy.**

**All data access goes through the alt-agi REST API. Never write raw SQL or DuckDB queries.**

## When to Use

Load when:
- A PORTFOLIO snapshot is available and execution decisions require context.
- Asked to assess current portfolio risk, concentration, or available capital.
- Running post-session intelligence workflow alongside execution-analysis.

Skip when:
- No PORTFOLIO snapshot exists for today's session.
- Already ran and a valid PortfolioContext exists for this session.

## Prerequisites

- A PORTFOLIO snapshot in the intelligence store with strategy_owned flags set.
- Optional: sector classification data (may be absent; unknown sector → 'UNKNOWN').

## Available REST Endpoints

| REST Endpoint | Purpose |
|---|---|
| `GET /v1/snapshots` | Find PORTFOLIO snapshot |
| `GET /v1/snapshots/{id}` | Load positions and account metrics |
| `POST /v1/analytics/portfolio` | Compute exposure, weights, concentration |
| `POST /v1/intelligence` | Store the final PortfolioContext |

## Procedure

### 1. Load PORTFOLIO snapshot
```python
import httpx, os, json
BASE = os.environ.get("ALT_AGI_API_URL", "http://127.0.0.1:8090")
HEADERS = {"Authorization": f"Bearer {os.environ.get('ALT_AGI_API_TOKEN','')}",
           "Content-Type": "application/json"}
strategy_id = os.environ.get("ALT_AGI_STRATEGY_ID", "ALT-ORB-01")

r = httpx.get(f"{BASE}/v1/snapshots",
              params={"environment": os.environ.get("ALT_AGI_ENVIRONMENT", "paper"),
                      "snapshot_type": "PORTFOLIO", "strategy_id": strategy_id},
              headers=HEADERS, timeout=15)
snapshot = r.json().get("items", [{}])[0]
payload = snapshot.get("payload", {})
```

### 2. Separate strategy from unrelated holdings
Use `strategy_owned=True` flag on each position. Never conflate unrelated positions with
strategy exposure. The broker account may hold positions from other strategies or personal
trades — these must not be counted.

### 3. Compute portfolio metrics
```python
strategy_positions = [p for p in payload.get("positions", []) if p.get("strategy_owned")]
equity = payload.get("account_equity")

r = httpx.post(f"{BASE}/v1/analytics/portfolio",
               json={
                   "positions": strategy_positions,
                   "equity": str(equity) if equity is not None else "0",
                   "sectors": {},  # optional symbol→sector classification
               },
               headers=HEADERS, timeout=15)
metrics = r.json()
```

### 4. Compute available cash
```python
cash = payload.get("cash") or 0
pending = payload.get("pending_commitments") or 0
cash_available = float(cash) - float(pending)
# Never double-count pending commitments
```

### 5. Flag concentration
If `max_concentration` > 0.20, note in findings: "Max concentration exceeds 20% threshold
for single-symbol notional." This is a classification based on strategy parameters; whether
it represents excessive risk is a strategy-level judgment.

### 6. Publish intelligence
```python
from datetime import datetime, timezone, timedelta
now = datetime.now(timezone.utc).isoformat()
future = (datetime.now(timezone.utc) + timedelta(hours=4)).isoformat()
completeness = "PARTIAL" if equity is None else "COMPLETE"

r = httpx.post(f"{BASE}/v1/intelligence",
               json={
                   "intelligence_id": f"portfolio-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M')}",
                   "skill_name": "portfolio-analysis",
                   "skill_version": "1.1.0",
                   "typed_output": {
                       "account_equity": str(equity) if equity is not None else None,
                       "strategy_exposure": metrics.get("gross_exposure"),
                       "strategy_exposure_pct": None,  # compute if equity known
                       "cash_available": str(cash_available),
                       "pending_commitments": str(pending),
                       "position_count": len(strategy_positions),
                       "max_concentration_pct": metrics.get("max_concentration"),
                       "sector_weights": metrics.get("sector_weights", {}),
                       "completeness": completeness,
                   },
                   "typed_output_type": "PortfolioContext",
                   # ... full record fields
               },
               headers=HEADERS, timeout=30)
```

## Missing-Data Behavior

- Null account_equity → strategy_exposure_pct=null; note limitation.
- Unknown protection → protection_coverage remains null in output — never imputed as zero.
- Missing sector map → sector labeled 'UNKNOWN'.

## Reasoning Discipline

**Inference labelling:** "Strategy gross exposure is $45,230 (observation from PORTFOLIO
snapshot). This represents 45.2% of reported account equity (calculation). Whether this
concentration level is appropriate for current market conditions is a strategy parameter
judgment, not a data observation."

**Null discipline:** Null protection_coverage is stated as null, not zero. "Protection
coverage: null — not reported in PORTFOLIO snapshot. This field cannot be inferred."

**Missing data naming:** "account_equity null in snapshot — strategy_exposure_pct cannot be
computed. max_concentration computed from position notional only, not as percentage of equity."

**Report structure:** "Strategy holds 3 positions totaling $45,230 gross exposure. Cash
available $12,500 (after pending commitments of $2,500). Max concentration: NVDA at 28% —
above 20% threshold (classification: concentration flag). Sector weights: Technology 100%.
Protection coverage: null."

## Pitfalls

- Do not sum strategy and unrelated holdings into one exposure figure.
- Pending commitments count once — do not deduct from both cash and exposure.
- Null protection coverage ≠ zero protection.

## Limitations

- Does not assume entire broker account belongs to the strategy.
- Sector classification accuracy depends on externally supplied sector_map.
