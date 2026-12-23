---
id: "0016"
title: "Strategy Lab P2-P4: approved spec to tested strategy"
status: approved
areas:
  - alt_agi/contracts/lab.py
  - alt_agi/contracts/strategy_spec.py
  - alt_agi/services/lab.py
  - alt_agi/services/lab_trials.py
  - alt_agi/api/lab.py
  - alt_agi/api/auth.py
  - alt_agi/main.py
  - alt_agi/mcp_server/read_tools.py
  - alt_agi/mcp_server/write_tools.py
  - alt_agi/storage/migrations/m0026_lab_specs_trials.py
  - alt_agi/agent_tier/catalog.py
  - alt_agi/agent_tier/skill_outputs.py
  - alt_agi/engineer/tasks.py
  - alt_agi/engineer/config.py
  - alt_agi/engineer/github.py
  - engineer/prompts/implement-strategy.md
  - engineer/schedule.toml
  - skills/strategy-spec/SKILL.md
  - skills/strategy-report/SKILL.md
  - agent-profiles/hermes/roles.yaml
  - scripts/gen_deploy_contract.py
  - scripts/gen_engineer_contract.py
  - contracts/deploy-contract.json
  - contracts/engineer-deploy-contract.json
contracts:
  - api
  - mcp
  - schema
  - skills
  - hermes
  - contracts
done_when:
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
  - a second harness (OpenCode); the P3 bake-off is a later spec, behind the same task
  - intraday, shorting, options (alt-backend ADR-010 v1 limits)
  - relaxing any pass-rule floor
---

# 0016 — Strategy Lab P2–P4: approved spec to tested strategy

Design: `docs/concepts/strategy-lab.md`. Depends on 0015 (`#lab`, `@quant`, research, knowledge
catalog). Execution side: alt-backend ADR-010, already built there (alt-backend PR #106:
conformance kit, agent PR gate, pre-registered trial runner, sandbox, `contracts/strategy-spec.schema.json`).

## Problem and evidence
After 0015 the owner gets honest feedback, but a promising idea still needs a person to write
the spec, the code, the pre-registration and the backtest by hand. ALT-SWING-01 took a day of
that (alt-data F-0009). The execution side now exists and is verified end to end on an example
candidate (alt-backend #106). Nothing connects an approved idea to it.

## Scope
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

## Done when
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
