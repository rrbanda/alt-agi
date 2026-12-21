---
id: "0007"
title: "Agent office skills: chief-brief, staff-review, product-discovery, pot-preopen"
status: approved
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
  - tests/integration/test_office_skills.py::test_product_discovery_publishes_at_most_three_proposals
  - tests/integration/test_office_skills.py::test_product_discovery_no_op_needs_no_uncited_signal
  - tests/integration/test_office_skills.py::test_pot_preopen_speaks_only_when_the_pre_open_check_is_not_clean
  - tests/integration/test_office_skills.py::test_pot_preopen_waits_for_the_stored_pre_open_check
  - tests/integration/test_office_skills.py::test_pot_preopen_deliverable_owed_per_channelled_pre_open_pot
  - tests/integration/test_office_skills.py::test_a_pot_preopen_run_times_out_after_its_own_limit
  - tests/unit/test_hermes_cron.py::test_pot_preopen_jobs_only_for_pre_open_cadence_pots
  - tests/unit/test_hermes_cron.py::test_chief_jobs_only_in_role_mode
  - tests/contract/test_skills.py::test_profile_skills_read_the_pots_cadence_and_persona
non_goals:
  - Mattermost posting (alt-infra)
  - new data endpoints (specs 0003–0005 provide them)
  - chief-desk (S2), the chat front door: @chief has no chat-slot principal yet (a later spec)
  - chief's office slot, subjects, nothing_to_report rule and read-only-role relaxation (spec 0009)
  - a migration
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
  `PRODUCT_PROPOSAL`; pot-preopen publishes `PROFILE_REVIEW`. `OFFICE_BRIEF` joins
  `advice_phrasing.PERSON_KINDS` (the brief narrates the owner's pot decisions and positions;
  `PROFILE_REVIEW` is already there).
- **`chief-brief`** (`@chief`, office slot): jobs `altagi-chief-brief` (08:30 ET weekdays, subject
  `brief`, deadline 08:50) and `altagi-chief-wrap` (17:45 ET weekdays, subject `wrap`, deadline 18:05).
  `SkillSpec(kinds=("OFFICE_BRIEF",), no_op_rule="nothing_to_report")` (spec 0009's rule); silent →
  `[SILENT]`. Evidence check: an `OFFICE_BRIEF` cites ≥ 1 `get_briefing` read of this run for the run's
  session and no other reads, else 422.
- **`staff-review`** (`@chief`, office slot): job `altagi-staff-review` at 12:00 ET weekdays, subject
  `monthly`, deadline 12:30 ET; `begin_run` refuses it `not due` unless the session is the month's first trading day
  (`harness_runs.py`). Always publishes `STAFF_REVIEW`, no no-op; evidence check: it cites a
  `get_role_scorecards` read of this run, else 422. Its roles.yaml schedule entry carries
  `first_session: true` (`roles.py`): the deliverable (`api/briefing.py`, `services/deliverables.py`)
  is owed only on the month's first session, never daily.
- **Chief job prompts and mode:** the three chief jobs carry their own `prompt` in `cron-jobs.yaml`
  with `begin_run(skill=..., subject=...)`; a refusal (`not due`, `duplicate`, `busy`) → reply
  `[SILENT]`. They run only in role mode: `hermes-cron-sync` without `--roles` omits them
  (`hermes_cron.py`; the default profile's `hermes` token cannot begin an office skill).
- **`product-discovery`** (`@product`, principal `hermes`, main slot): job `altagi-product-discovery`
  firing `0 12,13,14 * * 1` (12:00 ET, retries 13:00 and 14:00 for a `busy` main slot; `busy` /
  `duplicate` → `[SILENT]`), roles.yaml deadline `15:00`; a holiday Monday skips the week and owes
  nothing. At most 3 `PRODUCT_PROPOSAL`s per run (evidence check: a 4th citing the same run → 422);
  each cites signal records; skips rejected ideas without new evidence. No-op rule `no_new_signals`
  (`clean_no_op.py`): this run's `get_product_signals(include_full=true, window_days ≥ 30)` read holds
  no signal record id absent from every proposal in this run's `list_product_proposals` read (both
  payloads kept); a compact or shorter-window read does not count.
- **`pot-preopen`** (`@coach`, main slot): roles.yaml `pot_jobs.pre_open` entry (`roles.py` shape:
  `skills: [pot-preopen]`, `time: "09:05"` after premarket-check's 08:50 run, `stagger_minutes: 3`,
  `retry_after_minutes: [5, 10]`, `deadline: "09:28"` absolute; the whole-hours retry rule stays for
  the review `pot_jobs` only). `hermes-cron-sync --roles` (`hermes_cron.py`) generates one job
  (+ retry) per pot with a recorded `channel_id` whose `pots[].cadence.pre_open` is true — never
  `due_by_cadence` (false on non-trading days) — named apart from the review jobs. Retry fires may
  differ in minute (`M1,M2 H`); fires at or after the deadline are dropped; a pot whose first fire
  would be at or after the deadline is skipped with a `problem` (reported); `--prune` keeps the
  pre-open jobs of skipped pots. A second `PotSlot` in `OfficeSchedule` (`api/briefing.py`,
  `services/deliverables.py`) owes one deliverable per such pot (channel recorded, existing on that
  session) per trading day (a no-op counts). `begin_run(subject=<pot>)` (`pot-preopen` joins
  `POT_SKILLS` in `write_tools.py`) refuses until the pot's pre-open (or event) check for the session is
  stored (`harness_runs.py`); a pot-preopen harness run without `end_run` times out after 240 s
  (`expire_abandoned`, a per-skill limit in `harness_runs.py`), so one hung pot cannot hold the main
  slot past the others. `pot-preopen` joins `contracts/profile.py::ADVISE_SKILLS` and
  `catalog.py::PROFILE_SKILLS`. No-op rule `clean_pre_open` (`clean_no_op.py`): this run's
  `get_profile` read of the pot for the run's session whose latest check is deterministic, with
  `producer_run_id` `profile-check-pre-open-<date>` or `profile-check-event-<date>` (never post-close),
  `clean` true. Speaks (`PROFILE_REVIEW`) only when it isn't clean.
- **Cadence and language** of `profile-review` / `profile-feedback`: skill text only (SKILL.md reads
  the pot's `cadence` and persona from `get_pot_reviews` / `get_profile`); no code change. Checked by
  `test_profile_skills_read_the_pots_cadence_and_persona`.
- `AGENT_SKILLS` (`catalog.py`), `SKILL_SPECS` (`skill_outputs.py`) and `describe_no_op` branches for
  the new rules; roles.yaml `skills` / `schedule` / `pot_jobs` and `cron-jobs.yaml` entries.
- **Publishing a proposal:** `publish_advisory_analysis` takes `product_proposal` (models.py input;
  MCP golden), and the evidence checks tie it to the run: its `signal_record_ids` and success measure
  must come from a `get_product_signals` read of the same run cited in `grounded_in`, numbers checked
  like every agent write; a failure is a 422 at write time. The proposals ledger (`services/proposals.py`)
  keeps its existing sync-time grounding.

## Done when
- `test_an_agent_product_proposal_must_cite_signals_it_read_in_its_run`; `test_product_discovery_cites_signals_and_skips_rejected_ideas`.
- `test_product_discovery_publishes_at_most_three_proposals`: a 4th in the same run is refused.
- `test_product_discovery_no_op_needs_no_uncited_signal`: accepted when every signal is already cited
  by a proposal; refused with an uncited signal, a missing read, or a compact / short-window read.
- `test_office_skills_reference_only_their_role_tools`.
- `test_chief_brief_is_grounded_in_the_briefing_and_silent_when_empty`: refused without a `get_briefing`
  read or citing another read; an OFFICE_BRIEF that reads as advice → 422; quiet briefing → justified
  no-op;
  `test_chief_brief_and_wrap_are_two_deliverables` (separate deadlines, subjects from roles.yaml).
- `test_staff_review_runs_only_on_the_months_first_session`: `begin_run` refused on other sessions;
  deliverable owed only on the first session (deadline 12:30); publishes STAFF_REVIEW citing
  `get_role_scorecards`; `report_no_op` refused.
- `test_pot_preopen_speaks_only_when_the_pre_open_check_is_not_clean`: a clean pre-open or event check
  is a justified no-op; a post-close check or another session's is not; a not-clean one publishes
  PROFILE_REVIEW.
- `test_pot_preopen_waits_for_the_stored_pre_open_check`.
- `test_pot_preopen_deliverable_owed_per_channelled_pre_open_pot`: not owed for a pot without a
  channel, without pre-open cadence or created after the session.
- `test_a_pot_preopen_run_times_out_after_its_own_limit`: 240 s, while other skills keep
  `AGENT_RUN_TIMEOUT_SECONDS`.
- `test_pot_preopen_jobs_only_for_pre_open_cadence_pots`: by `cadence.pre_open` and channel, also on a
  weekend sync; minute-level retries; no fire at or after 09:28; a pot past the deadline is skipped.
- `test_chief_jobs_only_in_role_mode`.

## Risks and rollback
- Skills are advisory and grounded like every run; OFFICE_BRIEF and pot-preopen's PROFILE_REVIEW stay
  under the no-personal-advice check.
- Many pre-open pots plus a slow premarket-check (busy until ~09:06) can miss 09:28: reported missed,
  never silent; about 7 pots fit the window.
- Removing a role's skill silences it.
