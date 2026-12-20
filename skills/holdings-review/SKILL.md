---
name: holdings-review
description: "Review a holding against the fundamental thesis, or report a no-op when the book does not hold the symbol"
version: 1.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [investing, fundamental, advisory, alt-agi]
    related_skills: [thesis-review]
required_environment_variables: []
---

# Holdings review

Read the `altagi-context` skill first. This skill belongs to the fundamental investor. It is not a skill of ALT-ORB-01.

## When to Use

- A run of this skill is started for the fundamental profile's `strategy_id` (an on-demand run with that strategy_id).
- A `FundamentalReview` record exists for the thesis.

## Procedure

1. `get_intelligence` for the review. `get_snapshot` for the book and the thesis.
2. When the review is clean, call `report_no_op` and cite that read.
3. Otherwise `publish_advisory_analysis` with kind `HOLDINGS_REVIEW`. State the weight against the size rule and the result versus the named benchmark. Every number comes from the cited reads.

## Limitations

- This note does not submit, cancel or amend an order. The person acts in the brokerage.
- It does not assign a rating.
- It does not name a buy or a sell.
- It does not publish an experiment.
