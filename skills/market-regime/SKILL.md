---
name: market-regime
description: "Assess broad market regime: direction, structure, volatility"
version: 1.1.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  agent:
    tags: [trading, market-analysis, volatility, breadth, opening-range]
    category: finance
    related_skills: [catalyst-research, opportunity-ranking]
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

# Market Regime Assessment

Characterize the current broad market session: direction (BULLISH/BEARISH/NEUTRAL/UNKNOWN),
structure (TRENDING/RANGING/UNKNOWN), volatility (LOW/NORMAL/HIGH/UNKNOWN).

**All data access goes through the alt-agi REST API. Never write raw SQL or DuckDB queries.
Never call yfinance, SEC EDGAR, or Marketaux directly — use `/v1/market-data/` endpoints.**
See `skills/_shared/context.md` for the standard API call pattern.

## When to Use

Load when: session has opened or is imminent and market data is needed; before candidate ranking;
running a pre-session intelligence workflow.
Skip when: a valid non-expired MarketRegimeAssessment already exists for this session.

## Prerequisites

- alt-agi service running and reachable at `$ALT_AGI_API_URL`
- Yahoo Finance accessible (for PUBLIC_OBSERVATION daily bars) OR a MARKET snapshot published

## Available REST Endpoints

| REST Endpoint | Purpose |
|---|---|
| `GET /v1/intelligence` | Check for existing MarketRegimeAssessment |
| `GET /v1/market-data/regime-inputs` | Fetch SPY+QQQ+VIX daily bars from Yahoo Finance |
| `POST /v1/analytics/market` | Compute vol, breadth, gap, intraday trend |
| `POST /v1/intelligence` | Publish the MarketRegimeAssessment record |

## Procedure

### Step 1 — Check for existing assessment
```python
import httpx, os, json
BASE = os.environ.get("ALT_AGI_API_URL", "http://127.0.0.1:8090")
HEADERS = {"Authorization": f"Bearer {os.environ.get('ALT_AGI_API_TOKEN','')}",
           "Content-Type": "application/json"}
strategy_id = os.environ.get("ALT_AGI_STRATEGY_ID", "ALT-ORB-01")

environment = os.environ.get("ALT_AGI_ENVIRONMENT", "paper")
r = httpx.get(f"{BASE}/v1/intelligence",
              params={"typed_output_type": "MarketRegimeAssessment",
                      "strategy_id": strategy_id, "environment": environment,
                      "exclude_expired": "true"},
              headers=HEADERS, timeout=15)
records = r.json().get("items", [])

# Skip only if an agent-quality record already exists. If only a deterministic
# baseline exists, proceed — we enrich it and publish with supersedes_id.
agent_records = [rec for rec in records if rec.get("model_id", "") != "deterministic"]
tier1_record  = next((rec for rec in records if rec.get("model_id") == "deterministic"), None)

if agent_records:
    print(json.dumps({"status": "skipped", "reason": "agent-quality record exists",
                      "record_id": agent_records[0].get("intelligence_id")}))
    exit(0)

supersedes_id = tier1_record.get("intelligence_id") if tier1_record else None
tier1_assessment = tier1_record.get("typed_output", {}) if tier1_record else {}
# tier1_assessment contains: direction, structure, volatility, quantitative_features, tail_scenarios
# Use as baseline context — the agent adds qualitative synthesis (orb_implications)
print(json.dumps({"status": "proceeding", "supersedes_id": supersedes_id,
                  "tier1_direction": tier1_assessment.get("direction", "UNKNOWN"),
                  "tier1_volatility": tier1_assessment.get("volatility", "UNKNOWN"),
                  "tier1_tail_scenarios": tier1_assessment.get("tail_scenarios", [])}))
```
If an agent-quality (non-deterministic) record exists, skip. If only a deterministic Tier 1 record exists, proceed and enrich it — publish with `supersedes_id` pointing to that record.

### Step 1.5 — Fetch SPY regime inputs from Yahoo Finance (independent of MARKET snapshot)
```python
r = httpx.get(f"{BASE}/v1/market-data/regime-inputs",
              params={"days": "10"},
              headers=HEADERS, timeout=30)
regime_inputs = r.json()
# Returns: spy_returns, qqq_returns, spy_latest_close, spy_sma_50, spy_sma_200,
#          spy_above_sma_50, spy_above_sma_200, vix_latest_close, limitations
# source_type=PUBLIC_OBSERVATION — these are confirmed daily closes, not intraday quotes
print(json.dumps(regime_inputs, indent=2))
```
Use `spy_returns` from this response in Step 2 analytics. This breaks the dependency on the
ORB worker having already submitted a MARKET snapshot. If Yahoo Finance is unavailable
(check `regime_inputs["spy_available"]`), fall back to any MARKET snapshot data available,
or set volatility=UNKNOWN with limitation documented.

State in the intelligence record whether data came from `PUBLIC_OBSERVATION` (Yahoo Finance
confirmed closes) or from a `PAPER_ACTUAL` MARKET snapshot — do not conflate them.

### Step 2 — Run market analytics
```python
spy_returns = regime_inputs.get("spy_returns", [])  # from Step 1.5
qqq_returns = regime_inputs.get("qqq_returns", [])

r = httpx.post(f"{BASE}/v1/analytics/market",
               json={
                   "spy_returns": spy_returns,
                   "qqq_returns": qqq_returns,
                   "advance": 1800,           # advancing issues count (from MARKET snapshot if available)
                   "decline": 900,            # declining issues count
                   "or_open": 522.0,          # SPY opening range open (from MARKET snapshot)
                   "prev_close": 520.5,       # SPY prior session close (from regime_inputs or snapshot)
                   "bar_opens": [],           # optional intraday bar opens
                   "bar_closes": []           # optional intraday bar closes
               },
               headers=HEADERS, timeout=15)
analytics = r.json()
print(json.dumps(analytics, indent=2))
```

### Step 3 — Classify regime from analytics results

From `analytics` and `regime_inputs`:

**Volatility classification** (from confirmed closes — observation, not inference):
- `spy_realized_vol_annualized` < 0.12 → LOW
- `spy_realized_vol_annualized` 0.12–0.25 → NORMAL
- `spy_realized_vol_annualized` > 0.25 → HIGH
- `vix_latest_close` > 25 → upgrade toward HIGH regardless of realized vol

**Direction signals** (each is a signal, not a conclusion):
- `opening_gap` > +0.01 → BULLISH signal
- `opening_gap` < -0.01 → BEARISH signal
- `breadth.ad_ratio` > 2.0 → BULLISH signal
- `breadth.ad_ratio` < 0.5 → BEARISH signal
- `spy_above_sma_200=True` → structural uptrend backdrop (BULLISH signal)
- `spy_above_sma_50=False` while `spy_above_sma_200=True` → pullback within uptrend (mixed)

**Direction conclusion** — majority vote over available signals:
- Tie or fewer than 2 signals → UNKNOWN
- State how many signals supported each direction

**Structure** (from intraday data if available):
- `intraday_trend.consistency_ratio` ≥ 0.65 → TRENDING; else RANGING
- Absent intraday data → UNKNOWN

**Timing qualification:** State whether SPY returns are from confirmed closes
(PUBLIC_OBSERVATION, via `/v1/market-data/regime-inputs`) or from an intraday MARKET snapshot
(PAPER_ACTUAL). Pre-market gap figures may revise before the OR completes at 09:35 ET.

### Step 4 — Publish intelligence record
```python
from datetime import datetime, timezone, timedelta
now = datetime.now(timezone.utc).isoformat()
future = (datetime.now(timezone.utc) + timedelta(hours=4)).isoformat()
source_type = "PUBLIC_OBSERVATION" if regime_inputs.get("spy_available") else "PAPER_ACTUAL"

r = httpx.post(f"{BASE}/v1/intelligence",
               json={
                   "intelligence_id": f"market-regime-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M')}",
                   "producer_run_id": f"agent-market-regime-{session_date}",
                   "skill_name": "market-regime",
                   "skill_version": "1.1.0",
                   "model_id": os.environ.get("ALT_AGI_MODEL_ID", "agent"),
                   "context": {
                       "installation_id": os.environ.get("ALT_AGI_INSTALLATION_ID", ""),
                       "environment": os.environ.get("ALT_AGI_ENVIRONMENT", "paper"),
                       "account_ref": os.environ.get("ALT_AGI_ACCOUNT_REF", ""),
                       "strategy_id": strategy_id,
                       "strategy_version": os.environ.get("ALT_AGI_STRATEGY_VERSION", "1.0.0"),
                       "config_digest": os.environ.get("ALT_AGI_CONFIG_DIGEST", ""),
                       "data_feed": os.environ.get("ALT_AGI_DATA_FEED", "iex"),
                       "source_type": source_type,
                   },
                   "input_snapshot_ids": [],  # add MARKET snapshot IDs if imported
                   "as_of": now,
                   "valid_until": future,
                   "status": "COMPLETE",
                   "evidence": [{
                       "evidence_id": "ev-yahoo-regime-inputs",
                       "source": "YAHOO_FINANCE",
                       "source_reference": "/v1/market-data/regime-inputs",
                       "observed_at": regime_inputs.get("retrieved_at", now),
                       "available_at": regime_inputs.get("retrieved_at", now),
                       "description": f"SPY/QQQ/VIX daily bars ({source_type}, confirmed closes)",
                   }, {
                       "evidence_id": "ev-market-analytics",
                       "source": "alt-agi-analytics",
                       "source_reference": "/v1/analytics/market",
                       "observed_at": now,
                       "available_at": now,
                       "description": "Deterministic market analytics computed from daily bar data",
                   }],
                   "findings": [
                       {"finding": "Volatility classification from realized vol and VIX",
                        "evidence_ids": ["ev-yahoo-regime-inputs", "ev-market-analytics"]},
                       {"finding": "Direction signals: gap, breadth, SMA position",
                        "evidence_ids": ["ev-market-analytics", "ev-yahoo-regime-inputs"]},
                   ],
                   "metrics": {**analytics, **{
                       k: v for k, v in regime_inputs.items()
                       if k in ("spy_realized_vol_annualized", "spy_sma_50", "spy_sma_200",
                                "spy_above_sma_50", "spy_above_sma_200", "vix_latest_close")
                   }},
                   "typed_output": {
                       "direction": "BULLISH",       # determined in Step 3
                       "structure": "TRENDING",
                       "volatility": "NORMAL",
                       "methodology_id": "market-regime-v1",
                       "methodology_version": "1.1.0",
                       "observation_window_days": 10,
                       "quantitative_features": analytics,
                       "evidence_ids": ["ev-yahoo-regime-inputs", "ev-market-analytics"],
                       # Carry forward tail_scenarios from Tier 1 (or leave empty if no Tier 1)
                       "tail_scenarios": tier1_assessment.get("tail_scenarios", []),
                       # Agent-tier synthesis: qualitative implication for today's ORB session.
                       # State what BULLISH+TRENDING+NORMAL means in practice for ORB entries today,
                       # accounting for breadth, VIX level, and any tail scenarios.
                       "orb_implications": (
                           "BULLISH TRENDING with NORMAL volatility is the optimal ORB environment. "
                           "Gap-ups in this regime have historically higher follow-through probability. "
                           # Replace with your reasoning based on actual analytics values:
                           # e.g. breadth ratio, VIX level, tail_scenarios present/absent
                           "Recommend full position sizing for Tier 1 approved candidates. "
                           "Monitor for intraday reversal if opening gap exceeds 3% (high extension risk)."
                       ),
                   },
                   "typed_output_type": "MarketRegimeAssessment",
                   "supersedes_id": supersedes_id,  # links to Tier 1 deterministic record
                   "summary": "BULLISH TRENDING market, NORMAL volatility (PUBLIC_OBSERVATION, confirmed closes)",
                   "limitations": regime_inputs.get("limitations", []),
               },
               headers=HEADERS,
               timeout=30)
print(r.json())
```

## Missing-Data Behavior

- Yahoo Finance unavailable → document limitation; fall back to MARKET snapshot; if neither available → volatility=UNKNOWN
- Missing SPY returns (< 2) → volatility=UNKNOWN, structure=UNKNOWN
- Fewer than 2 direction signals → direction=UNKNOWN; publish with status=INSUFFICIENT_DATA
- API unavailable → report error, do not fabricate data

## Reasoning Discipline

**Inference labelling:** "SPY 5-day realized vol is 0.18 (observation, confirmed closes). This
falls in the NORMAL band per the threshold table (classification). Whether NORMAL volatility is
favorable for today's ORB session is an inference — it depends on the specific setup, not just
the vol level."

**Timing qualification:** State whether data is from confirmed closes (PUBLIC_OBSERVATION) or
pre-market/intraday (PAPER_ACTUAL). "Opening gap 0.3% is pre-market and may revise before the
OR completes at 09:35 ET."

**Window discipline:** "SPY realized vol 0.18 measured over 5 confirmed daily closes through
{date}. Its applicability to today's intraday session is an inference."

**Missing data naming:** If Yahoo Finance is unavailable, state: "PUBLIC_OBSERVATION SPY data
unavailable (yfinance): {limitation}. Proceeding with MARKET snapshot data only." If neither is
available, set status=INSUFFICIENT_DATA and name both sources that failed.

**Report structure:** Summary leads with regime conclusion. Findings list each signal (gap,
breadth, vol, trend, SMA position) with its evidence_id. Uncertainties named next. Missing
data named last.

## Limitations

- Does not assert regime profitability for the strategy without experiment evidence
- SPY data from Yahoo Finance may have a one-session publication lag for the most recent close
- Pre-market gap figures may revise before OR completes at 09:35 ET
- RSI thresholds (30/70) are less informative in strong trends where RSI can persist at extremes
