---
name: income-review
description: "Review trailing payouts against the dollars-per-share policy, or report a no-op when the minimum was met"
version: 1.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [investing, income, advisory, alt-agi]
    related_skills: [holdings-review]
required_environment_variables: []
---

# Income review

Read the `altagi-context` skill first. This skill belongs to the equity-income investor. It is not a skill of ALT-ORB-01.

## When to Use

- A run of this skill is started for the income profile's `strategy_id` (an on-demand run with that strategy_id).
- An `IncomeReview` record exists for the policy.

## Procedure

1. `get_intelligence` for the review. `get_snapshot` for the policy and the book.
2. When the review is clean, call `report_no_op` and cite that read.
3. Otherwise `publish_advisory_analysis` with kind `INCOME_REVIEW`. State the trailing payout and the minimum in dollars per share. Every number comes from the cited reads.

## Limitations

- This note does not submit, cancel or amend an order. The person acts in the brokerage.
- It does not compute a yield from a price.
- It does not name a buy or a sell.
- It does not publish an experiment.
