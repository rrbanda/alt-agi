---
name: session-plan
description: "Read the discretionary session hazard and publish the session plan for that profile"
version: 1.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [trading, discretionary, advisory, alt-agi]
    related_skills: [session-review]
required_environment_variables: []
---

# Session plan

Read the `altagi-context` skill first. This skill belongs to the discretionary day trader. It is not a skill of ALT-ORB-01.

## When to Use

- A run of this skill is started for the discretionary profile's `strategy_id` (an on-demand run with that strategy_id).
- A `SessionHazard` record exists for the session.

## Procedure

1. `get_intelligence` for this session's hazard. `get_snapshot` for this profile's equity book.
2. `get_market_data` for `news`, `sec-filings`, `event-calendar` and `eligibility` on the names the hazard lists.
3. `publish_advisory_analysis` with kind `SESSION_PLAN`. Every number comes from the cited reads.
4. State the halt, the earnings date, the filing, and whether `stand_down` is true. Name no order.

## Limitations

- This note does not submit, cancel or amend an order. The person acts in the brokerage.
- It does not publish a candidate ranking, a session debrief, a lever report, or an experiment.
- Market-wide opening-range records are the systematic day trader's gate. They are not this profile's plan.
