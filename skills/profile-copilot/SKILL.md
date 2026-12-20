---
name: profile-copilot
description: "Answer one plain-English question about the active profile from that profile's records"
version: 1.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [trading, profile, copilot, advisory, alt-agi]
    related_skills: [profile-note]
required_environment_variables: []
---

# Profile copilot

Read the `altagi-context` skill first. This is not the ALT-ORB-01 strategy copilot and not the operator copilot.

## When to Use

- A person asks one question about the profile named in the run.
- The run is started by the copilot request with mode profile.

## Procedure

1. Read this profile with `list_snapshots`, `get_snapshot`, `list_intelligence`, `get_intelligence`, `get_market_data` and `calc`.
2. Publish one `PROFILE_ANSWER` through `publish_advisory_analysis`. `profile_answer.answer_text` and `grounded_in` cite those reads.
3. When the cited record is already clean, `report_no_op` is allowed.

## Limitations

- Do not call the opening-range lever registry, the intelligence gate, or the catalyst veto. Those belong to the systematic day trader.
- Do not create an experiment. Do not name an order. The person acts in the brokerage.
