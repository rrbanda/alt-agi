---
name: strategy-optimization
version: 1.0.0
skill_id: ALT-AGI-SKILL-07
output_type: ExperimentSpecification
---

# Skill: strategy-optimization

## Purpose

Identify weaknesses in existing strategy outcomes and generate structured, falsifiable
hypotheses for improvement. Does NOT modify strategy source code. Does NOT activate
any policy. All hypotheses require independent experimental validation before use.

## Invocation conditions

- Run after sufficient PERFORMANCE history is available (≥ 20 sessions recommended).
- Requires PERFORMANCE snapshot(s) and optional EXECUTIONS and CANDIDATES history.

## Required inputs

| Field | Source | Notes |
|---|---|---|
| performance_records | PERFORMANCE intel history | Closed trade outcomes |
| execution_records | EXECUTIONS intel | Slippage, fill ratios |
| candidate_records | CANDIDATES intel | Baseline candidate ranking |
| strategy_config | ALT-ORB-01 config digest | Exact baseline parameters |

## Available tools (implemented)

- `analytics.performance.trade_statistics` — identify weak patterns
- `analytics.performance.maximum_drawdown` — drawdown analysis
- `analytics.execution.order_outcome_summary` — execution deficiencies
- `analytics.research.assess_limitations` — research validity bounds
- `API: POST /v1/analytics/performance` — performance pipeline
- `API: POST /v1/experiments` — register hypothesis as experiment spec

## Deterministic analytical procedure

1. Load performance history. Compute session-level statistics.
2. Identify patterns warranting hypothesis:
   - Win rate < 45% over ≥ 20 sessions → candidate quality hypothesis.
   - Avg slippage > 15 bps → execution profile hypothesis.
   - Max drawdown > 8% → risk parameter hypothesis.
   - Any metric anomaly supported by ≥ 10 data points.
3. For each identified pattern, generate ONE ExperimentSpecification:
   - Exact baseline_strategy_id and config_digest.
   - Specific observed_problem with supporting_evidence references.
   - Proposed_change must be testable and scoped.
   - Predeclared acceptance_criteria before evaluation.
   - Explicit out_of_sample_methodology.
4. Register experiment spec via POST /v1/experiments.
5. Publish ExperimentSpecification as typed_output.

## Evidence requirements

- Each hypothesis must cite performance or execution evidence_ids.
- Do not generate a hypothesis from fewer than 10 observations.

## Structured output contract

```json
{
  "experiment_id": "exp-rvol-rank-001",
  "hypothesis": "Contextual ranking of ORB candidates by relative volume may improve portfolio win rate.",
  "baseline_strategy_id": "ALT-ORB-01",
  "baseline_strategy_version": "1.0.0",
  "baseline_config_digest": "...",
  "observed_problem": "Win rate 42% over 25 sessions with uniform candidate allocation.",
  "supporting_evidence": ["ev-perf-001"],
  "proposed_change": "Apply contextual-rvol-v1 ranking; reduce risk multiplier for ranks 11-20.",
  "expected_mechanism": "Higher RVOL candidates have demonstrated stronger breakout velocity.",
  "required_datasets": ["CANDIDATES snapshots", "PERFORMANCE snapshots", "minute bars"],
  "evaluation_metrics": ["win_rate", "expectancy_gross", "max_drawdown"],
  "evaluation_periods": ["2026-01-01/2026-03-31"],
  "transaction_cost_assumptions": "COST_RESERVE_PER_SHARE from orb_portfolio.py",
  "acceptance_criteria": ["variant win_rate > baseline + 5pp", "max_drawdown not worse"],
  "out_of_sample_methodology": "Walk-forward 60/20 day windows"
}
```

## Missing-data handling

- Insufficient history (< 20 sessions) → status=INSUFFICIENT_DATA; no hypotheses published.
- Single anomalous session → not sufficient for hypothesis generation.

## Limitations

- Does not modify alt-backend strategy source code.
- Hypotheses are falsifiable proposals, not proven improvements.
- The first research hypothesis (contextual ranking) must be evaluated before activation.
- Multiple testing: each additional hypothesis increases false discovery risk.
