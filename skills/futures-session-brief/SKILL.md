---
name: futures-session-brief
description: "Read the index-futures session template and publish the brief for that root. This is not the equity session plan."
version: 1.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [trading, futures, advisory, alt-agi]
    related_skills: [futures-session-review]
required_environment_variables: []
---

# Futures session brief

Read the `altagi-context` skill first. This skill belongs to the index futures day trader. It is not a skill of ALT-ORB-01 and it is not the equity session plan.

## When to Use

- A run of this skill is started for the futures profile's `strategy_id` (an on-demand run with that strategy_id).
- A `FuturesSession` record exists for the root and the session.

## Procedure

1. `get_intelligence` for the session template. `get_snapshot` for this profile's book.
2. `get_market_data` with kind `daily` for the root. The root is a futures symbol such as the one on the template.
3. `publish_advisory_analysis` with kind `FUTURES_SESSION_BRIEF`. State the overnight, the cash window, and each closed window. Name no order.

## Limitations

- This note does not submit, cancel or amend an order. The person acts in the brokerage.
- It does not run the equity premarket scan, a candidate ranking, or the opening-range gate.
- It does not publish a market-regime record. The template is not `MarketRegimeAssessment`.
