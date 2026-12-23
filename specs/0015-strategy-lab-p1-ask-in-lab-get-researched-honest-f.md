---
id: "0015"
title: "Strategy Lab P1: ask in lab, get researched honest feedback"
status: approved
areas:
  - alt_agi/contracts/lab.py
  - alt_agi/services/lab.py
  - alt_agi/api/lab.py
  - alt_agi/main.py
  - alt_agi/mcp_server/read_tools.py
  - alt_agi/mcp_server/write_tools.py
  - alt_agi/api/auth.py
  - alt_agi/storage/migrations/m0025_lab_ideas.py
  - alt_agi/agent_tier/catalog.py
  - alt_agi/agent_tier/skill_outputs.py
  - alt_agi/agent_tier/roles.py
  - alt_agi/config/roles.py
  - agent-profiles/hermes/roles.yaml
  - skills/strategy-intake/SKILL.md
  - skills/strategy-research/SKILL.md
  - scripts/gen_deploy_contract.py
  - contracts/deploy-contract.json
contracts:
  - api
  - mcp
  - schema
  - skills
  - hermes
  - contracts
done_when:
  - tests/unit/test_lab_contracts.py::test_idea_states_only_move_forward_or_back_to_feedback
  - tests/integration/test_lab.py::test_an_idea_in_lab_gets_questions_then_a_research_report
  - tests/integration/test_lab.py::test_research_cites_a_do_not_retry_finding_when_the_idea_matches_it
  - tests/integration/test_lab.py::test_cost_check_uses_the_published_cost_model
  - tests/integration/test_lab.py::test_knowledge_catalog_publish_is_runner_only_and_versioned
  - tests/integration/test_lab.py::test_research_runs_on_the_public_principal_and_reads_no_account_data
  - tests/unit/test_roles.py::test_quant_role_owns_lab_and_chats_with_approvals
  - tests/contract/test_skills.py::test_lab_skills_emit_their_typed_outputs
non_goals:
  - StrategySpec, pre-registration or approval cards (P2, own spec)
  - code generation, the engineer on alt-backend, OpenCode (P3)
  - running any backtest (P4) or any strategy (P5)
  - a second user (one owner per install)
---

# 0015 — Strategy Lab P1: ask in #lab, get researched, honest feedback

Design: `docs/concepts/strategy-lab.md`.

## Problem and evidence
The owner's ideas arrive in conversation and take days of manual research, and most fail:
- 12 daily-bar variants have failed their pre-registered tests (alt-data F-0001, F-0008, F-0009);
- ALT-SWING-01 cost a day to build and test before failing on rules the record already pointed to.

Strategy Copilot accepts only ORB parameter changes (`NOT_IN_CATALOG` for anything new). No step in
the system turns an idea into researched feedback, or checks it against the record first.

## Scope
- **New role `quant`** (`roles.yaml`): channel `#lab`, chat `actions` on `hermes-chat`, with writes
  behind the owner's approval. It owns skill `strategy-intake`, which turns a thread into a precise
  `LabIdea`: universe, cadence, entries/exits, risk, goal.
- **`@analyst` gains skill `strategy-research`** (public principal, no account data). Given an idea
  record, it writes a typed `LabResearchReport` with five findings:
  - the matching alt-data findings and `do_not_retry` entries;
  - turnover × the calibrated cost model against the expected gross edge;
  - data availability against the datasets;
  - published evidence, with sources;
  - a verdict: `promising | doubtful | already_failed | infeasible`, with reasons.
- `@quant` relays the report in the thread. The owner refines and asks again.
- **Lab knowledge catalog:** `PUT /v1/lab/knowledge` (principal `experiment-runner` only, versioned
  like the experiment catalog). It holds the findings, datasets, cost model and global trial count.
  Read through MCP `get_lab_knowledge`.
- **Table `lab_ideas`** (migration m0025) with states `DRAFT → RESEARCHING ⇄ FEEDBACK`. P2 adds the
  rest.

## Done when
- Idea states move only along the allowed edges.
- An idea in `#lab` gets clarifying questions, then a research report in the same thread.
- An idea matching a `do_not_retry` entry, e.g. "daily single-stock swing", is told so, citing the
  finding.
- The cost check uses the published cost model, never a number in a prompt.
- Only the runner can publish the knowledge catalog, and each version is immutable.
- Research runs on the public principal and reads no account data.
- `quant` owns the lab skills and chats with approvals.
- Both skills emit their typed outputs.

## Risks and rollback
- **Wrong or overconfident research.** Every claim cites a record or a source. Verdicts are advice;
  nothing is built or run in P1.
- **Bot noise.** One thread per idea; `#lab` is muted.
- **Rollback:** remove the role and the skills from `roles.yaml` and `catalog.py`. The table and the
  catalog stay unused.
- **alt-infra (I-step):** bot `quant`, channel `#lab`, `CHANNEL_QUANT`.
- **alt-backend:** the runner publishes the knowledge catalog from its alt-data checkout.
