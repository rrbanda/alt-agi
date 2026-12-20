---
name: session-review
description: "Review one discretionary session against the hazard and the book's fills, or report a no-op when the session stood down with no fill"
version: 1.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [trading, discretionary, advisory, alt-agi]
    related_skills: [session-plan]
required_environment_variables: []
---

# Session review

Read the `altagi-context` skill first. This skill belongs to the discretionary day trader. It is not a skill of ALT-ORB-01.

## When to Use

- After the close, a run of this skill is started for the discretionary profile's `strategy_id` (an on-demand run with that strategy_id).
- A `SessionHazard` record exists for the session.

## Procedure

1. `get_intelligence` for this session's hazard. `get_snapshot` for this profile's equity book.
2. `get_performance` only when a performance snapshot for this profile exists.
3. When the hazard is clean (`stand_down` and the book shows no fill that session), call `report_no_op` and cite the hazard read.
4. Otherwise `publish_advisory_analysis` with kind `SESSION_REVIEW`. Every number comes from the cited reads.

## Limitations

- This note does not submit, cancel or amend an order. The person acts in the brokerage.
- It does not publish a candidate ranking, a session debrief, a lever report, or an experiment.
