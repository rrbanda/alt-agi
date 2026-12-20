---
name: plan-check
description: "Read this month's plan check, or report a no-op when the contribution and the holdings match the plan"
version: 1.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [investing, retirement, advisory, alt-agi]
    related_skills: [rebalance-note]
required_environment_variables: []
---

# Plan check

Read the `altagi-context` skill first. This skill belongs to the retirement investor. It is not a skill of ALT-ORB-01.

## When to Use

- A run of this skill is started for the retirement profile's `strategy_id` (an on-demand run with that strategy_id).
- A `PlanCheck` record exists for the stored plan, the book, and this month's contributions.

## Procedure

1. `get_intelligence` for the plan check. `get_snapshot` for the plan and the book.
2. When the check is clean, call `report_no_op` and cite that read.
3. Otherwise `publish_advisory_analysis` with kind `PLAN_CHECK`. State the planned contribution, the amount received, the shortfall, symbols held outside the plan, and plan symbols the book does not hold. Every number and symbol comes from the cited reads.

## Limitations

- This check does not submit, cancel or amend an order. A contribution is cash already in the account.
- It names a symbol only when that symbol is already on the plan or already in the book.
- It does not name a new fund.
- It does not publish an experiment.
