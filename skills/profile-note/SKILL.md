---
name: profile-note
description: "Host fixture: publish one profile-scoped note, or report a no-op when the cited record is already clean"
version: 1.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [trading, profile, advisory, alt-agi]
    related_skills: [profile-copilot]
required_environment_variables: []
---

# Profile note

Read the `altagi-context` skill first. This skill is the host fixture. A stored profile lists it. The systematic day trader does not.

## When to Use

- A run of this skill is started for the profile's `strategy_id` (an on-demand run with that strategy_id).
- The profile's decision right is advise.

## Procedure

1. `list_snapshots` and `get_snapshot` for this profile's book, decision and outcome.
2. `get_intelligence` only for records of this `strategy_id`.
3. When the cited outcome is clean, call `report_no_op` and cite that read.
4. Otherwise `publish_advisory_analysis` with kind `PROFILE_NOTE`. Every number comes from the cited read.

## Limitations

- This note does not submit, cancel or amend an order. The person acts in the brokerage.
- It does not publish a session debrief, a ranking, or an experiment.
