---
id: "0009"
title: "Chief and HolmesGPT on MCP: an office run slot"
status: draft
areas:
  - alt_agi/services/agent_runs.py
  - alt_agi/agent_tier/service.py
  - alt_agi/agent_tier/harness_runs.py
  - alt_agi/agent_tier/scope.py
  - alt_agi/agent_tier/read_evidence.py
  - alt_agi/agent_tier/verification.py
  - alt_agi/agent_tier/clean_no_op.py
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
  - alt_agi/api/auth.py
  - alt_agi/api/agent_runs.py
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
  - tests/integration/test_office_slot.py::test_chief_writes_only_its_own_skills_advisory_output
  - tests/integration/test_office_slot.py::test_non_run_principals_resolve_to_no_run
  - tests/integration/test_office_slot.py::test_holmesgpt_reaches_only_its_ops_read_tools_over_mcp
  - tests/integration/test_office_slot.py::test_a_chief_job_runs_twice_a_day_by_subject
  - tests/unit/test_role_registry.py::test_chief_is_its_own_class
  - tests/unit/test_roles.py::test_chief_role_has_run_tools_and_its_advisory_output_only
  - tests/unit/test_tool_failures.py::test_every_mcp_tool_has_a_metric_label
non_goals:
  - chat for @chief or @product (their own chat-slot principals: a later spec)
  - the chief skills' text (spec 0007)
  - any change to the main or chat slots' behaviour for agent principals
  - a migration (the slot is derived from the run's requested_by principal and skill; no agent_runs column)
---

# 0009 — Chief and HolmesGPT on MCP: an office run slot

Depends on spec 0003 (merged): `Role.CHIEF`, `Role.HOLMESGPT`, `enforce_read_only`, `get_briefing`,
`get_role_scorecards`, `services/deliverables.py`.

## Problem and evidence
- Spec 0003 made `chief` a read-only REST principal and deliberately not an agent principal. As an
  agent principal, chief's reads during a running pm or coach job would land in that job's evidence
  ledger (one main slot), and chief could reach the main slot's run.
- But spec 0007's `chief-brief` (08:30 brief, 17:45 wrap) and `staff-review` are `@chief` jobs. A grounded
  job needs its own run. Production `/mcp` admits agent principals only, so neither `@chief`
  (roles.yaml, `ALT_AGI_CHIEF_TOKEN`) nor HolmesGPT (alt-infra I6) can connect.
- A security hole appears once they connect: `services/agent_runs.current_run` returns the main run for
  any non-chat principal, and `report_no_op` (in-process) checks no principal, so a non-agent caller
  could record a no-op on the pm's run.
- `get_briefing` / `get_role_scorecards` have no tool-failure label; two tests carry documented
  exceptions.

## Scope
- **Office run slot** for the `CHIEF_PRINCIPALS` (beside the main and chat slots). An office run is bound
  to the chief principal that began it (`requested_by`). That principal's reads and writes resolve
  only to that run; another chief principal's reads aren't recorded and its writes are refused. Office
  runs never block, and are never blocked by, main or chat runs. A citation of another slot's run →
  422 both ways (`_cites_other_slot`).
- **Fail closed for everyone else:** holmesgpt, run-reader, every role principal and every non-run
  principal resolve to **no run**: write tools, `report_no_op`, `calc` refs and evidence recording are
  refused or skipped. Anonymous test callers keep the main slot.
- **What chief may do in its run:** begin and end only its own role's skills (from `roles.yaml`;
  trigger `harness`, like every Hermes-started job). Publish only those skills' expected advisory output
  (`SKILL_SPECS`) through `POST /v1/intelligence` with `producer_run_id` = its active office run, or a
  justified `report_no_op`. chief's token keeps exactly `["read"]`: `api/auth.py` admits exactly that
  one write while the office run is active, and every other write stays 403 `READ_ONLY_PRINCIPAL`.
  Provenance rules 1–7, grounding, run-scope and number checks apply to chief's office writes as they
  do to agent writes. They create no `agent_findings` and no escalation.
- **Two runs a day, one skill:** a chief job names its `subject` (e.g. `brief` / `wrap`), so the morning
  run doesn't satisfy the evening one. Duplicate refusal and the deliverables (spec 0003) match per job
  by (skill, subject, session).
- **Justified no-op:** a chief job whose briefing has nothing to say ends `report_no_op` with the reason
  `nothing_to_report` (re-checked against its `get_briefing` read: no decisions, no missed deliverables).
  That's what a `[SILENT]` reply records.
- **Environments:** an office run's environment must be in the chief token's `environments`. Production
  refuses a chief token without an `environments` list. Records stay in the run's environment, so no
  live-derived number reaches a paper record.
- **/mcp in production** admits the `CHIEF_PRINCIPALS` and `HOLMESGPT_PRINCIPALS`. HolmesGPT's calls
  still go through its confined allow-list, so only `get_ops_status` and `get_briefing(role=sre)`
  succeed. It never begins a run.
- **Startup rules:** chief is its own class: never an agent, role, copilot or worker principal or a
  producer; never admin; token exactly `["read"]` plus `environments`.
- **Liveness and value:** `/v1/agent/status` shows `office_run`. Office runs count in `/v1/agent/value`
  like harness runs, and in the role scorecards under `chief`.
- **roles.yaml / profile:** `chief`'s principal comment, its `limits` text, and the validator's meaning
  of `read_only`. A read-only role may carry `begin_run`, `end_run`, `report_no_op` and
  `publish_advisory_analysis` (for its own skills' kinds only), never any other write tool. `chief`'s
  tools gain `get_briefing`, `get_role_scorecards` and those four. The account profile
  (`altagi/config.yaml`) lists `get_briefing` and `get_role_scorecards` on its read servers. Both
  documented test exceptions go, and `_KNOWN_TOOL_LABELS` covers every MCP tool. The settings
  description (`config/auth.py`) and the deploy-contract note (`gen_deploy_contract.py`) describe chief's
  new class.

## Done when
- `test_chief_runs_in_its_own_slot_and_never_touches_the_main_run`: with a pm run active, chief begins a
  chief role skill (a test fixture registered in roles, `AGENT_SKILLS` and `SKILL_SPECS`). Its reads land
  only in its own ledger, pm's `begin_run` still succeeds, both verify, and citing the other slot's run
  → 422 both ways.
- `test_chief_writes_only_its_own_skills_advisory_output`: the expected kind is accepted; another kind,
  an experiment, a snapshot, a pot change, a non-chief skill's `begin_run`, and any `POST
  /v1/intelligence` outside its run are refused. A justified `report_no_op` inside its run verifies.
- `test_non_run_principals_resolve_to_no_run`: holmesgpt, the run-reader and chief without a run of its
  own: `report_no_op`, `end_run` and `report_capability_gap` are refused, and the pm run's ledger and
  outcome are untouched.
- `test_holmesgpt_reaches_only_its_ops_read_tools_over_mcp`: in production mode HolmesGPT connects to
  `/mcp`; `get_ops_status` and `get_briefing(role=sre)` work, and every other tool is refused.
- `test_a_chief_job_runs_twice_a_day_by_subject`: `brief` then `wrap` on one session are two runs and two
  deliverables; a second `brief` is a duplicate.
- `test_chief_is_its_own_class`: the production startup refusals above.
- `test_chief_role_has_run_tools_and_its_advisory_output_only`: the roles.yaml validator rules above.
- `test_every_mcp_tool_has_a_metric_label` (existing test): passes with no exception.

## Risks and rollback
- Two runs can be active at once (main and office). The run ledger, verification and evidence key on
  the run id; deliverables key on (trigger, skill, subject, session).
- chief gains one narrow write (its own skills' advisory output, inside its own run), grounded and
  verified like any agent write.
- Removing the chief / holmesgpt names from `/mcp` admission turns this off. Revert = this spec's
  commits.
