---
name: session-debrief
description: "Post-session outcome review — compare intelligence decisions to trade outcomes and propose ranking patches"
version: 1.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  agent:
    tags: [trading, feedback, performance, ranking, improvement, debrief]
    category: finance
    related_skills: [opportunity-ranking, catalyst-research, market-regime]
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

# Session Debrief

Compare today's intelligence decisions to actual trade outcomes. Identify patterns where
the ranking overestimated or underestimated candidate quality. Propose concrete ranking
weight patches and catalyst classification patches as an `ExperimentResult` record.

**All data access goes through the alt-agi REST API. Never write raw SQL.**

This skill implements the post-trade feedback loop: intelligence is only as good as its
ability to learn from outcome data. The patches proposed here feed into the next session's
deterministic tier via the experiment framework.

**Do not assert causation.** "NVDA ranked #1 had a negative outcome" is an observation.
"The ranking failed on NVDA" is an inference that requires multi-session validation.

## When to Use

Load when:
- Session has closed (after 16:00 ET) and trade outcomes are available.
- Explicitly asked to review session performance or generate improvement hypotheses.
- Running a weekly or monthly improvement cycle.

Skip when:
- No trade outcome data exists for today's session (TRADE_OUTCOME snapshots absent).
- Already ran debrief for this session (ExperimentResult with today's session date exists).
- Performance data completeness is UNAVAILABLE (all_costs_known=False and < 3 trades).

## Available REST Endpoints

| REST Endpoint | Purpose |
|---|---|
| `GET /v1/intelligence` | Retrieve today's CandidateRanking, MarketRegimeAssessment, CatalystAssessment |
| `GET /v1/snapshots` | Retrieve TRADE_OUTCOME snapshots |
| `POST /v1/analytics/performance` | Compute session performance statistics |
| `POST /v1/experiments` | Create a new experiment specification |
| `POST /v1/experiments/{id}/results` | Publish the debrief as an ExperimentResult |

## Procedure

### Step 1 — Load today's intelligence
```python
import httpx, os, json
BASE = os.environ.get("ALT_AGI_API_URL", "http://127.0.0.1:8090")
HEADERS = {"Authorization": f"Bearer {os.environ.get('ALT_AGI_API_TOKEN','')}",
           "Content-Type": "application/json"}
strategy_id = os.environ.get("ALT_AGI_STRATEGY_ID", "ALT-ORB-01")

r_ranking = httpx.get(f"{BASE}/v1/intelligence",
    params={"environment": os.environ.get("ALT_AGI_ENVIRONMENT", "paper"),
            "typed_output_type": "CandidateRanking", "strategy_id": strategy_id,
            "exclude_expired": "false", "limit": "1"},
    headers=HEADERS, timeout=15)
r_catalyst = httpx.get(f"{BASE}/v1/intelligence",
    params={"environment": os.environ.get("ALT_AGI_ENVIRONMENT", "paper"),
            "typed_output_type": "CatalystAssessment", "strategy_id": strategy_id,
            "exclude_expired": "false", "limit": "1"},
    headers=HEADERS, timeout=15)
r_regime = httpx.get(f"{BASE}/v1/intelligence",
    params={"environment": os.environ.get("ALT_AGI_ENVIRONMENT", "paper"),
            "typed_output_type": "MarketRegimeAssessment", "strategy_id": strategy_id,
            "exclude_expired": "false", "limit": "1"},
    headers=HEADERS, timeout=15)

ranking_record = r_ranking.json().get("items", [None])[0]
catalyst_record = r_catalyst.json().get("items", [None])[0]
regime_record = r_regime.json().get("items", [None])[0]

if not ranking_record:
    print(json.dumps({"status": "skipped", "reason": "No CandidateRanking found"}))
    exit(0)

rankings = (ranking_record.get("typed_output") or {}).get("rankings", [])
print(json.dumps({"rankings_loaded": len(rankings), "top3": [r["symbol"] for r in rankings[:3]]}))
```

### Step 2 — Load trade outcomes
```python
r_outcomes = httpx.get(f"{BASE}/v1/snapshots",
    params={"environment": os.environ.get("ALT_AGI_ENVIRONMENT", "paper"),
            "snapshot_type": "TRADE_OUTCOME", "strategy_id": strategy_id, "limit": "5"},
    headers=HEADERS, timeout=15)
outcome_snapshots = r_outcomes.json().get("items", [])
print(json.dumps({"outcome_snapshots": len(outcome_snapshots)}))

closed_trades = []
for snap in outcome_snapshots:
    payload = snap.get("payload") or {}
    closed_trades.extend(payload.get("closed_trades", []))

if not closed_trades:
    print(json.dumps({"status": "skipped", "reason": "No closed trades in TRADE_OUTCOME snapshots"}))
    exit(0)

print(json.dumps({"closed_trades": len(closed_trades)}))
```

### Step 3 — Compute performance statistics
```python
r_perf = httpx.post(f"{BASE}/v1/analytics/performance",
    json={"trades": [{"gross_pnl": str(t.get("gross_pnl", 0)),
                      "costs_known": t.get("costs_known", False)} for t in closed_trades]},
    headers=HEADERS, timeout=15)
perf_stats = r_perf.json()
print(json.dumps(perf_stats))
```

### Step 4 — Match intelligence to outcomes

For each closed trade, match the symbol against the CandidateRanking to determine:
- Was this symbol `approved` or `doubtful` by the intelligence?
- What was the `predicted_return_pct` vs the actual `gross_pnl`?
- Was there a catalyst? Was it CONFIRMED or UNVERIFIED?
- Did the actual outcome match the catalyst type prediction?
- Did the market regime prediction hold through the OR window?

```python
rank_lookup = {r["symbol"]: r for r in rankings}
outcome_by_symbol = {}
for trade in closed_trades:
    sym = trade.get("symbol", "")
    pnl = float(trade.get("gross_pnl") or 0)
    outcome_by_symbol.setdefault(sym, []).append(pnl)

approved_pnls = []
doubtful_pnls = []
catalyst_hit = []
catalyst_miss = []
prediction_errors = []  # (symbol, predicted_return_pct, actual_pct, error)

for sym, pnls in outcome_by_symbol.items():
    ranking = rank_lookup.get(sym, {})
    tier = ranking.get("tier", "unknown")
    total_pnl = sum(pnls)

    if tier == "approved":
        approved_pnls.append(total_pnl)
    elif tier == "doubtful":
        doubtful_pnls.append(total_pnl)

    # Check prediction accuracy using predicted_return_pct and risk_estimate_pct
    pred_ret = ranking.get("predicted_return_pct")
    risk_est = ranking.get("risk_estimate_pct")
    if pred_ret is not None:
        # Approximate actual return pct from PnL (requires position size context)
        # Note: without entry price and quantity, we can only assess sign direction
        prediction_correct = (total_pnl > 0 and pred_ret > 0)
        if not prediction_correct and abs(total_pnl) > 0:
            prediction_errors.append({
                "symbol": sym, "predicted_return_pct": pred_ret,
                "risk_estimate_pct": risk_est, "actual_pnl_sign": "positive" if total_pnl > 0 else "negative",
            })

    # Check catalyst accuracy
    catalysts = (catalyst_record.get("typed_output") or {}).get("catalysts", []) if catalyst_record else []
    cat = next((c for c in catalysts if c.get("symbol") == sym), None)
    if cat and cat.get("status") == "CONFIRMED":
        if total_pnl > 0:
            catalyst_hit.append(sym)
        else:
            catalyst_miss.append(sym)

analysis = {
    "approved_avg_pnl": sum(approved_pnls)/len(approved_pnls) if approved_pnls else None,
    "doubtful_avg_pnl": sum(doubtful_pnls)/len(doubtful_pnls) if doubtful_pnls else None,
    "catalyst_hit_count": len(catalyst_hit),
    "catalyst_miss_count": len(catalyst_miss),
    "catalyst_hit_rate": len(catalyst_hit)/(len(catalyst_hit)+len(catalyst_miss)) if (catalyst_hit or catalyst_miss) else None,
    "prediction_errors": prediction_errors[:5],
}
print(json.dumps(analysis))
```

### Step 5 — Reason about weight patches

Based on the analysis in Step 4, reason about whether the current ranking weights are well-calibrated.

**Reasoning framework:**

- **If `approved_avg_pnl` < `doubtful_avg_pnl`**: the ranking is anti-correlated. Investigate
  whether the gate threshold (top 50%), catalyst weights, or gap quality multiplier need
  adjustment. This is a signal to widen the gate or reweight features.

- **If `catalyst_hit_rate` < 0.4**: catalyst boost may be overweighted. CONFIRMED keyword-match
  catalysts without text analysis are noisy. The agent tier (catalyst-research) needs to be
  enabled to validate CONFIRMED status via text reasoning before boosting.

- **If `prediction_errors` are directionally consistent** (e.g., all false-positive for a specific
  catalyst type): the catalyst_boost weight for that type may be calibrated too high.

- **If regime was BULLISH+TRENDING but performance was poor**: check if gap quality or AH
  confirmation was predictive. Regime may be LAGGING intraday conditions.

Propose specific patches:
```python
ranking_weight_patches = [
    # Examples — fill in based on your reasoning above
    # {"feature": "catalyst_gap_term", "current_weight": "0.2",
    #  "proposed_weight": "0.15",
    #  "reason": "CONFIRMED keyword-match catalyst hit rate below 40% — text verification needed"},
    # {"feature": "gap_quality", "current_weight": "0.7",
    #  "proposed_weight": "0.8",
    #  "reason": "Gapping candidates outperformed non-gapping regardless of catalyst"},
]
catalyst_instruction_patches = [
    # Examples
    # {"instruction": "require_text_verification",
    #  "value": True,
    #  "reason": "Keyword-matched CONFIRMED status overestimated — agent tier must read filing text"},
]
```

### Step 6 — Publish as ExperimentResult
```python
from datetime import datetime, timezone
now = datetime.now(timezone.utc).isoformat()
session_date = datetime.now(timezone.utc).strftime('%Y-%m-%d')
experiment_id = f"session-debrief-{session_date}"

# Create experiment specification
r_exp = httpx.post(f"{BASE}/v1/experiments",
    json={
        "experiment_id": experiment_id,
        "hypothesis": f"Session debrief {session_date}: identifies which ranking features are well-calibrated",
        "baseline_strategy_id": strategy_id,
        "baseline_strategy_version": "1.0.0",
        "baseline_config_digest": "",
        "observed_problem": f"Post-session outcome review — {len(closed_trades)} trades analyzed",
        "supporting_evidence": [ranking_record.get("intelligence_id", "")],
        "proposed_change": str(ranking_weight_patches),
        "expected_mechanism": "Adjusting weights based on realized outcome correlation",
        "required_datasets": ["TRADE_OUTCOME snapshots", "CandidateRanking intelligence"],
        "evaluation_metrics": ["approved_avg_pnl", "catalyst_hit_rate", "ranking_direction_accuracy"],
        "evaluation_periods": [session_date],
        "transaction_cost_assumptions": "Gross PnL used — net unavailable without full cost attribution",
        "acceptance_criteria": ["approved_avg_pnl > 0", "catalyst_hit_rate > 0.5"],
        "out_of_sample_methodology": "Apply patches to next session; compare to this session baseline",
        "created_at": now,
    },
    headers=HEADERS, timeout=15)
exp_resp = r_exp.json()
print(json.dumps(exp_resp))

# Publish ExperimentResult with all debrief findings
r_result = httpx.post(f"{BASE}/v1/experiments/{experiment_id}/results",
    json={
        "result_id": f"debrief-{session_date}-{datetime.now(timezone.utc).strftime('%H%M')}",
        "experiment_id": experiment_id,
        "source_type": "PAPER_ACTUAL",
        "baseline_metrics": {**perf_stats, "total_trades": len(closed_trades)},
        "variant_metrics": {
            **analysis,
            "ranking_weight_patches": ranking_weight_patches,
            "catalyst_instruction_patches": catalyst_instruction_patches,
            "regime_direction": (regime_record.get("typed_output") or {}).get("direction", "UNKNOWN") if regime_record else "UNKNOWN",
            "regime_model_id": regime_record.get("model_id", "unknown") if regime_record else "unknown",
        },
        "comparison": {
            "approved_vs_doubtful_pnl_diff": (
                (sum(approved_pnls)/len(approved_pnls) if approved_pnls else 0) -
                (sum(doubtful_pnls)/len(doubtful_pnls) if doubtful_pnls else 0)
            ),
            "ranking_direction_correct": (sum(approved_pnls)/len(approved_pnls) if approved_pnls else 0) > 0,
            "catalyst_signal_quality": "sufficient" if len(catalyst_hit) + len(catalyst_miss) >= 3 else "insufficient_sample",
        },
        "limitations": [
            "Single session sample — insufficient for statistical significance",
            "Gross PnL only — net figures require trade cost attribution",
            "Patches are proposals requiring multi-session validation before applying",
            "Without entry price and quantity, prediction accuracy is direction-only (not magnitude)",
        ],
        "acceptance_met": None,
        "recorded_at": now,
    },
    headers=HEADERS, timeout=15)
print(r_result.json())
```

## Reasoning Discipline

**Observation vs inference:** State what the data shows before interpreting it. "The approved
tier had a lower average PnL than the doubtful tier" is an observation. "The ranking weights
are miscalibrated" is an inference that requires multiple sessions to support.

**Single session is not statistically significant.** Always note in the patches that they
are directional proposals requiring multi-session backtesting before applying to the
deterministic ranking weights.

**Distinguish data quality issues.** If closed_trades is empty or outcome_completeness=PARTIAL,
state this explicitly and limit conclusions accordingly. Do not propose patches based on
insufficient data.

**Agent tier impact.** If the CandidateRanking has `model_id="deterministic"`, the catalyst
assessment used keyword matching only. The catalyst_hit_rate may be artificially low due to
unverified CONFIRMED status. Enable the agent tier (ALT_AGI_AGENT_URL) to get text-verified
catalyst assessments before drawing conclusions about catalyst weight calibration.

## Limitations

- Single-session sample is insufficient for weight adjustment decisions — use as directional signal
- TRADE_OUTCOME snapshots may be incomplete if the ORB worker did not publish them
- Closed trades without cost attribution (costs_known=False) cannot accurately compute net performance
- Ranking weight patches require human review and multi-session backtesting before applying
- Without full position size data, prediction accuracy assessment is limited to direction only
