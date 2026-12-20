---
name: futures-session-review
description: "Review one index-futures session against the template and the book's fills, or report a no-op when the book shows no position and no fill"
version: 1.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [trading, futures, advisory, alt-agi]
    related_skills: [futures-session-brief]
required_environment_variables: []
---

# Futures session review

Read the `altagi-context` skill first. This skill belongs to the index futures day trader. It is not a skill of ALT-ORB-01 and it is not the equity session review.

## When to Use

- After the cash close, a run of this skill is started for the futures profile's `strategy_id` (an on-demand run with that strategy_id).
- A `FuturesSession` record exists for the root and the session.

## Procedure

1. `get_intelligence` for the session template. `get_snapshot` for this profile's book.
2. When the template is clean, call `report_no_op` and cite that read.
3. Otherwise `publish_advisory_analysis` with kind `FUTURES_SESSION_REVIEW`. Every number comes from the cited reads. Name no order.

## Limitations

- This note does not submit, cancel or amend an order. The person acts in the brokerage.
- It does not run the equity premarket scan, a candidate ranking, or the opening-range gate.
- It does not publish a market-regime record.
