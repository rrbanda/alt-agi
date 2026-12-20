---
name: allocation-review
description: "Read the stored stay-or-rotate signal, or report a no-op when the rule says stay"
version: 1.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [investing, allocation, advisory, alt-agi]
    related_skills: [rebalance-note]
required_environment_variables: []
---

# Allocation review

Read the `altagi-context` skill first. This skill belongs to the tactical allocator. It is not a skill of ALT-ORB-01.

## When to Use

- A run of this skill is started for the tactical profile's `strategy_id` (an on-demand run with that strategy_id).
- A `TacticalSignal` record exists for the stored rule and the daily closes of the risk sleeve.

## Procedure

1. `get_intelligence` for the signal. `get_snapshot` for the rule. `get_market_data` with kind `daily` for the risk symbol when you need the closes the signal used.
2. When the signal is clean, call `report_no_op` and cite that read.
3. Otherwise `publish_advisory_analysis` with kind `ALLOCATION_REVIEW`. When the decision is rotate, name the defensive symbol already on the signal. When the decision is unspecified, say the closes do not cover the lookback. Every number comes from the cited reads.

## Limitations

- This review does not submit, cancel or amend an order. The person acts in the brokerage.
- It does not invent a sleeve. The defensive symbol is the one stored on the rule.
- It does not publish a market-regime assessment.
- It does not publish an experiment.
