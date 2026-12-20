---
name: short-thesis
description: "Read the stored short thesis and publish a note that cites it. The thesis text is not rewritten."
version: 1.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [trading, short, advisory, alt-agi]
    related_skills: [cover-review]
required_environment_variables: []
---

# Short thesis

Read the `altagi-context` skill first. This skill belongs to the short seller. It is not a skill of ALT-ORB-01.

## When to Use

- A run of this skill is started for the short profile's `strategy_id` (an on-demand run with that strategy_id).
- A research snapshot holds the thesis the person already wrote.

## Procedure

1. `get_snapshot` for the thesis. `get_snapshot` for the equity book.
2. `get_market_data` for `news` and `sec-filings` on the symbol.
3. `publish_advisory_analysis` with kind `SHORT_THESIS`. Quote the thesis and the cover trigger as stored.

## Limitations

- This note does not submit, cancel or amend an order. The person acts in the brokerage.
- It does not request a locate or a borrow fee. The brokerage has those.
- It does not call the opening-range catalyst veto.
- It does not publish a candidate ranking or an experiment.
