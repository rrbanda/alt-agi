---
name: performance-evaluation
description: "Calculate win rate, expectancy, Sortino, Calmar, VaR"
version: 1.1.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  agent:
    tags: [trading, performance, win-rate, expectancy, drawdown, sortino, calmar, var]
    category: finance
    related_skills: [execution-analysis, strategy-optimization]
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

# Performance Evaluation

Calculate authoritative closed-trade performance statistics from the PERFORMANCE snapshot.
Distinguishes PAPER_ACTUAL from HISTORICAL_REPLAY results. Unknown costs remain null — never
imputed as zero.

**Do not mix PAPER_ACTUAL and HISTORICAL_REPLAY outcomes in a single record.**

**All data access goes through the alt-agi REST API. Never write raw SQL or DuckDB queries.**

## When to Use

Load when:
- A PERFORMANCE snapshot is available after a session or over a period.
- Asked to evaluate trading performance, calculate metrics, or assess results.
- Preparing inputs for strategy-optimization or quantitative-research skills.

Skip when:
- No PERFORMANCE snapshot exists.
- Already ran and a valid performance record exists for this period.

## Prerequisites

- A PERFORMANCE snapshot in the intelligence store with closed trade records.

## Available REST Endpoints

| REST Endpoint | Purpose |
|---|---|
| `GET /v1/snapshots` | Find PERFORMANCE snapshot |
| `GET /v1/snapshots/{id}` | Load closed trades and equity curve |
| `POST /v1/analytics/performance` | Compute all statistics including Sortino, Calmar, VaR, IR |
| `POST /v1/intelligence` | Store the performance evaluation record |

## Procedure

### 1. Load PERFORMANCE snapshot
```python
import httpx, os, json
BASE = os.environ.get("ALT_AGI_API_URL", "http://127.0.0.1:8090")
HEADERS = {"Authorization": f"Bearer {os.environ.get('ALT_AGI_API_TOKEN','')}",
           "Content-Type": "application/json"}
strategy_id = os.environ.get("ALT_AGI_STRATEGY_ID", "ALT-ORB-01")

r = httpx.get(f"{BASE}/v1/snapshots",
              params={"environment": os.environ.get("ALT_AGI_ENVIRONMENT", "paper"),
                      "snapshot_type": "PERFORMANCE", "strategy_id": strategy_id},
              headers=HEADERS, timeout=15)
snapshot = r.json().get("items", [{}])[0]
payload = snapshot.get("payload", {})
source_type = snapshot.get("context", {}).get("source_type", "")
```
Confirm source_type (PAPER_ACTUAL vs HISTORICAL_REPLAY). Do not mix these in a single record.

### 2. Call `POST /v1/analytics/performance` with full inputs
```python
trades = payload.get("closed_trades", [])
equity_curve = payload.get("equity_curve", [])

# Derive period returns from equity curve: (eq[i]-eq[i-1])/eq[i-1]
returns = []
for i in range(1, len(equity_curve)):
    prev = float(equity_curve[i-1])
    curr = float(equity_curve[i])
    if prev > 0:
        returns.append((curr - prev) / prev)

r = httpx.post(f"{BASE}/v1/analytics/performance",
               json={
                   "trades": trades,
                   "equity_curve": equity_curve,
                   "equity_start": str(payload.get("equity_start")) if payload.get("equity_start") else None,
                   "equity_end": str(payload.get("equity_end")) if payload.get("equity_end") else None,
                   "deposits": str(payload.get("deposits", "0")),
                   "withdrawals": str(payload.get("withdrawals", "0")),
                   # Extended risk metrics — derived from equity curve
                   "returns": [str(round(r, 8)) for r in returns],
                   # benchmark_returns: from shadow_mode counterfactual if available, else omit
                   "benchmark_returns": payload.get("baseline_returns", []),
                   "risk_free_rate": "0",
                   "periods_per_year": 252,
               },
               headers=HEADERS, timeout=15)
metrics = r.json()
```

### 3. Record all results
```
win_count, loss_count, breakeven_count
gross_realized_pnl          — always computed
net_realized_pnl            — null unless all_costs_known=True
avg_win_gross, avg_loss_gross — null if no wins/losses (not zero)
win_rate                    — null if 0 trades
expectancy_gross            — null if 0 trades
profit_factor               — null if no losses
max_drawdown                — null if < 2 equity observations
modified_dietz_return       — null if equity_start=0
sortino_ratio               — null if < 2 returns or all returns non-negative
                              (more appropriate than Sharpe for ORB's asymmetric profile)
historical_var_95           — null if < 20 return observations
                              (positive = 1-day loss threshold exceeded only 5% of sessions)
calmar_ratio                — null if max_drawdown=0 or returns unavailable
                              (annualized return / max drawdown depth)
information_ratio           — null if benchmark_returns unavailable or length mismatch
                              (use shadow_mode counterfactual as benchmark)
```

### 4. Publish intelligence
```python
from datetime import datetime, timezone, timedelta
now = datetime.now(timezone.utc).isoformat()
future = (datetime.now(timezone.utc) + timedelta(hours=4)).isoformat()

r = httpx.post(f"{BASE}/v1/intelligence",
               json={
                   "intelligence_id": f"perf-eval-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M')}",
                   "skill_name": "performance-evaluation",
                   "skill_version": "1.1.0",
                   "typed_output_type": "PerformanceEvaluation",
                   "metrics": metrics,
                   # source_type must match the PERFORMANCE snapshot
                   # ... full record fields
               },
               headers=HEADERS, timeout=30)
```

## Expected Values (from mandate §21)

| Trades | Gross P&L | Win Rate | Expectancy | Profit Factor |
|---|---|---|---|---|
| +100, -50, +75, -25 | 100 | 50% | 25 | 175/75 ≈ 2.333 |

| Equity Curve | Max Drawdown |
|---|---|
| 100000, 105000, 94500, 110000 | 10% (105000→94500) |

## Missing-Data Behavior

- Zero trades → all rate/ratio metrics null with reason "no_trades".
- Unknown costs → net_realized_pnl=null; all_costs_known=False.
- Single equity observation → max_drawdown=null.
- Zero equity_start → modified_dietz_return=null.
- Fewer than 2 returns → sortino_ratio=null.
- Fewer than 20 returns → historical_var_95=null.
- Zero max_drawdown → calmar_ratio=null (infinite is not meaningful).

## Reasoning Discipline

**Inference labelling:** "Win rate 52% over 23 sessions (observation). This is above the 50%
breakeven mark (classification). Whether 52% over 23 sessions represents a durable edge or
sampling variation is an inference — 23 sessions is below the 30-session threshold for
statistical confidence."

**Sortino context:** "Sortino 1.84 (23 sessions, risk_free_rate=0, periods_per_year=252).
Sortino penalizes only downside volatility — appropriate for ORB's asymmetric profile where
losses are cut early. A Sortino > 1.0 indicates excess return per unit of downside risk over
the measurement window (inference: not a guarantee of future performance)."

**VaR context:** "Historical 95% VaR: 1.8% per session. Based on the observed distribution,
losses exceeded 1.8% of session equity only 5% of observed sessions (this is a historical
measure, not a forward prediction)."

**Lesson pattern:** When the evaluation window is short relative to the thesis horizon, state:
"23 sessions may say little about a thesis with a multi-week development horizon. The P&L over
this window does not confirm which specific intelligence assessments were correct or incorrect —
only that the session outcomes aggregated positively or negatively."

**Report structure:** "23-session paper performance: 52% win rate, $1,240 gross expectancy per
session, Sortino 1.84, max drawdown 4.2%, historical VaR 95% = 1.8%. Net P&L unavailable
(costs_known=False for 7 trades). Information ratio vs shadow baseline: 0.42 (inference: weak
signal — only 23 sessions)."

## Pitfalls

- Profit factor is undefined when there are no losing trades — report null, not infinity.
- Do not mix Paper actual and replay outcomes in a single record.
- Expectancy uses gross P&L when net is unavailable — label accordingly.
- Sortino=None when all returns are non-negative does NOT mean unlimited upside — it means
  the ratio is not informative for the measurement period.

## Limitations

- Does not mix PAPER_ACTUAL and HISTORICAL_REPLAY outcomes in a single record.
- Net P&L is null when any trade has costs_known=False — costs are never imputed.
- Maximum drawdown requires at least 2 equity observations.
- Modified Dietz return is undefined when starting equity is zero.
- Sortino, VaR, Calmar, IR require the return series — computed from equity_curve if available.
