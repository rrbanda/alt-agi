---
name: rebalance-note
description: "Read drift from the stored target weights, or report a no-op when every sleeve is inside its band"
version: 1.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [investing, allocation, advisory, alt-agi]
    related_skills: [holdings-review]
required_environment_variables: []
---

# Rebalance note

Read the `altagi-context` skill first. This skill belongs to the asset allocator. It is not a skill of ALT-ORB-01.

## When to Use

- A run of this skill is started for the allocator profile's `strategy_id` (an on-demand run with that strategy_id).
- An `AllocationDrift` record exists for the stored targets and the book.

## Procedure

1. `get_intelligence` for the drift. `get_snapshot` for the policy and the book.
2. When the drift is clean, call `report_no_op` and cite that read.
3. Otherwise `publish_advisory_analysis` with kind `REBALANCE_NOTE`. State each sleeve's actual weight, target, and band. Every number comes from the cited reads.

## Limitations

- This note does not submit, cancel or amend an order. The person acts in the brokerage.
- It does not invent a target weight.
- It does not name a buy or a sell.
- It does not publish an experiment.
