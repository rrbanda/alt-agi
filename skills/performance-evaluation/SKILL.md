---
name: performance-evaluation
description: "Evaluate strategy performance over one or more sessions from PERFORMANCE snapshots (win rate, expectancy, drawdown, risk ratios) and publish an advisory performance analysis"
version: 2.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [trading, performance, risk, advisory, alt-agi]
    related_skills: [session-debrief, quantitative-research]
required_environment_variables: []
---

# Performance Evaluation

Read the `altagi-context` skill (shared rules) first.

## When to Use

- On demand: "evaluate the last N sessions", "how did the strategy do this week".
- Args: `strategy_id` (default `ALT-ORB-01`), `environment` (default `paper`), and
  either `session_date` or `sessions` (how many recent sessions; default 20, max 60).

## Procedure

1. `list_snapshots(snapshot_type="PERFORMANCE", environment=..., session_date=...)`
   (or without `session_date`, `limit` = sessions) to find the snapshots.
2. For each snapshot, `get_performance(performance_snapshot_id)`. Copy the returned
   statistics; risk ratios (Sortino, VaR, Calmar, IR) are only present when a return
   series exists — if absent, say so rather than estimating.
3. Look for patterns across sessions (e.g. losses concentrated in a regime label,
   costs unknown on many trades). Ground each observation in snapshot ids.
4. For a pattern worth testing, write it as an observation-grounded hypothesis in the
   analysis and name the catalog parameter(s) it maps to (`get_experiment_catalog`), or
   say it is not backtestable. The scheduled strategy-optimization run turns hypotheses
   into runnable experiments; do not call `create_experiment` here.
5. `publish_advisory_analysis(skill_name="performance-evaluation",
   analysis_kind="PERFORMANCE_ANALYSIS", ...)` with the
   metrics quoted in observations and the snapshot ids in `input_snapshot_ids`.

## Pitfalls

- Fewer than ~20 trades: rates are noisy — state the sample size in the summary.
- `all_costs_known = false` means net figures are incomplete; say so.

## Limitations

- Paper results include no live market impact.
- Advisory only; nothing here changes sizing or strategy parameters.
