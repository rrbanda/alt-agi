---
name: thesis-review
description: "Read the stored fundamental thesis and publish whether a newer filing, guidance date, or earnings date changes it. The thesis text is not rewritten."
version: 1.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [investing, fundamental, advisory, alt-agi]
    related_skills: [holdings-review]
required_environment_variables: []
---

# Thesis review

Read the `altagi-context` skill first. This skill belongs to the fundamental investor. It is not a skill of ALT-ORB-01.

## When to Use

- A run of this skill is started for the fundamental profile's `strategy_id` (an on-demand run with that strategy_id).
- A research snapshot holds the thesis the person already wrote, and a `FundamentalReview` record exists.

## Procedure

1. `get_snapshot` for the thesis. `get_intelligence` for the review.
2. `get_market_data` for `sec-filings` and `news` on the symbol.
3. `publish_advisory_analysis` with kind `THESIS_REVIEW`. Quote the thesis as stored. State the change flag, the weight, and the result versus the named benchmark. Every number comes from the cited reads.

## Limitations

- This note does not submit, cancel or amend an order. The person acts in the brokerage.
- It does not assign a rating.
- It does not name a buy or a sell.
- It does not publish an experiment.
