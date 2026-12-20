---
name: exit-review
description: "Review whether a swing position is still inside its invalidation, from the hold calendar and the book"
version: 1.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [trading, swing, advisory, alt-agi]
    related_skills: [idea-review, book-review]
required_environment_variables: []
---

# Exit review

Read the `altagi-context` skill first. This skill belongs to the swing trader. It is not a skill of ALT-ORB-01.

## When to Use

- A position in this profile's book is inside an intended hold.
- A `HoldCalendar` record exists for that idea.

## Procedure

1. `get_snapshot` for the book and the idea. `get_intelligence` for the hold calendar.
2. `publish_advisory_analysis` with kind `EXIT_REVIEW`. State the invalidation as stored and whether an event falls inside the hold. Name no order.

## Limitations

- This note does not submit, cancel or amend an order. The person acts in the brokerage.
- It does not publish a candidate ranking, a session debrief, or an experiment.
