---
name: strategy-optimization
description: "Identify weaknesses in ALT-ORB-01 performance history and generate falsifiable research hypotheses. Load when asked to generate improvement hypotheses, identify strategy weaknesses, or create experiment specifications from performance data."
version: 1.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [trading, strategy, optimization, hypothesis, experiments, ALT-ORB-01]
    category: finance
    related_skills: [performance-evaluation, quantitative-research]
---

# Strategy Optimization

Identify weaknesses in ALT-ORB-01 historical outcomes and generate structured,
falsifiable research hypotheses as `ExperimentSpecification` records. This skill
does **not** modify strategy source code, activate any policy, or deploy changes.

**All hypotheses require independent experimental validation via the
quantitative-research skill before any consideration for activation.**

## When to Use

Load this skill when:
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

## Available Tools

| MCP Tool | Purpose |
|---|---|
| `httpx call to /v1/list_intelligence` | Retrieve performance and execution history |
| `httpx call to /v1/calculate_performance_metrics` | Compute aggregate statistics across sessions |
| `httpx call to /v1/create_experiment` | Register hypothesis as an ExperimentSpecification |
| `httpx call to /v1/publish_intelligence` | Publish the hypothesis intelligence record |

## Procedure

1. **Load performance history** — call `httpx call to /v1/list_intelligence` with
   `typed_output_type=PerformanceEvaluation`. Collect records for the analysis period.

2. **Compute aggregate statistics** — call `httpx call to /v1/calculate_performance_metrics`
   across all sessions. Build a combined trade list.

3. **Identify patterns** warranting a hypothesis (minimum evidence thresholds):
   - Win rate < 45% over ≥20 sessions → candidate quality or entry timing hypothesis.
   - Avg adverse slippage > 15 bps over ≥10 sessions → execution profile hypothesis.
   - Max drawdown > 8% → risk parameter hypothesis.
   - Each pattern requires ≥10 data points; never generate from a single anomalous session.

4. **Generate ONE ExperimentSpecification per identified pattern**:
   - `baseline_strategy_id`: ALT-ORB-01
   - `baseline_config_digest`: actual digest from the performance records
   - `observed_problem`: specific metric with actual value and session count
   - `supporting_evidence`: list of performance evidence_ids
   - `proposed_change`: testable, scoped change (not vague)
   - `acceptance_criteria`: predeclared before evaluation (e.g., "variant win_rate > baseline + 5pp AND max_drawdown not worse")
   - `out_of_sample_methodology`: walk-forward or time-series split

5. **Register experiment** — call `httpx call to /v1/create_experiment` with the spec.

6. **Publish intelligence** — call `httpx call to /v1/publish_intelligence` with:
   - `skill_name`: `strategy-optimization`
   - `typed_output_type`: `ExperimentSpecification`

## Missing-Data Behavior

- Insufficient history (< 20 sessions) → status=INSUFFICIENT_DATA; no hypotheses published.
- Single anomalous session → not sufficient for hypothesis generation.

## Pitfalls

- Do not generate hypotheses from in-sample optimization results alone.
- Multiple testing: each additional hypothesis increases false discovery risk.
- Do not activate any hypothesis without validated out-of-sample quantitative-research results.

## Limitations

- Does not modify alt-backend strategy source code.
- Hypotheses are falsifiable proposals, not proven improvements.
- The contextual ranking hypothesis must be evaluated independently before activation.
