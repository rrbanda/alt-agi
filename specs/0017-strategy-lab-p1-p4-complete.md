---
id: "0017"
title: "Strategy Lab P1-P4, complete (supersedes 0015 and 0016)"
status: approved
areas:
  - alt_agi/contracts/lab.py
  - alt_agi/contracts/strategy_spec.py
  - alt_agi/contracts/advisory.py
  - alt_agi/contracts/export_schemas.py
  - alt_agi/services/lab.py
  - alt_agi/services/lab_trials.py
  - alt_agi/services/principals.py
  - alt_agi/services/agent_runs.py
  - alt_agi/storage/repos/lab.py
  - alt_agi/storage/repos/__init__.py
  - alt_agi/storage/duckdb_repositories.py
  - alt_agi/storage/migrations/__init__.py
  - alt_agi/storage/migrations/m0025_strategy_lab.py
  - alt_agi/api/lab.py
  - alt_agi/api/auth.py
  - alt_agi/main.py
  - alt_agi/cli.py
  - alt_agi/config/auth.py
  - alt_agi/config/roles.py
  - alt_agi/config/agent.py
  - alt_agi/mcp_server/**
  - alt_agi/agent_tier/**
  - alt_agi/ops/hermes_cron.py
  - alt_agi/engineer/**
  - engineer/**
  - agent-profiles/hermes/**
  - skills/strategy-intake/**
  - skills/strategy-research/**
  - skills/strategy-spec/**
  - skills/strategy-report/**
  - contracts/v1/**
  - contracts/deploy-contract.json
  - contracts/engineer-deploy-contract.json
  - scripts/gen_deploy_contract.py
  - scripts/gen_engineer_contract.py
  - scripts/gen_docs.py
contracts:
  - api
  - mcp
  - schema
  - settings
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
  - tests/unit/test_strategy_spec.py::test_spec_matches_the_alt_backend_schema
  - tests/unit/test_strategy_spec.py::test_overrides_that_relax_the_template_are_rejected
  - tests/unit/test_lab_contracts.py::test_idea_states_follow_the_full_lifecycle
  - tests/integration/test_lab_specs.py::test_spec_needs_the_owners_approval_and_is_frozen_after
  - tests/integration/test_lab_specs.py::test_approval_counts_a_trial_before_any_code_exists
  - tests/integration/test_lab_trials.py::test_runner_claims_only_approved_specs_with_a_pinned_commit
  - tests/integration/test_lab_trials.py::test_holdout_is_queued_only_after_development_passed
  - tests/integration/test_lab_trials.py::test_result_moves_the_idea_and_is_reported_in_its_thread
  - tests/integration/test_lab_trials.py::test_trial_endpoints_are_runner_only
  - tests/unit/test_engineer_tasks.py::test_implement_strategy_touches_only_its_package_on_alt_backend
  - tests/contract/test_skills.py::test_strategy_spec_and_report_skills_emit_typed_outputs
non_goals:
  - running any strategy in shadow or paper (P5, own spec and ADR)
  - auto-merge of a strategy PR (a person merges, and only after a passing trial)
  - a second harness (OpenCode); the bake-off is a later spec, behind the same task
  - intraday, shorting, options (alt-backend ADR-010 v1 limits)
  - relaxing any pass-rule floor
  - a second user (one owner per install)
---

# 0017 — Strategy Lab P1–P4, complete

**Supersedes 0015 and 0016.** Same scope, same tests; the earlier two can't be built as approved:
- their `areas` leave out files the work needs: the migration registry, the repo module, the MCP
  tool list and models, the role and auth config, `contracts/v1` and the generators;
- 0015 changes `alt_agi/config/roles.py` without declaring the `settings` contract;
- an approved spec can't be re-approved under the same slug.

This spec is their union, with the file list and contracts corrected. 0015 and 0016 stay as
records and are never built.

Design: `docs/concepts/strategy-lab.md`. Execution side, already built in alt-backend (PR #105,
#106): Strategy SDK, conformance kit, agent PR gate, pre-registered trial runner, sandbox,
`contracts/strategy-spec.schema.json`, the knowledge-catalog publisher.

## Problem and evidence
The owner's ideas arrive in conversation and take days of manual research, and most fail:
- 12 daily-bar variants have failed their pre-registered tests (alt-data F-0001, F-0008, F-0009);
- ALT-SWING-01 cost a day to build and test before failing on rules the record already pointed to.

Strategy Copilot accepts only ORB parameter changes (`NOT_IN_CATALOG` for anything new). No step in
the system turns an idea into researched feedback, or checks it against the record first.

After feedback, a promising idea still needs a person to write the spec, the code, the
pre-registration and the backtest. The execution side now exists and is verified end to end on an
example candidate (alt-backend #106). Nothing connects an approved idea to it.

## Scope
### P1: ask in #lab, get researched feedback (was 0015)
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

### P2–P4: approved spec to tested strategy (was 0016)
- **P2, spec + approval.**
  - Skill `strategy-spec` (`@quant`) turns a FEEDBACK idea into a typed `StrategySpec` that
    mirrors alt-backend's schema: rules, a pass template with only-tightening overrides, ≥ 2
    test vectors.
  - `@quant` posts it in the thread as a change card. Only the owner (`approvers_only`) can
    approve. Approval stores the spec digest and the time; after that the spec is immutable.
  - Approval is the pre-registration of record. It adds one to the global trial count before
    any code exists.
  - States `SPEC_READY → APPROVED`.
- **P3, codegen.**
  - Engineer task `implement-strategy` (Pi, existing runner and guards) on rrbanda/alt-backend.
  - Input: one approved spec. Output: one PR on `agent/strategy-<package>`, labelled `agent-pr`,
    touching only `app/strategies/<package>/**` and `tests/strategies/<package>/**`:
    `strategy.py` with `build()`, `spec.json`, `test_vectors.json`.
  - alt-backend's PR gate and conformance kit judge it. At most 1 open, never merged.
  - State `BUILDING`.
- **P4, trials.**
  - Endpoints for principal `experiment-runner` only: `POST /v1/lab/trials/claim` and
    `POST /v1/lab/trials/{id}/results`, with a claim lease as for experiments.
  - A trial is claimable only for an APPROVED spec whose PR head commit (full sha) has passed the
    gate. The holdout step is queued only after a development result with `pass: true` for the
    same digest.
  - Results move the idea to `TESTING → PASSED | FAILED`. Skill `strategy-report` has `@quant`
    post the verdict and the numbers in plain words in the idea's thread.
  - The record goes to the alt-data export, as for experiments.

The table is a single migration (`m0025_strategy_lab`): `lab_ideas` with the full state set,
plus `lab_specs` and `lab_trials`.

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
- The spec model matches alt-backend's `strategy-spec.schema.json`. Overrides that relax a
  template are rejected.
- Idea states follow the full lifecycle, `DRAFT … PASSED | FAILED`, along allowed edges only.
- A spec needs the owner's approval and can't change after it. Approval counts a trial before
  any code exists.
- The runner claims only approved specs with a pinned commit. The holdout is queued only after
  development passed. A result moves the idea and is reported in its thread. The trial
  endpoints are runner-only.
- `implement-strategy` touches only its package on alt-backend.
- Both new skills emit typed outputs.

## Risks and rollback
- **Wrong or overconfident research.** Every claim cites a record or a source. Verdicts are advice;
  nothing is built or run in P1.
- **Bot noise.** One thread per idea; `#lab` is muted.
- **Rollback:** remove the role and the skills from `roles.yaml` and `catalog.py`. The table and the
  catalog stay unused.
- **alt-infra (I-step):** bot `quant`, channel `#lab`, `CHANNEL_QUANT`.
- **alt-backend:** the runner publishes the knowledge catalog from its alt-data checkout.
- **Generated code misbehaves.** It runs only in alt-backend's sandbox (no network, no secrets,
  read-only), after static gates on the host. It is never merged automatically. Nothing reaches
  shadow or paper in this spec.
- **Trial-count inflation lowers every later verdict's credibility.** That is intended: each
  approval spends one trial, so the owner approves sparingly.
- **Rollback:** remove `implement-strategy` from `schedule.toml` and the two skills from
  `catalog.py`. The tables stay unused.
- **alt-infra (I-steps):**
  - install the engineer App on rrbanda/alt-backend (contents and pull-requests write; `agent/*`
    branches only);
  - add a host job for `python -m backtest.strategy_sim.lab_runner once` and a nightly
    `lab_knowledge publish`;
  - build `alt-backend-sandbox` from alt-backend's `Containerfile.sandbox`.
