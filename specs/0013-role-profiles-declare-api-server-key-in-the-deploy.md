---
id: "0013"
title: "Role profiles declare API_SERVER_KEY in the deploy contract"
status: approved
areas:
  - alt_agi/agent_tier/roles.py
  - scripts/gen_deploy_contract.py
  - contracts/deploy-contract.json
contracts:
  - contracts
done_when:
  - tests/unit/test_roles.py::test_every_role_profile_needs_the_gateway_api_key
  - tests/contract/test_deploy_contract.py::test_role_profiles_and_their_env_are_in_the_contract
non_goals:
  - per-profile API keys (hermes-cron-sync authenticates to every profile with one key)
  - any change to the rendered profiles' servers, tools, jobs or settings
  - "`sync_env` keeps listing only role-mode-specific env; `ALT_AGI_AGENT_API_KEY` stays under `env` (settings)"
---

# 0013 — Role profiles declare API_SERVER_KEY

## Problem and evidence
- alt-infra's first `hermes-cron-sync --roles` (2026-12-22, I1) got 401 from `/p/chief/api/jobs`: Hermes'
  per-profile API authenticates with that profile's own `API_SERVER_KEY`.
- `contracts/deploy-contract.json` → `hermes_roles.<role>.profile_env` (built by
  `agent_tier/roles.py::profile_envs`) doesn't list it, so the contract doesn't say what the gateway needs.
  alt-infra now provides it in every role `.env` (all one vault value, checked live).
- `hermes-cron-sync` (`ops/hermes_cron.py::gateway_client`) sends ONE bearer (`ALT_AGI_AGENT_API_KEY`) to
  every profile it syncs (the default, `altagi-public` and each role), so every one of those profiles'
  `API_SERVER_KEY` must hold that same value.

## Scope
- `profile_envs(role)` includes `API_SERVER_KEY` for every role.
- `roles.py::HEADER` and the `profile_envs` docstring say the list is the environment the deploy provides
  to the profile: the `${VAR}` placeholders in this file plus `API_SERVER_KEY`, which Hermes reads itself
  (its per-profile API key).
- `gen_deploy_contract.py`: the `hermes_roles` notes gain an `API_SERVER_KEY` entry: every profile
  hermes-cron-sync reaches (default, altagi-public, each role) must have `API_SERVER_KEY` = the value of
  `ALT_AGI_AGENT_API_KEY`, because the sync authenticates to all of them with that one key; a different
  value = 401 and no write. `contracts/deploy-contract.json` is regenerated.
- `docs/concepts/agent-office.md`: the same sentence where it lists what the deploy provides.

## Done when
- `test_every_role_profile_needs_the_gateway_api_key`: `API_SERVER_KEY` is in `profile_envs` of every role,
  and each exported `roles/<role>/config.yaml` header lists it (the existing analyst exact-set assertion in
  `tests/unit/test_roles.py` gains `API_SERVER_KEY`).
- `test_role_profiles_and_their_env_are_in_the_contract` (existing, extended): every role's contract
  `profile_env` contains `API_SERVER_KEY`, and `notes["API_SERVER_KEY"]` names `ALT_AGI_AGENT_API_KEY` and
  `hermes-cron-sync`.

## Risks and rollback
- Contract text only; alt-infra already provides the variable with the right value. Revert = the
  implementing commit(s).
