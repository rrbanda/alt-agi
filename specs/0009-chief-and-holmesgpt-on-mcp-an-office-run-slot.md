---
id: "0009"
title: "Chief and HolmesGPT on MCP: an office run slot"
status: approved
areas:
  - alt_agi/services/agent_runs.py
  - alt_agi/agent_tier/service.py
  - alt_agi/agent_tier/harness_runs.py
  - alt_agi/agent_tier/schedule.py
  - alt_agi/agent_tier/scope.py
  - alt_agi/agent_tier/read_evidence.py
  - alt_agi/agent_tier/verification.py
  - alt_agi/agent_tier/clean_no_op.py
  - alt_agi/agent_tier/skill_outputs.py
  - alt_agi/agent_tier/catalog.py
  - alt_agi/agent_tier/roles.py
  - alt_agi/agent_tier/tool_failures.py
  - alt_agi/agent_tier/value.py
  - alt_agi/storage/repos/agent_value.py
  - alt_agi/services/deliverables.py
  - alt_agi/services/principals.py
  - alt_agi/services/provenance.py
  - alt_agi/mcp_server/asgi.py
  - alt_agi/mcp_server/core.py
  - alt_agi/mcp_server/write_tools.py
  - alt_agi/mcp_server/research_tools.py
  - alt_agi/api/auth.py
  - alt_agi/api/agent_runs.py
  - alt_agi/api/briefing.py
  - alt_agi/config/roles.py
  - alt_agi/config/auth.py
  - agent-profiles/hermes/roles.yaml
  - agent-profiles/hermes/altagi/config.yaml
  - scripts/gen_deploy_contract.py
  - contracts/deploy-contract.json
contracts:
  - settings
  - hermes
  - contracts
  - mcp
done_when:
  - tests/integration/test_office_slot.py::test_chief_runs_in_its_own_slot_and_never_touches_the_main_run
  - tests/integration/test_office_slot.py::test_office_run_is_bound_to_the_chief_that_began_it
  - tests/integration/test_office_slot.py::test_chief_writes_only_its_own_skills_advisory_output
  - tests/integration/test_office_slot.py::test_chief_is_refused_a_capability_gap_in_its_own_run
  - tests/integration/test_office_slot.py::test_non_run_principals_resolve_to_no_run
  - tests/integration/test_office_slot.py::test_holmesgpt_reaches_only_its_ops_read_tools_over_mcp
  - tests/integration/test_office_slot.py::test_office_skills_are_begun_only_by_chief
  - tests/integration/test_office_slot.py::test_office_run_takes_the_chief_tokens_account_environment
  - tests/integration/test_office_slot.py::test_an_abandoned_office_run_times_out_and_is_swept_at_startup
  - tests/integration/test_office_slot.py::test_a_chief_job_runs_twice_a_day_by_subject
  - tests/integration/test_office_slot.py::test_a_chief_job_needs_a_declared_subject
  - tests/integration/test_office_slot.py::test_nothing_to_report_is_refused_unless_the_whole_briefing_is_quiet
  - tests/integration/test_office_slot.py::test_office_runs_count_in_value_and_the_chief_scorecard
  - tests/unit/test_role_registry.py::test_chief_is_its_own_class
  - tests/unit/test_roles.py::test_chief_role_has_run_tools_its_advisory_output_and_jobs_only
  - tests/unit/test_tool_failures.py::test_every_mcp_tool_has_a_metric_label
non_goals:
  - chat for @chief or @product (their own chat-slot principals: a later spec)
  - the chief skills, their kinds, SkillSpec entries and cron jobs (spec 0007)
  - any change to the main or chat slots' behaviour for agent principals
  - a migration (the slot is derived from the run's requested_by principal and skill; no agent_runs column)
  - an OpenAPI change (route docstrings unchanged; `/v1/agent/status` is an untyped object)
  - a briefing payload change (the no-op rule reads existing fields)
---

# 0009 — Chief and HolmesGPT on MCP: an office run slot

Depends on spec 0003 (merged, origin/main 6d5a423): `Role.CHIEF`, `Role.HOLMESGPT`,
`api/auth.py::enforce_read_only`, `get_briefing`, `get_role_scorecards`, `services/deliverables.py`.

## Problem and evidence
- Spec 0003 made `chief` a read-only REST principal, deliberately not an agent principal: as one, its
  reads during a pm / coach job would land in that job's ledger (one main slot).
- Spec 0007's `chief-brief` and `staff-review` are `@chief` jobs and need their own grounded run.
  Production `/mcp` (`mcp_server/asgi.py::_authorize`) admits agent principals only, so neither
  `@chief` (`ALT_AGI_CHIEF_TOKEN`) nor HolmesGPT (alt-infra I6) can connect.
- Holes once they connect: `services/agent_runs.current_run` returns the main run for any non-chat
  principal, and the in-process `report_no_op` checks no principal (a non-agent could no-op the pm's
  run). `begin_harness_run` would refuse a chief skill anyway: `_profile_allows` checks it against the
  ALT-ORB-01 profile.
- `get_briefing` / `get_role_scorecards` have no tool-failure label; `tests/unit/test_tool_failures.py`
  (`_PENDING_LABELS`) and `tests/integration/test_agent_tier.py` (`office_reads`) carry exceptions.

## Scope
- **Office run slot** for `CHIEF_PRINCIPALS` (beside main and chat; `AgentTierState.office`). An office
  run is bound to the chief principal that began it (`requested_by`): only that principal's reads,
  `calc` refs and writes resolve to it; another chief principal's reads aren't recorded and its writes
  are refused. Office runs never block, and are never blocked by, main or chat runs;
  `expire_abandoned` and the startup orphan sweep cover them. Citing another slot's run → 422 both
  ways (`_cites_other_slot`).
- **Fail closed for everyone else:** holmesgpt, run-reader, every role principal and every other
  non-agent principal resolve to **no run** (`current_run`, `ledger_run_for`): write tools,
  `report_no_op`, `end_run`, `report_capability_gap`, `calc` refs and evidence recording are refused or
  skipped. Anonymous test callers (auth off) and calls without a principal (no HTTP request, e.g.
  `/v1/agent/status`'s `current_run()`) keep the main slot.
- **Office skills = the chief role's `skills` in roles.yaml.** Begun only by a `CHIEF_PRINCIPALS`
  principal through `begin_run` (trigger `harness`; `_agent_caller` in `write_tools.py` admits chief
  for `begin_run` / `end_run`); `begin_run` by any other principal, `service.start_run`, `POST
  /v1/agent/runs` and `AGENT_SCHEDULE` (`schedule.py` parse) refuse them. A chief principal begins only
  office skills. They are exempt from the profile check in `harness_runs.py` (never added to the
  ALT-ORB-01 profile); the run keeps the default `strategy_id` and takes the chief token's account
  environment.
- **What chief may write, inside its own office run only:** its skill's expected AdvisoryAnalysis kind
  (`SKILL_SPECS`) through `POST /v1/intelligence` with `producer_run_id` = that run, or a justified
  `report_no_op`. Its token keeps exactly `["read"]`: `api/auth.py` admits exactly `POST
  /v1/intelligence` for a chief principal while it has an active office run (the scope and
  `enforce_read_only` checks both); every other write stays 403 `READ_ONLY_PRINCIPAL`.
  `report_capability_gap` (in-process, `research_tools.py`) is refused for chief. Provenance rules
  1–7 (`services/provenance.py`) apply to chief exactly as to agent writes: a chief `POST
  /v1/intelligence` must cite its own active office run as `producer_run_id` (rule 1: no run id, e.g.
  `model_id=deterministic`, → 422; rule 6 admits only that run), plus grounding, run-scope and number
  checks; no `agent_findings`, no escalation (`advisory_findings` stays agent-only).
- **Subjects:** every chief job's `subject` is required and must be one its role's schedule entries
  declare (roles.yaml `schedule: - {job, deadline, subject}`; `agent_tier/roles.py` validates a subject
  only on chief entries, unique per role). `begin_run` accepts for skill S the subjects of the chief
  entries whose cron job (`cron-jobs.yaml`) runs S, loaded as `api/briefing.py::_registry` loads them.
  Duplicate refusal matches (skill, subject, session). Deliverables match per job by (skill, subject,
  session): `ScheduledJob.subject` set in `api/briefing.py::_scheduled_jobs` filters attempts on
  `args.subject` in `services/deliverables.py` only; the deliverable row's `subject` stays null (it
  marks per-pot rows, which @sre never sees), and per-pot jobs keep matching `strategy_id`. The
  `begin_run` `subject` description adds "office skills: the job's declared subject, given in its
  prompt" (MCP golden).
- **Justified no-op `nothing_to_report`** (rule name and `describe_no_op` branch in
  `skill_outputs.py`, handler in `clean_no_op.py`, dispatched by `verification.py`): the cited evidence
  must include this run's own `get_briefing` read with `role` omitted or `chief`, for the run's
  `session_date`, with its payload kept, showing `decisions` empty, no `missed` / `late_in_progress`
  deliverable, `info.sre.alerts_firing == 0` and `info.sre.kill_switch.trading_allowed` true. Anything
  else → no-op refused. That is what a `[SILENT]` reply records.
- **Environments:** production refuses a chief token whose `environments` is missing or does not hold
  exactly one account environment (`paper` or `live`) plus optionally `public`; in every environment
  (auth-off tests excepted) `begin_run` refuses an office skill for such a token. The office run takes
  that environment, so no live-derived number reaches a paper record (the evidence checks only tell
  public from non-public). **Rollout:** alt-infra sets `environments` on the chief token before this
  deploys, else production refuses to start.
- **/mcp in production** admits `CHIEF_PRINCIPALS` and `HOLMESGPT_PRINCIPALS`. A server-side
  per-principal tool allow-list in `AltAgiMCP.call_tool` (`core.py`) lets holmesgpt call only
  `get_ops_status` and `get_briefing` (as role `sre`); every other tool, `calc` included, is refused
  before it runs. It never begins a run.
- **Startup rules (`config/roles.py`):** chief is its own class — never an agent, role, copilot or
  worker principal or a producer; never admin; token exactly `["read"]` plus the environments rule.
- **Liveness and value:** `/v1/agent/status` gains `office_run` (`run_id`, `skill`), shown like
  `active_run` / `chat_run`. Office runs (trigger `harness`) count in `/v1/agent/value` and in the role
  scorecards under `chief` (skill → role from roles.yaml).
- **roles.yaml / profiles:** chief's principal comment and `limits`; a read-only role may carry
  `begin_run`, `end_run`, `report_no_op`, `publish_advisory_analysis` and scheduled jobs, never any
  other write tool, chat writes or `report_capability_gap` (`agent_tier/roles.py`). chief's tools gain
  `get_briefing`, `get_role_scorecards` and those four. `altagi/config.yaml` lists `get_briefing` and
  `get_role_scorecards` on its read servers. Both test exceptions go; `_KNOWN_TOOL_LABELS` covers every
  MCP tool. `config/auth.py` (setting description) and `gen_deploy_contract.py` describe chief's class
  and the environments requirement.

## Done when
- `test_chief_runs_in_its_own_slot_and_never_touches_the_main_run`: with a pm run active, chief begins
  a fixture office skill (registered in roles, `AGENT_SKILLS`, `SKILL_SPECS`); its reads land only in
  its ledger, pm's `begin_run` still succeeds, both verify; citing the other slot's run → 422 both ways;
  `/v1/agent/status` shows `office_run`; in production mode chief connects to `/mcp`.
- `test_office_run_is_bound_to_the_chief_that_began_it`: a second `CHIEF_PRINCIPALS` name's reads are
  not recorded and its writes and `end_run` are refused.
- `test_chief_writes_only_its_own_skills_advisory_output`: the expected kind is accepted; another kind,
  an experiment, a snapshot, a pot change, a write without `producer_run_id` and any `POST
  /v1/intelligence` outside its run are refused; a justified `report_no_op` inside its run verifies.
- `test_chief_is_refused_a_capability_gap_in_its_own_run`.
- `test_non_run_principals_resolve_to_no_run`: holmesgpt, the run-reader and chief without a run:
  `report_no_op`, `end_run`, `report_capability_gap` refused; the pm run's ledger and outcome untouched;
  a call without a principal still resolves to the main run.
- `test_holmesgpt_reaches_only_its_ops_read_tools_over_mcp`: production mode; `get_ops_status` and
  `get_briefing(role=sre)` work; every other tool, `calc` included, is refused.
- `test_office_skills_are_begun_only_by_chief`: `begin_run` by `hermes`, `start_run`, `POST
  /v1/agent/runs` and an `AGENT_SCHEDULE` entry are refused for an office skill; chief is refused a
  non-office skill; chief's begin passes without the ALT-ORB-01 profile listing the skill.
- `test_office_run_takes_the_chief_tokens_account_environment`: the run and its record take the token's
  account environment; a token with no or two account environments is refused at `begin_run`.
- `test_an_abandoned_office_run_times_out_and_is_swept_at_startup`: `expire_abandoned` times it out;
  a restart marks it orphaned.
- `test_a_chief_job_runs_twice_a_day_by_subject`: two subjects on one session are two runs and two
  deliverables (row `subject` null); a second run of the first subject is a duplicate.
- `test_a_chief_job_needs_a_declared_subject`: no subject, or an undeclared one, is refused.
- `test_nothing_to_report_is_refused_unless_the_whole_briefing_is_quiet`: refused with a decision, a
  missed deliverable, a firing alert, a HALTED kill switch, a `role=sre` read, another session's read or
  a digest-only read; accepted on a quiet whole-office read.
- `test_office_runs_count_in_value_and_the_chief_scorecard`.
- `test_chief_is_its_own_class`: the startup refusals above, incl. no / two account environments.
- `test_chief_role_has_run_tools_its_advisory_output_and_jobs_only`: the roles.yaml validator rules.
- `test_every_mcp_tool_has_a_metric_label` (existing): passes with no exception.

## Risks and rollback
- Up to three runs active at once (main, chat, office); ledger, verification and evidence key on the run
  id; deliverables on (trigger, skill, subject, session).
- chief gains one narrow write (its own skill's advisory output, inside its own run), grounded and
  verified like any agent write.
- The chief token's `environments` restriction also narrows chief's REST reads to one account
  environment (plus public).
- Removing the chief / holmesgpt names from `/mcp` admission turns this off. Revert = this spec's commits.
