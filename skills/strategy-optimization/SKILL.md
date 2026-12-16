---
name: strategy-optimization
description: "Generate hypotheses from performance history"
version: 1.1.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  agent:
    tags: [trading, strategy, optimization, hypothesis, experiments]
    category: finance
    related_skills: [performance-evaluation, quantitative-research]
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

# Strategy Optimization

Identify weaknesses in historical outcomes and generate structured, falsifiable research
hypotheses as `ExperimentSpecification` records. This skill does **not** modify strategy source
code, activate any policy, or deploy changes.

**All hypotheses require independent experimental validation via the quantitative-research
skill before any consideration for activation.**

**All data access goes through the alt-agi REST API. Never write raw SQL or DuckDB queries.**

## When to Use

Load when:
- Performance history (≥20 sessions) is available.
- Asked to generate improvement hypotheses or identify strategy weaknesses.
- Preparing experiment specifications for quantitative-research skill.

Skip when:
- Fewer than 10 sessions of performance data available (return INSUFFICIENT_DATA).
- Already have open experiments covering the same observed problem.

## Prerequisites

- Performance intelligence records (from performance-evaluation skill) for the analysis period.
- Optional: execution intelligence records (from execution-analysis skill).
- Optional: candidate ranking history.

## Available REST Endpoints

| REST Endpoint | Purpose |
|---|---|
| `GET /v1/intelligence` | Retrieve performance and execution history |
| `POST /v1/analytics/performance` | Compute aggregate statistics across sessions |
| `POST /v1/experiments` | Register hypothesis as an ExperimentSpecification |
| `POST /v1/intelligence` | Publish the hypothesis intelligence record |

## Procedure

### 1. Load performance history
```python
import httpx, os, json
BASE = os.environ.get("ALT_AGI_API_URL", "http://127.0.0.1:8090")
HEADERS = {"Authorization": f"Bearer {os.environ.get('ALT_AGI_API_TOKEN','')}",
           "Content-Type": "application/json"}
strategy_id = os.environ.get("ALT_AGI_STRATEGY_ID", "ALT-ORB-01")

r = httpx.get(f"{BASE}/v1/intelligence",
              params={"environment": os.environ.get("ALT_AGI_ENVIRONMENT", "paper"),
                      "typed_output_type": "PerformanceEvaluation",
                      "strategy_id": strategy_id, "exclude_expired": "false"},
              headers=HEADERS, timeout=15)
records = r.json().get("items", [])
```

### 2. Compute aggregate statistics
```python
all_trades = []
equity_curves = []
for rec in records:
    all_trades.extend(rec.get("metrics", {}).get("trades", []))
    eq = rec.get("metrics", {}).get("equity_curve", [])
    if eq:
        equity_curves.extend(eq)

r = httpx.post(f"{BASE}/v1/analytics/performance",
               json={"trades": all_trades, "equity_curve": equity_curves},
               headers=HEADERS, timeout=15)
aggregate = r.json()
```

### 3. Identify patterns warranting hypotheses
Minimum evidence thresholds — do not generate from a single anomalous session:

| Pattern | Threshold | Minimum sessions |
|---|---|---|
| Win rate < 45% | ≥20 sessions | Candidate quality or entry timing hypothesis |
| Avg adverse slippage > 15 bps | ≥10 sessions | Execution profile hypothesis |
| Max drawdown > 8% | ≥10 sessions | Risk parameter hypothesis |
| Sortino < 0.5 | ≥20 sessions | Risk-adjusted return hypothesis |

### 4. Generate ONE ExperimentSpecification per identified pattern
```python
r = httpx.post(f"{BASE}/v1/experiments",
               json={
                   "experiment_id": f"exp-{strategy_id}-{datetime.now(timezone.utc).strftime('%Y%m%d')}",
                   "hypothesis": "Excluding candidates with NONE_FOUND catalyst status improves win rate",
                   "baseline_strategy_id": strategy_id,
                   "baseline_strategy_version": "1.0.0",
                   "baseline_config_digest": "...",  # from actual performance records
                   "observed_problem": f"Win rate {aggregate.get('win_rate', 'N/A')} over {len(records)} sessions",
                   "supporting_evidence": [rec["intelligence_id"] for rec in records],
                   "proposed_change": "Filter: exclude static_eligible candidates with catalyst_status=NONE_FOUND",
                   "expected_mechanism": "Candidates with no catalyst lack the news-driven momentum that sustains OR breakouts",
                   "required_datasets": ["CANDIDATES", "PERFORMANCE"],
                   "evaluation_metrics": ["win_rate", "expectancy_gross", "sortino_ratio"],
                   "evaluation_periods": ["YYYY-MM-DD/YYYY-MM-DD"],
                   "transaction_cost_assumptions": "COST_RESERVE_PER_SHARE",
                   "acceptance_criteria": [
                       "variant win_rate > baseline + 5pp",
                       "variant max_drawdown <= baseline max_drawdown",
                   ],
                   "out_of_sample_methodology": "Walk-forward: train on first 60%, test on last 40%",
                   "created_at": now,
               },
               headers=HEADERS, timeout=15)
```

### 5. Publish intelligence
```python
r = httpx.post(f"{BASE}/v1/intelligence",
               json={
                   "skill_name": "strategy-optimization",
                   "typed_output_type": "ExperimentSpecification",
                   # ... full record fields
               },
               headers=HEADERS, timeout=30)
```

## Missing-Data Behavior

- Insufficient history (< 10 sessions) → status=INSUFFICIENT_DATA; no hypotheses published.
- Single anomalous session → not sufficient for hypothesis generation; document and stop.

## Reasoning Discipline

**Inference labelling:** "Win rate is 41% over 23 sessions (observation). This falls below the
45% threshold defined in the procedure (classification). The hypothesis that candidate quality or
entry timing is a contributing factor is an inference — alternative explanations (regime,
execution, small sample) are not excluded and must be stated."

**Multiple testing discipline:** Each additional hypothesis generated from the same performance
dataset increases false discovery risk. If generating more than one hypothesis from a single
analysis period, note: "Three hypotheses generated from the same 23-session dataset. Each
additional hypothesis tested raises the probability of at least one false positive. All require
independent out-of-sample validation."

**Minimum evidence discipline:** State the sample size for each identified pattern. "Win rate
41% (23 sessions) — above the 10-session minimum but below the 20-session preferred threshold.
Treat this hypothesis as exploratory until ≥20 sessions accumulated."

**Report structure:** "1 hypothesis generated: win rate 41% over 23 sessions suggests candidate
quality or timing issue. Proposed change: add catalyst filter to exclude NONE_FOUND symbols.
Acceptance criteria pre-declared: variant win_rate > 46% AND max_drawdown not worse.
Out-of-sample methodology: walk-forward, hold out last 10 sessions."

## Pitfalls

- Do not generate hypotheses from in-sample optimization results alone.
- Multiple testing: each additional hypothesis increases false discovery risk.
- Do not activate any hypothesis without validated out-of-sample quantitative-research results.

## Limitations

- Does not modify strategy source code.
- Hypotheses are falsifiable proposals, not proven improvements.
- The contextual ranking hypothesis must be evaluated independently before activation.
