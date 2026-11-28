---
name: market-regime
description: "Analyze broad market conditions (direction, structure, volatility) for ALT-ORB-01 session context. Load this skill when asked to assess market regime, characterize today's market, or provide context before ranking ORB candidates."
version: 1.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [trading, market-analysis, volatility, breadth, opening-range, ALT-ORB-01]
    category: finance
    related_skills: [catalyst-research, opportunity-ranking]
---

# Market Regime Assessment

Characterize the current broad market session: direction (BULLISH/BEARISH/NEUTRAL/UNKNOWN),
structure (TRENDING/RANGING/UNKNOWN), volatility (LOW/NORMAL/HIGH/UNKNOWN).

**All data access goes through the alt-agi REST API. Never write raw SQL or DuckDB queries.**
See `skills/_shared/context.md` for the standard API call pattern.

## When to Use

Load when: session has opened and market data is available; before candidate ranking;
running a pre-session ALT-ORB-01 intelligence workflow.
Skip when: a valid non-expired MarketRegimeAssessment already exists for this session.

## Prerequisites

- alt-agi service running and reachable at `$ALT_AGI_API_URL`
- A MARKET snapshot published for today's session, or raw market data available

## Procedure

### Step 1 — Check for existing assessment
```python
import httpx, os, json
BASE = os.environ.get("ALT_AGI_API_URL", "http://127.0.0.1:8090")
HEADERS = {"Authorization": f"Bearer {os.environ.get('ALT_AGI_API_TOKEN','')}"}
r = httpx.get(f"{BASE}/v1/intelligence",
              params={"typed_output_type": "MarketRegimeAssessment",
                      "strategy_id": "ALT-ORB-01", "exclude_expired": "true"},
              headers=HEADERS, timeout=15)
records = r.json().get("items", [])
print(json.dumps(records[:2], indent=2))
```
If a valid record exists, report it and stop.

### Step 2 — Run market analytics
```python
r = httpx.post(f"{BASE}/v1/analytics/market",
               json={
                   "spy_returns": [...],      # list of floats, e.g. [0.012, -0.004, 0.019]
                   "advance": 1800,           # advancing issues count
                   "decline": 900,            # declining issues count
                   "or_open": 522.0,          # SPY opening range open
                   "prev_close": 520.5,       # SPY prior session close
                   "bar_opens": [...],        # optional intraday bar opens
                   "bar_closes": [...]        # optional intraday bar closes
               },
               headers=HEADERS, timeout=15)
analytics = r.json()
print(json.dumps(analytics, indent=2))
```

### Step 3 — Classify regime from analytics results

From `analytics`:
- `spy_realized_vol_annualized`: < 0.12 → LOW; 0.12–0.25 → NORMAL; > 0.25 → HIGH
- `opening_gap`: > +0.01 → BULLISH signal; < -0.01 → BEARISH signal
- `breadth.ad_ratio`: > 2.0 → BULLISH; < 0.5 → BEARISH
- `intraday_trend.direction` + `consistency_ratio` ≥ 0.65 → TRENDING; else RANGING
- Majority vote over available signals → direction; tie/< 2 signals → UNKNOWN

### Step 4 — Publish intelligence record
```python
from datetime import datetime, timezone, timedelta
now = datetime.now(timezone.utc).isoformat()
future = (datetime.now(timezone.utc) + timedelta(hours=4)).isoformat()

r = httpx.post(f"{BASE}/v1/intelligence",
               json={
                   "intelligence_id": f"market-regime-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M')}",
                   "producer_run_id": "hermes-market-regime",
                   "skill_name": "market-regime",
                   "skill_version": "1.0.0",
                   "model_id": "publishers/prelude-maas/models/glm-53-flash",
                   "context": {
                       "installation_id": "local-strategy-shadow",
                       "environment": "paper",
                       "account_ref": "87a55214-83ab-4e4a-8601-3d7ae29d7e7f",
                       "strategy_id": "ALT-ORB-01",
                       "strategy_version": "1.0.0",
                       "config_digest": "...",       # from strategy config
                       "data_feed": "iex",
                       "source_type": "PAPER_ACTUAL" # or SYNTHETIC_FIXTURE for tests
                   },
                   "input_snapshot_ids": [],         # add MARKET snapshot IDs if imported
                   "as_of": now,
                   "valid_until": future,
                   "status": "COMPLETE",
                   "evidence": [{
                       "evidence_id": "ev-market-analytics",
                       "source": "alt-agi-analytics",
                       "source_reference": "/v1/analytics/market",
                       "observed_at": now,
                       "available_at": now,
                       "description": "Market analytics computed from market data"
                   }],
                   "findings": [{"finding": "...", "evidence_ids": ["ev-market-analytics"]}],
                   "metrics": analytics,
                   "typed_output": {
                       "direction": "BULLISH",       # determined in Step 3
                       "structure": "TRENDING",
                       "volatility": "NORMAL",
                       "methodology_id": "market-regime-v1",
                       "methodology_version": "1.0.0",
                       "observation_window_days": 7,
                       "quantitative_features": analytics,
                       "evidence_ids": ["ev-market-analytics"]
                   },
                   "typed_output_type": "MarketRegimeAssessment",
                   "summary": "Market regime assessment: BULLISH TRENDING with NORMAL volatility",
                   "limitations": ["SYNTHETIC_FIXTURE" if testing else "PAPER_ACTUAL observation"]
               },
               headers={**HEADERS, "Content-Type": "application/json"},
               timeout=30)
print(r.json())
```

## Missing-Data Behavior

- Missing SPY returns → volatility=UNKNOWN, structure=UNKNOWN
- Fewer than 2 signals → direction=UNKNOWN; publish with status=INSUFFICIENT_DATA
- API unavailable → report error, do not fabricate data

## Limitations

- Does not assert regime profitability for ALT-ORB-01 without experiment evidence
- SPY data may have publication delay
