---
name: strategy-optimization
description: "Review accumulated debriefs, performance analyses and experiment results and propose a prioritised set of strategy-parameter experiments (proposals only)"
version: 2.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [strategy, optimization, experiments, advisory, alt-agi]
    related_skills: [quantitative-research, performance-evaluation, session-debrief]
required_environment_variables: []
---

# Strategy Optimization

Read `skills/_shared/context.md` first.

## When to Use

- On demand, typically weekly: "what should we test next?".
- Args: `strategy_id` (default `ALT-ORB-01`), `environment` (default `paper`),
  optional `lookback_sessions` (default 20).

## Procedure

1. `list_intelligence(typed_output_type="AdvisoryAnalysis", include_expired=true,
   limit=50)` — earlier debriefs and analyses (yours; advisory).
2. `list_experiments` and `get_experiment` for the relevant ones — what was already
   proposed, tested, accepted or rejected.
3. Recent `PERFORMANCE` snapshots via `list_snapshots` + `get_performance` for the
   current baseline (copy numbers, cite ids).
4. Identify at most three recurring issues supported by evidence from several
   sessions. For each, `create_experiment` (or reference an existing one) with
   pre-registered acceptance criteria.
5. `publish_advisory_analysis(skill_name="strategy-optimization",
   analysis_kind="STRATEGY_PROPOSAL", data_scope=<environment>, ...)` listing the
   prioritised hypotheses with their `experiment_id`s and the evidence trail.

## Pitfalls

- Proposing parameter values tuned to the same sessions used as evidence.
- Re-proposing experiments that were already rejected without new evidence.

## Limitations

- Proposals only: no parameter changes are applied by this skill or by alt-agi;
  a human promotes changes after experiment results.
