---
name: execution-analysis
description: "Analyze fill ratios, slippage, latency, rejections"
version: 1.1.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  agent:
    tags: [trading, execution, slippage, fill-ratio, latency]
    category: finance
    related_skills: [portfolio-analysis, performance-evaluation]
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

# Execution Analysis

Analyze actual execution quality from the EXECUTIONS snapshot. Computes fill ratios, signed
adverse slippage (buy: fill > reference price = adverse; sell: fill < reference price = adverse),
submission latency, cancellations, and rejections.

**Does not submit corrective orders. A no-trade session is not an execution failure unless
signals fired but filled at zero.**

**All data access goes through the alt-agi REST API. Never write raw SQL or DuckDB queries.**

## When to Use

Load when:
- An EXECUTIONS snapshot is available after a session closes.
- Asked to review execution quality, check slippage, or audit fills.
- Running post-session analysis alongside performance-evaluation.

Skip when:
- No EXECUTIONS snapshot exists.
- Already ran and a valid execution analysis record exists for this session.

## Prerequisites

- An EXECUTIONS snapshot in the intelligence store.
- Optionally, the CANDIDATES snapshot (provides OR high as reference price).

## Available REST Endpoints

| REST Endpoint | Purpose |
|---|---|
| `GET /v1/snapshots` | Find EXECUTIONS and CANDIDATES snapshots |
| `GET /v1/snapshots/{id}` | Load order records and reference prices |
| `POST /v1/analytics/execution` | Compute fill ratios, slippage, latency |
| `POST /v1/intelligence` | Store the execution analysis record |

## Procedure

### 1. Load EXECUTIONS snapshot
```python
import httpx, os, json
BASE = os.environ.get("ALT_AGI_API_URL", "http://127.0.0.1:8090")
HEADERS = {"Authorization": f"Bearer {os.environ.get('ALT_AGI_API_TOKEN','')}",
           "Content-Type": "application/json"}
strategy_id = os.environ.get("ALT_AGI_STRATEGY_ID", "ALT-ORB-01")

r = httpx.get(f"{BASE}/v1/snapshots",
              params={"environment": os.environ.get("ALT_AGI_ENVIRONMENT", "paper"),
                      "snapshot_type": "EXECUTIONS", "strategy_id": strategy_id},
              headers=HEADERS, timeout=15)
exec_snapshot = r.json().get("items", [{}])[0]
orders = exec_snapshot.get("payload", {}).get("orders", [])
completeness = exec_snapshot.get("quality", "UNAVAILABLE")
```

### 2. Load reference prices (optional)
```python
r = httpx.get(f"{BASE}/v1/snapshots",
              params={"environment": os.environ.get("ALT_AGI_ENVIRONMENT", "paper"),
                      "snapshot_type": "CANDIDATES", "strategy_id": strategy_id},
              headers=HEADERS, timeout=15)
cand_snap = r.json().get("items", [{}])[0]
ref_prices = {c["symbol"]: c.get("or_high") for c in cand_snap.get("payload", {}).get("candidates", [])}
```

### 3. Compute execution metrics
```python
# Enrich orders with reference prices
for order in orders:
    sym = order.get("symbol", "")
    if sym in ref_prices and ref_prices[sym]:
        order["reference_price"] = str(ref_prices[sym])

r = httpx.post(f"{BASE}/v1/analytics/execution",
               json={"orders": orders},
               headers=HEADERS, timeout=15)
metrics = r.json()
```

### 4. Compute per-order metrics
Use **cumulative** `filled_qty` from each order — never sum incremental fills independently.
- fill_ratio = cumulative_filled / requested (NaN if requested=0)
- slippage_bps: BUY adverse = fill > reference; SELL adverse = fill < reference.
  Both are reported as positive bps when adverse.
- latency = submitted_at → filled_at in seconds (null if either timestamp missing)

### 5. Classify outcomes
FILLED / PARTIALLY_FILLED / REJECTED / CANCELLED.

### 6. No-trade session handling
If no orders exist, report zero metrics. Distinguish:
- "No orders submitted" (ORB scanner found no candidates above threshold)
- "Orders placed but all rejected/cancelled" (execution failure)

### 7. Publish intelligence
```python
from datetime import datetime, timezone, timedelta
now = datetime.now(timezone.utc).isoformat()
future = (datetime.now(timezone.utc) + timedelta(hours=4)).isoformat()

r = httpx.post(f"{BASE}/v1/intelligence",
               json={
                   "intelligence_id": f"execution-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M')}",
                   "skill_name": "execution-analysis",
                   "skill_version": "1.1.0",
                   "typed_output_type": "ExecutionAnalysis",
                   "metrics": metrics,
                   # ... full record fields
               },
               headers=HEADERS, timeout=30)
```

## Missing-Data Behavior

- Reference price unavailable → slippage reported as null per order.
- Null submitted_at or filled_at → latency=null for that order.
- No orders → all aggregate metrics = 0; no_trade=True.

## Reasoning Discipline

**Inference labelling:** "NVDA fill ratio 0.73 (cumulative 730 of 1000 requested shares,
observation). This is classified as PARTIALLY_FILLED (classification). Whether the partial fill
reflects poor execution or insufficient liquidity at OR high is an inference — the data alone
does not distinguish these causes."

**Slippage sign discipline:** Adverse slippage is always reported as positive bps. "BUY NVDA:
filled at $142.30 vs OR high $141.80 → adverse slippage 35 bps (observation). This exceeds
the 15 bps threshold for flagging (classification)."

**No-trade discipline:** "No orders submitted this session (observation). This is not an
execution failure — no signals fired per CANDIDATES snapshot (inference, not confirmed without
strategy log)."

**Report structure:** "3 orders executed. NVDA: 730/1000 filled, 35 bps adverse slippage.
AAPL: 1000/1000 filled, 2 bps adverse slippage. TSLA: rejected (reason: insufficient buying
power). Overall fill ratio: 0.82. Mean adverse slippage (filled orders): 18.5 bps."

## Pitfalls

- **Never sum incremental fill amounts** — use the broker's cumulative_qty.
- Partial fills may reflect market conditions, not execution deficiency.
- Do not classify a no-trade session as an execution failure without signal evidence.

## Limitations

- Slippage measured against OR high (entry reference), not mid-market.
- Latency reflects system-to-broker round trip, not market latency.
- Cost estimates are null unless the EXECUTIONS snapshot includes them.
