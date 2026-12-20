---
name: cycle-review
description: "Review short premium already on the book, or report a no-op when no event falls inside the cycle and no short call is uncovered"
version: 1.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [trading, options, advisory, alt-agi]
    related_skills: [structure-review]
required_environment_variables: []
---

# Cycle review

Read the `altagi-context` skill first. This skill belongs to the premium seller. It is not a skill of ALT-ORB-01.

## When to Use

- A run of this skill is started for the premium profile's `strategy_id` (an on-demand run with that strategy_id).
- A `PremiumCycle` record exists for the book.

## Procedure

1. `get_intelligence` for the cycle. `get_snapshot` for the book.
2. `get_market_data` for `event-calendar` on each underlying.
3. When the cycle is clean, call `report_no_op` and cite that read.
4. Otherwise `publish_advisory_analysis` with kind `CYCLE_REVIEW`. State an event inside the cycle and an uncovered call as the record shows them. Name no order.

## Limitations

- This note does not submit, cancel or amend an order. The person acts in the brokerage.
- It does not read an option chain, greeks, implied volatility, or buying power.
- It does not decide that a short put is cash-secured. The brokerage holds that cash.
- It does not publish a candidate ranking or an experiment.
