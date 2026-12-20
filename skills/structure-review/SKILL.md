---
name: structure-review
description: "Review long options already on the book against events through expiration and the profile premium limit. Do not choose a strike."
version: 1.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [trading, options, advisory, alt-agi]
    related_skills: [cycle-review]
required_environment_variables: []
---

# Structure review

Read the `altagi-context` skill first. This skill belongs to the directional options trader. It is not a skill of ALT-ORB-01.

## When to Use

- A run of this skill is started for the options profile's `strategy_id` (an on-demand run with that strategy_id).
- An `OptionExposure` record exists for the book.

## Procedure

1. `get_intelligence` for the exposure. `get_snapshot` for the book.
2. `get_market_data` for `event-calendar` and `news` on each underlying.
3. When the exposure is clean, call `report_no_op` and cite that read.
4. Otherwise `publish_advisory_analysis` with kind `STRUCTURE_REVIEW`. Cite the premium and the events. Name no strike and no order.

## Limitations

- This note does not submit, cancel or amend an order. The person acts in the brokerage.
- It does not read an option chain, greeks, or implied volatility.
- It does not choose a strike or a spread.
- It does not publish a candidate ranking or an experiment.
