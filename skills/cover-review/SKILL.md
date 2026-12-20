---
name: cover-review
description: "Review an open short against the cover trigger, or report a no-op when the book shows no short"
version: 1.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [trading, short, advisory, alt-agi]
    related_skills: [short-thesis]
required_environment_variables: []
---

# Cover review

Read the `altagi-context` skill first. This skill belongs to the short seller. It is not a skill of ALT-ORB-01.

## When to Use

- A run of this skill is started for the short profile's `strategy_id` (an on-demand run with that strategy_id).
- A `CoverNote` and the stored thesis exist for the symbol.

## Procedure

1. `get_intelligence` for the cover note. `get_snapshot` for the thesis and the book.
2. When the cover note is clean, call `report_no_op` and cite that read.
3. Otherwise `publish_advisory_analysis` with kind `COVER_REVIEW`. State the cover trigger as stored. Name no order.

## Limitations

- This note does not submit, cancel or amend an order. The person acts in the brokerage.
- It does not request a locate or a borrow fee.
- It does not call the opening-range catalyst veto.
