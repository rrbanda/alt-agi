---
id: "0002"
title: "Agent office: role registry, one Hermes profile per role, cron by role (incl. per-pot jobs)"
status: approved
areas:
  - agent-profiles/hermes/**
  - alt_agi/agent_tier/roles.py
  - alt_agi/ops/hermes_cron.py
  - alt_agi/cli.py
  - skills/**
  - contracts/deploy-contract.json
  - scripts/gen_deploy_contract.py
contracts:
  - hermes
  - skills
  - contracts
done_when:
  - tests/unit/test_roles.py::test_every_skill_and_job_belongs_to_exactly_one_role
  - tests/unit/test_roles.py::test_role_profiles_get_only_their_tools
  - tests/unit/test_hermes_cron.py::test_export_writes_one_profile_per_role
  - tests/unit/test_hermes_cron.py::test_jobs_deliver_to_their_role_workspace
  - tests/unit/test_hermes_cron.py::test_per_pot_jobs_follow_the_pots
non_goals:
  - Mattermost bots / channels (alt-infra I1)
  - new skills (spec 0006)
---

# 0002 — Roles and profiles (spec 0001 tasks R1–R4, and V1's decision)

## Problem and evidence
- Every Hermes job runs in one account profile today, plus the public one, with the same tools.
- `#trading` mixes three jobs (spec 0001), so per-role least privilege and per-role workspaces don't exist.
- V1 (Hermes v1.0.5 `cron/scheduler_prompt.py`): cron runs must deliver through `deliver`, not
  `send_message`. Each pot therefore needs its own job.

## Scope
- **Role registry:** `agent-profiles/hermes/roles.yaml` lists each role (`chief`, `pm`, `analyst`,
  `coach`, `product`) with its persona text, skills, MCP tool include list, alt-agi principal,
  workspace (`${CHANNEL_*}` placeholder), schedule and deliverable deadlines. Loaded and validated by
  `agent_tier/roles.py`.
- **Profiles:** `export-hermes-config` writes one Hermes profile per role (persona file,
  `mcp_servers` with only the role's tools, toolsets, Mattermost settings with placeholders). The
  default profile keeps the API server and webhook.
- **Cron:**
  - every job belongs to a role and delivers to `mattermost:${CHANNEL_<ROLE>}`;
  - per-pot jobs (`altagi-pot-<strategy_id>`) are generated from alt-agi's advisory pots, with their
    cadence (spec 0004's due-by-cadence) and delivery `mattermost:<pot channel id>`;
  - `hermes-cron-sync --prune` removes the jobs of deleted pots.
- **Skills:** a role-aware shared context (who I am, where, my limits, hand-offs).

## Risks and rollback
- The existing single profile keeps working until alt-infra switches to the role profiles.
- Placeholders are resolved by alt-infra; an unresolved one fails the sync loudly.
