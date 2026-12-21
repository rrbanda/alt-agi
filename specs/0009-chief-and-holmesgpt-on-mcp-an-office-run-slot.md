---
id: "0009"
title: "Chief and HolmesGPT on MCP: an office run slot"
status: draft
areas:
  - alt_agi/agent_tier/state.py
  - alt_agi/agent_tier/service.py
  - alt_agi/agent_tier/harness_runs.py
  - alt_agi/agent_tier/scope.py
  - alt_agi/agent_tier/read_evidence.py
  - alt_agi/agent_tier/tool_failures.py
  - alt_agi/services/agent_runs.py
  - alt_agi/mcp_server/asgi.py
  - alt_agi/mcp_server/core.py
  - alt_agi/mcp_server/write_tools.py
  - alt_agi/api/auth.py
  - alt_agi/services/principals.py
  - alt_agi/services/provenance.py
  - alt_agi/config/roles.py
  - agent-profiles/hermes/roles.yaml
  - contracts/deploy-contract.json
contracts:
  - settings
  - hermes
  - contracts
  - mcp
done_when:
  - tests/integration/test_office_slot.py::test_chief_runs_in_its_own_slot_and_never_touches_the_main_run
  - tests/integration/test_office_slot.py::test_chief_writes_only_its_own_skills_advisory_output
  - tests/integration/test_office_slot.py::test_holmesgpt_reaches_only_its_ops_read_tools_over_mcp
  - tests/unit/test_tool_failures.py::test_every_mcp_tool_has_a_failure_label
non_goals:
  - chat for @chief or @product (their own chat-slot principals: a later spec)
  - the chief skills themselves (spec 0007)
  - any change to the main or chat slots' behaviour
---

# 0009 — Chief and HolmesGPT on MCP: an office run slot

## Problem and evidence
- Spec 0003 made `chief` a read-only REST principal and deliberately not an agent principal. As an
  agent principal, chief's reads during a running pm or coach job would land in that job's evidence
  ledger (alt-agi has one main run slot) and break its verification, and chief could reach
  `begin_run`, `end_run` and `report_no_op` on the main slot. Found by the spec 0003 review.
- But spec 0007's `chief-brief` and `staff-review` are jobs of `@chief`. A grounded job needs its own
  run: reads recorded in its ledger, an advisory output, verification. Production `/mcp` also admits
  agent principals only, so neither `@chief` (roles.yaml, `ALT_AGI_CHIEF_TOKEN`) nor HolmesGPT
  (alt-infra I6) can connect.
- The spec 0003 tools `get_briefing` and `get_role_scorecards` have no tool-failure label (failures are
  counted as "other"); two tests carry documented exceptions until then.

## Scope
- **An office run slot** for the `chief` principals (beside the main and chat slots): chief's runs,
  reads and writes bind only to the office slot's active run. They never block, or are blocked by, a
  main-slot or chat run, and a chief call never resolves to another slot's run (and vice versa).
- **chief begins and ends only its own role's skills** (from `roles.yaml`, e.g. `chief-brief`,
  `staff-review`), through `begin_run` / `end_run`. Inside such a run it may publish **only** that
  skill's advisory output (`SKILL_SPECS`) or `report_no_op`. Outside a run, and on every other route,
  it stays read-only exactly as spec 0003 built it: no experiments, pot changes, snapshots, copilot or
  admin.
- **/mcp in production** admits the `chief` principals and the `holmesgpt` principals. HolmesGPT's
  tool calls still go through its confined allow-list, so only its ops read tools succeed; its reads
  outside a run are not recorded, and it can never begin a run.
- The startup rules change from "chief must not be an agent principal" to "chief is its own class":
  never an agent, role, copilot or worker principal or a producer; never admin; at most `read` plus the
  office-slot exception above.
- `roles.yaml`: the `chief` role's principal comment and its tools (adds `get_briefing`,
  `get_role_scorecards`, `begin_run`, `end_run`, `report_no_op`). `_KNOWN_TOOL_LABELS` covers every MCP
  tool, and both documented test exceptions are removed.

## Done when
- `test_chief_runs_in_its_own_slot_and_never_touches_the_main_run`: with a pm run active, chief begins
  `chief-brief`; its reads land only in its own ledger, the pm run's ledger is unchanged, and both
  verify.
- `test_chief_writes_only_its_own_skills_advisory_output`: chief's run publishes its expected kind;
  another kind, an experiment, a snapshot or a pot change is refused, and so is any write outside its
  run.
- `test_holmesgpt_reaches_only_its_ops_read_tools_over_mcp`: in production mode, HolmesGPT connects to
  `/mcp` and its ops read tools work; every other tool is refused, and `begin_run` is refused.
- `test_every_mcp_tool_has_a_failure_label`: every name in `TOOL_NAMES` has a label.

## Risks and rollback
- A new slot is new concurrency: two runs (main and office) can be active at once. The run ledger,
  verification and the deliverable deadlines already key on the run id, not the slot.
- chief gains one narrow write (its own skills' advisory output, inside its own run). Every write is
  grounded and verified like any agent write.
- Removing the `chief` / `holmesgpt` names from `/mcp` admission turns this off; revert = this spec's
  commits.
