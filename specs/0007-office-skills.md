---
id: "0007"
title: "Agent office skills: chief-brief, chief-desk, staff-review, product-discovery, pot-preopen"
status: draft
areas:
  - skills/**
  - agent-profiles/**
  - alt_agi/agent_tier/skill_outputs.py
  - alt_agi/agent_tier/catalog.py
  - alt_agi/contracts/advisory.py
  - contracts/v1/**
  - contracts/deploy-contract.json
  - alt_agi/mcp_server/write_tools.py
  - alt_agi/mcp_server/models.py
  - alt_agi/agent_tier/publishing.py
  - alt_agi/agent_tier/evidence/**
  - alt_agi/services/proposals.py
contracts:
  - skills
  - hermes
  - contracts
  - mcp
done_when:
  - tests/integration/test_office_skills.py::test_an_agent_product_proposal_must_cite_signals_it_read_in_its_run
  - tests/contract/test_skills.py::test_office_skills_reference_only_their_role_tools
  - tests/integration/test_office_skills.py::test_chief_brief_is_grounded_in_the_briefing_and_silent_when_empty
  - tests/integration/test_office_skills.py::test_product_discovery_cites_signals_and_skips_rejected_ideas
  - tests/integration/test_office_skills.py::test_pot_preopen_speaks_only_when_the_pre_open_check_is_not_clean
non_goals:
  - Mattermost posting (alt-infra)
  - new data endpoints (specs 0003–0005 provide them)
---

# 0007 — Office skills (spec 0001 tasks S1–S6)

Depends on specs 0002 (roles and profiles), 0003 (briefing, scorecards), 0004 (cadence) and
0005 (signals, proposals).

## Problem and evidence
- The new staff have no skills: `@chief` and `@product` have no work.
- The pot channels need a pre-open voice.
- Spec 0001 lists the jobs.

## Scope
- **`chief-brief`** (`@chief`): the 08:30 brief and 17:45 wrap narrative. Numbers come only from
  `/v1/briefing`, and it replies `[SILENT]` when there is nothing.
- **`chief-desk`** (`@chief`): the front door; answers from records, read-only, and points to the
  owning agent.
- **`staff-review`** (`@chief`): the monthly scorecard narrative.
- **`product-discovery`** (`@product`): weekly; at most 3 proposals (kind `PRODUCT_PROPOSAL`) citing
  signal records; skips rejected ideas without new evidence.
- **`pot-preopen`** (`@coach`): speaks only when the pre-open check isn't clean.
- `profile-review` and `profile-feedback` follow the persona's cadence and language.
- Skill specs and expected outputs in `skill_outputs.py`, and new advisory kinds where needed.
- **Publishing a proposal:** `publish_advisory_analysis` takes the `product_proposal` (spec 0005's
  `PRODUCT_PROPOSAL`), and the evidence checks tie it to the run: its `signal_record_ids` and
  success measure must come from a `get_product_signals` read in the same run (cited through
  `grounded_in`), with numbers checked like every other agent write. The proposals ledger records
  that grounding.

## Risks and rollback
- Skills are advisory and grounded like every run.
- Removing a role's skill silences it.
