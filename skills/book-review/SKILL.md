---
name: book-review
description: "Review the swing book against the hold calendar, or report a no-op when nothing is open and no event falls inside the hold"
version: 1.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [trading, swing, advisory, alt-agi]
    related_skills: [idea-review, exit-review]
required_environment_variables: []
---

# Book review

Read the `altagi-context` skill first. This skill belongs to the swing trader. It is not a skill of ALT-ORB-01.

## When to Use

- A run of this skill is started for the swing profile's `strategy_id` (an on-demand run with that strategy_id).
- A `HoldCalendar` record exists for the idea under review.

## Procedure

1. `get_intelligence` for the hold calendar. `get_snapshot` for the equity book and the idea.
2. When the calendar is clean, call `report_no_op` and cite that read.
3. Otherwise `publish_advisory_analysis` with kind `BOOK_REVIEW`. Every number comes from the cited reads.

## Limitations

- This note does not submit, cancel or amend an order. The person acts in the brokerage.
- It does not publish a candidate ranking, a session debrief, or an experiment.
