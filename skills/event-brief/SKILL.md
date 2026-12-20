---
name: event-brief
description: "Brief one event from the exposure record, or report a no-op when the profile requires flat and the book is flat"
version: 1.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [trading, event, advisory, alt-agi]
    related_skills: []
required_environment_variables: []
---

# Event brief

Read the `altagi-context` skill first. This skill belongs to the event-driven trader. It is not a skill of ALT-ORB-01.

## When to Use

- A run of this skill is started for the event profile's `strategy_id` (an on-demand run with that strategy_id).
- An `EventExposure` record exists for the symbol and the event date.

## Procedure

1. `get_intelligence` for the exposure. `get_snapshot` for this profile's equity book.
2. `get_market_data` for `event-calendar`, `news` and `sec-filings` on the symbol.
3. When the exposure is clean, call `report_no_op` and cite that read.
4. Otherwise `publish_advisory_analysis` with kind `EVENT_BRIEF`. Cite each past move from the exposure. Name no order. Take or fade is a judgment only when the profile does not require flat.

## Limitations

- This note does not submit, cancel or amend an order. The person acts in the brokerage.
- It does not publish a candidate ranking, a session debrief, or an experiment.
- It does not call the opening-range catalyst veto.
