---
name: weekly-review
description: "Friday after the close: review the strategy's week — results, the AI levers and intelligence gate, experiments and their verdicts, the week's debriefs and audit defects — and publish one grounded weekly review with the few things worth a human's attention (advisory)"
version: 1.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [alt-agi, trading, review, weekly, advisory]
    related_skills: [session-debrief, pipeline-audit, strategy-optimization, altagi-context]
required_environment_variables: []
---

# Weekly Review

One page a human reads on Friday evening: how the paper strategy did this week, whether the
AI levers and the intelligence gate are earning their keep, what the experiment loop learned,
and the defects that recurred. Every statement cites evidence; nothing here changes trading.
Read the `altagi-context` skill (shared rules) first.

## When to Use

- The Hermes cron job `altagi-weekly-review`, Fridays ~17:45 ET (after the daily slots).
- On demand for a past week (`session_date` = that week's last trading day).

## Procedure

1. `begin_run(skill="weekly-review", label=<job name>)`. Stop on a refusal (a Friday holiday:
   the next run covers two weeks).
2. Results: `list_snapshots(snapshot_type="PERFORMANCE")` for the week's sessions and
   `get_performance` on them; compare with the prior week where the data exists (`calc`).
3. AI value: `get_lever_registry()` and `get_intelligence_gate_value()` — report each verdict
   as the tool states it (COLLECTING is an answer, not a failure).
4. Experiments: `list_experiments()` — what was proposed, run and decided this week
   (verdicts, replications, promotions, reversals).
5. The week's agent records: `list_intelligence(skill_name="session-debrief")`,
   `list_intelligence(skill_name="pipeline-audit")` (and `premarket-check`) for each session
   date; note defects that recur.
6. `publish_advisory_analysis(analysis_kind="WEEKLY_REVIEW", summary=..., observations=[...],
   hypotheses=[...], open_questions=[...])` — the summary leads with at most three items worth a
   human's attention.
7. `end_run()`.

## Limitations

- Paper results over one week are noise-dominated: say so; never call a weekly move an edge.
- Report the deterministic verdicts as given; do not re-derive them.
