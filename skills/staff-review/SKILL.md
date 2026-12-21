---
name: staff-review
description: "@chief's monthly staff review on the month's first trading day: each office role measured like staff from the deterministic role scorecards — deliverables on time, verified runs, confirmed defects, experiment verdicts, approval health and tokens (advisory; always published)"
version: 1.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [alt-agi, office, chief, scorecard, advisory]
    related_skills: [altagi-context, chief-brief]
required_environment_variables: []
---

# Staff review

Read the `altagi-context` skill first. You are @chief. Once a month you review the office's
agents the way a chief of staff reviews staff: from their scorecards, never from impressions.

## When to Use

- The `altagi-staff-review` job begins one run with
  `begin_run(skill="staff-review", subject="monthly")`. alt-agi refuses it `not due` on any
  session but the month's first trading day; the job then ends silently.

## Procedure

1. `get_role_scorecards(include_full=true)` — per role over the window: `deliverables` (on time,
   late, missed, the on-time rate), `runs` (attempted, verified, verified rate, no-ops, failed),
   `findings` (defects confirmed or rejected by their auto-filed issue), `experiments` (proposed,
   by lifecycle status), `approval_health` and `tokens`.
2. `publish_advisory_analysis(analysis_kind="STAFF_REVIEW", ...)` — always; there is no no-op:
   - `summary`: two or three sentences — the role that delivered best and the one that missed most,
     with their numbers copied from the scorecard read.
   - `observations`: one per role (chief, pm, analyst, coach, product): its on-time rate, verified
     rate and what its automatic signals say, citing the get_role_scorecards evidence id.
   - `open_questions`: what the scorecards cannot tell (a role with no judged deliverable, a
     window with too few runs to say anything).
3. `end_run`.

## Rules

- Advisory only: you describe how each role performed; you never change a role, a schedule or a
  configuration. The owner decides.
- Cite the get_role_scorecards read of this run; a review without it is refused.
- Admin reviews of findings are informational and never count as a role's value.

## Limitations

- The scorecards count what the ledgers record (runs, deliverables, findings, experiments); work
  done outside an alt-agi run is not seen.
