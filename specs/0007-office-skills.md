---
id: "0007"
title: "Agent office skills: chief-brief, staff-review, product-discovery, pot-preopen"
status: draft
areas:
  - skills/**
  - agent-profiles/**
  - alt_agi/agent_tier/skill_outputs.py
  - alt_agi/agent_tier/catalog.py
  - alt_agi/agent_tier/roles.py
  - alt_agi/agent_tier/harness_runs.py
  - alt_agi/agent_tier/advice_phrasing.py
  - alt_agi/contracts/advisory.py
  - alt_agi/contracts/profile.py
  - contracts/v1/**
  - contracts/deploy-contract.json
  - alt_agi/mcp_server/write_tools.py
  - alt_agi/mcp_server/models.py
  - alt_agi/agent_tier/publishing.py
  - alt_agi/agent_tier/evidence/**
  - alt_agi/services/proposals.py
  - alt_agi/services/deliverables.py
  - alt_agi/api/briefing.py
  - alt_agi/agent_tier/verification.py
  - alt_agi/agent_tier/clean_no_op.py
  - alt_agi/ops/hermes_cron.py
contracts:
  - skills
  - hermes
  - contracts
  - mcp
done_when:
  - tests/integration/test_office_skills.py::test_an_agent_product_proposal_must_cite_signals_it_read_in_its_run
  - tests/contract/test_skills.py::test_office_skills_reference_only_their_role_tools
  - tests/integration/test_office_skills.py::test_chief_brief_is_grounded_in_the_briefing_and_silent_when_empty
  - tests/integration/test_office_skills.py::test_chief_brief_and_wrap_are_two_deliverables
  - tests/integration/test_office_skills.py::test_staff_review_runs_only_on_the_months_first_session
  - tests/integration/test_office_skills.py::test_product_discovery_cites_signals_and_skips_rejected_ideas
  - tests/integration/test_office_skills.py::test_product_discovery_no_op_needs_no_uncited_signal
  - tests/integration/test_office_skills.py::test_pot_preopen_speaks_only_when_the_pre_open_check_is_not_clean
  - tests/integration/test_office_skills.py::test_pot_preopen_waits_for_the_stored_pre_open_check
  - tests/unit/test_hermes_cron.py::test_pot_preopen_jobs_only_for_pre_open_cadence_pots
non_goals:
  - Mattermost posting (alt-infra)
  - new data endpoints (specs 0003–0005 provide them)
  - chief-desk (S2), the chat front door: @chief has no chat-slot principal yet (a later spec)
  - chief's office slot, subjects, nothing_to_report rule and read-only-role relaxation (spec 0009)
  - a migration (proposal grounding goes in the existing product_proposals `problems` field)
---

# 0007 — Office skills (spec 0001 tasks S1, S3–S6)

Depends on specs 0002 (roles), 0003 (briefing, scorecards), 0004 (cadence, pre-open check),
0005 (signals, proposals) and 0009 (office slot). Builds after 0009.

## Problem and evidence
- `@chief` and `@product` own no skills (roles.yaml `skills: []`); the pot channels have no pre-open voice.
- Spec 0001 lists the jobs (S1, S3–S6; S2 chief-desk deferred).

## Scope
- **New kinds** (`AdvisoryKind`; `contracts/v1` and the `mcp_tools.json` `analysis_kind` enum):
  `OFFICE_BRIEF` (chief-brief), `STAFF_REVIEW` (staff-review). product-discovery publishes the existing
  `PRODUCT_PROPOSAL`; pot-preopen publishes `PROFILE_REVIEW` (already in `advice_phrasing.PERSON_KINDS`;
  `advice_phrasing.py` changes only if a person-facing kind is added).
- **`chief-brief`** (`@chief`, office slot): jobs `altagi-chief-brief` (08:30 ET weekdays, subject
  `brief`, deadline 08:50) and `altagi-chief-wrap` (17:45 ET weekdays, subject `wrap`, deadline 18:05).
  Numbers only from `get_briefing`; `SkillSpec(kinds=("OFFICE_BRIEF",), no_op_rule="nothing_to_report")`
  (spec 0009's rule); silent → `[SILENT]`.
- **`staff-review`** (`@chief`, office slot): job `altagi-staff-review` at 12:00 ET weekdays;
  `begin_run` refuses it `not due` unless the session is the month's first trading day
  (`harness_runs.py`). Grounded in `get_role_scorecards`; always publishes `STAFF_REVIEW`, no no-op.
  Its roles.yaml schedule entry carries `first_session: true` (`roles.py`): the deliverable
  (`api/briefing.py`, `services/deliverables.py`) is owed only on the month's first session, never daily.
- **`product-discovery`** (`@product`, principal `hermes`, main slot): job `altagi-product-discovery`
  Mondays 12:00 ET (no main-slot job then; a holiday Monday skips the week and owes nothing). At most
  3 `PRODUCT_PROPOSAL`s citing signal records; skips rejected ideas without new evidence. No-op rule
  `no_new_signals` (`clean_no_op.py`): this run's `get_product_signals` read holds no signal record id
  absent from every proposal in this run's `list_product_proposals` read (both payloads kept).
- **`pot-preopen`** (`@coach`, main slot): roles.yaml `pot_jobs.pre_open` entry (`roles.py` shape:
  `skills: [pot-preopen]`, `time: "09:05"` after premarket-check's 08:50 run, `stagger_minutes: 3`,
  `retry_after_minutes: [5, 10]`, `deadline: "09:28"` absolute). `hermes-cron-sync --roles`
  (`hermes_cron.py`) generates one job (+ retry) per pot whose `pots[].cadence.pre_open` is true —
  never `due_by_cadence` (false on non-trading days) — named apart from the review jobs. A second
  `PotSlot` in `OfficeSchedule` (`api/briefing.py`, `services/deliverables.py`) owes one deliverable
  per such pot per trading day (a no-op counts). `begin_run(subject=<pot>)` (`pot-preopen` joins
  `POT_SKILLS` in `write_tools.py`) refuses until the pot's pre-open check is stored
  (`harness_runs.py`). `pot-preopen` joins `contracts/profile.py::ADVISE_SKILLS` and
  `catalog.py::PROFILE_SKILLS`. No-op rule `clean_pre_open` (`clean_no_op.py`): this run's
  `get_profile` read of the pot for the run's session whose check is deterministic, `producer_run_id`
  `profile-check-pre-open-<date>`, `clean` true. Speaks (`PROFILE_REVIEW`) only when it isn't clean.
- **Cadence and language** of `profile-review` / `profile-feedback`: skill text only (SKILL.md reads
  the pot's `cadence` and persona from `get_pot_reviews` / `get_profile`); no code change.
- `AGENT_SKILLS` (`catalog.py`), `SKILL_SPECS` (`skill_outputs.py`) and `describe_no_op` branches for
  the new rules; roles.yaml `skills` / `schedule` / `pot_jobs` and `cron-jobs.yaml` entries.
- **Publishing a proposal:** `publish_advisory_analysis` takes `product_proposal` (models.py input;
  MCP golden), and the evidence checks tie it to the run: its `signal_record_ids` and success measure
  must come from a `get_product_signals` read of the same run cited in `grounded_in`, numbers checked
  like every agent write. The proposals ledger records a grounding failure in the existing `problems`
  field (`services/proposals.py`).

## Done when
- `test_an_agent_product_proposal_must_cite_signals_it_read_in_its_run`; `test_product_discovery_cites_signals_and_skips_rejected_ideas`.
- `test_product_discovery_no_op_needs_no_uncited_signal`: accepted when every signal is already cited
  by a proposal; refused with an uncited signal or a missing read.
- `test_office_skills_reference_only_their_role_tools`.
- `test_chief_brief_is_grounded_in_the_briefing_and_silent_when_empty`;
  `test_chief_brief_and_wrap_are_two_deliverables` (separate deadlines, subjects from roles.yaml).
- `test_staff_review_runs_only_on_the_months_first_session`: `begin_run` refused on other sessions;
  deliverable owed only on the first session; publishes STAFF_REVIEW from `get_role_scorecards`.
- `test_pot_preopen_speaks_only_when_the_pre_open_check_is_not_clean`: a clean pre-open check is a
  justified no-op; a post-close check or another session's is not; a not-clean one publishes PROFILE_REVIEW.
- `test_pot_preopen_waits_for_the_stored_pre_open_check`.
- `test_pot_preopen_jobs_only_for_pre_open_cadence_pots`: by `cadence.pre_open`, also on a weekend sync.

## Risks and rollback
- Skills are advisory and grounded like every run; pot-preopen's PROFILE_REVIEW stays under the
  no-personal-advice check.
- Many pre-open pots plus a slow premarket-check can miss 09:28: reported missed, never silent.
- Removing a role's skill silences it.
