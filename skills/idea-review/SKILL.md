---
name: idea-review
description: "Review one swing idea against the hold calendar for that profile"
version: 1.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [trading, swing, advisory, alt-agi]
    related_skills: [book-review, exit-review]
required_environment_variables: []
---

# Idea review

Read the `altagi-context` skill first. This skill belongs to the swing trader. It is not a skill of ALT-ORB-01.

## When to Use

- A run of this skill is started for the swing profile's `strategy_id` (an on-demand run with that strategy_id).
- A research snapshot holds the idea, and a `HoldCalendar` record exists for it.

## Procedure

1. `get_snapshot` for the idea. `get_intelligence` for the hold calendar.
2. `get_market_data` for `news`, `sec-filings` and `event-calendar` on the idea's symbol.
3. `publish_advisory_analysis` with kind `IDEA_REVIEW`. Quote the thesis as stored. Every number comes from the cited reads.

## Limitations

- This note does not submit, cancel or amend an order. The person acts in the brokerage.
- It does not publish a candidate ranking, a session debrief, or an experiment.
- The idea is research. It is not an opening-range setup.
