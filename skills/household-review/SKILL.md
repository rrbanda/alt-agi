---
name: household-review
description: "Read the household review, or report a no-op when every linked account's stored check is clean"
version: 1.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [investing, household, advisory, alt-agi]
    related_skills: [plan-check, rebalance-note]
required_environment_variables: []
---

# Household review

Read the `altagi-context` skill first. This skill belongs to the investment advisor. It is not a skill of ALT-ORB-01.

## When to Use

- A run of this skill is started for the advisor profile's `strategy_id` (an on-demand run with that strategy_id).
- A `HouseholdReview` record exists for one stored household.

## Procedure

1. `get_snapshot` for the household. `list_intelligence` and `get_intelligence` for each linked `strategy_id`, and `list_snapshots` for that account's book and plan.
2. When the review is clean, call `report_no_op` and cite that read.
3. Otherwise `publish_advisory_analysis` with kind `HOUSEHOLD_REVIEW`. Name each account id and the strategy id already on the household, and whether its stored check is clean. Every fact comes from the cited reads.

## Limitations

- This review does not submit, cancel or amend an order. The person acts in the brokerage.
- It does not add an account. An account is linked only when its investor profile already exists.
- It does not read the opening-range gate.
- It does not publish an experiment.
