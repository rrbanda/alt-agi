---
name: strategy-optimization
description: "Scheduled research slot: read the backtest parameter catalog, past experiments with their verdicts, recent debriefs and audit findings, and propose at most one runnable strategy-parameter variant (or report a justified no-op)"
version: 3.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [strategy, optimization, experiments, backtest, advisory, alt-agi]
    related_skills: [quantitative-research, performance-evaluation, session-debrief]
required_environment_variables: []
---

# Strategy Optimization

Read the `altagi-context` skill (shared rules) first, especially "Runnable experiments".

## When to Use

- Scheduled after the close on NYSE trading days (after the debrief and reviews), and
  on demand: "what should we test next?".
- Args: `strategy_id` (default `ALT-ORB-01`), `environment` (default `paper`),
  `session_date`.

Your one job: turn the best-grounded open question into **one** runnable backtest
variant, or end the run with a justified no-op. alt-agi runs the backtest, computes the
verdict against pre-registered thresholds, replicates on an independent window and
opens a PR for a human — none of that is yours to do or judge.

## Procedure

1. `get_experiment_catalog` — the backtestable parameters (name, type, current value,
   bounds / choices), the data window, `not_backtestable`, and `queue`. If
   `catalog` is null or `queue.full` is true, call `report_no_op` citing that read's
   `evidence_id` and stop.
2. `list_experiments(limit=25)` (then with `status` filters such as EVALUATED, PROMOTABLE, NOT_REPLICATED for older ones) — past experiments with `status`, `overrides`,
   `verdict` and `replication_verdict`. `get_experiment` for the ones you build on (an unfinished
   experiment shows its replication verdict only, never its replication results; each parameter family's
   replication windows are used once, so tuning one family over and over runs out of holdouts: spec 0021)
   (plan, per-arm metrics, reasons). Never re-propose an identical variant.
3. `list_intelligence(typed_output_type="AdvisoryAnalysis", include_expired=true,
   limit=25)` — recent debriefs, reviews and pipeline-audit findings (skill names
   `session-debrief`, `regime-review`, `catalyst-review`, `pipeline-audit` where
   present); `get_intelligence` for the one or two you cite.
4. Pick the single best basis, in this order of preference:
   - a hypothesis or finding from step 3 that maps onto catalog parameters;
   - refining a NO_EFFECT or INCONCLUSIVE variant (a different value of the same
     parameter, or adding one related parameter) — say what the earlier result
     (reasons, trade counts, deltas) suggests;
   - the opposite direction of a WORSE variant, when the evidence says why;
   - a follow-up to a PROMOTABLE / PR_OPENED variant (a neighbouring value), never
     the same overrides.
   Something that only maps onto `not_backtestable` items or parameters missing from
   the catalog cannot be backtested: name it in the analysis as not backtestable and
   do not create an experiment for it.
5. **Thesis challenge** (see the `altagi-context` skill) for the candidate: devil's-advocate
   case from the same evidence ids, a pre-mortem ("deployed, lost money over
   3 months — most likely why?"), what the published ORB evidence (RVOL-led selection,
   SSRN 4729284) says versus the change, and `invalidation_conditions`. If the
   challenge wins, there is no candidate: publish the analysis (step 7) without an
   experiment.
6. `create_experiment` with `variant.overrides` = 1–3 catalog parameters (values of
   the catalog type, inside its bounds / choices, different from `current`; omit
   `catalog_version` or copy it from step 1), a `hypothesis` that states the
   expected direction of `expectancy_r` versus the production baseline and why,
   `supporting_evidence` (ev ids from steps 1–3), `acceptance_criteria` that restate
   the pre-registered plan, and the thesis-challenge fields. Read the result:
   - `status: QUEUED` — done; put the `experiment_id` in the analysis.
   - `status: NOT_RUNNABLE` — fix the `status_reasons` once (names, types, bounds) and
     retry with a corrected variant; never pick values just to pass validation.
   - `duplicate: true` — that variant exists; choose a different basis. Only when no
     other runnable basis remains, call `report_no_op` citing the returned
     `evidence_id` — accepted only if this run read the catalog, `list_experiments`
     and a recent `session-debrief` / `pipeline-audit` record
     (`list_intelligence(skill_name=...)`), and only a few times per week; it counts
     as a low-quality outcome.
   - queue full (tool error) — call `report_no_op` citing the `evidence_id` in the error.
7. `publish_advisory_analysis(skill_name="strategy-optimization",
   analysis_kind="STRATEGY_PROPOSAL", ...)` with the chosen basis, the
   `experiment_id`, what was considered and rejected, and what is not backtestable.

## Pitfalls

- More than one experiment per run (the server refuses the second runnable one).
- Choosing values tuned to the same sessions used as evidence, or copying numbers
  from this file — values come from the catalog bounds and the cited evidence.
- Treating a backtest verdict as yours to state: alt-agi computes verdicts.
- Re-proposing a rejected or failed idea without new evidence.
- Treating indicator readings (RSI, ATR, moving averages) as signals; they describe
  past price behaviour.

## Verification

alt-agi verifies the run when it created one runnable (QUEUED) experiment or published
its STRATEGY_PROPOSAL analysis, or when `report_no_op` cites a ledger entry that shows a
full queue, no catalog, or a duplicate variant after reading the catalog,
`list_experiments` and a recent debrief / audit (capped).

## Limitations

- Proposals only: nothing is applied to trading by this skill or by alt-agi. A passing
  experiment ends as an alt-backend PR that a human merges.
- Backtests are BAR_MODELED on SIP historical data (the paper worker trades on IEX
  data) and cover only the catalog data window; with a small production expectancy many
  experiments end INCONCLUSIVE or NO_EFFECT — that is expected, not a failure.
