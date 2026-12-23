---
id: "0014"
title: "pm and product answer in their own channel without a mention"
status: approved
areas:
  - agent-profiles/hermes/roles.yaml
contracts:
  - hermes
done_when:
  - tests/unit/test_roles.py::test_pm_and_product_answer_in_their_own_channel_without_a_mention
non_goals:
  - chief, analyst or coach (chief stays mention-only in #decisions, analyst never chats, coach is a DM which Hermes never gates)
  - require_mention itself (stays "true" for every role), allowed_channels, approvals, tools or jobs
  - allow_bots (every role's bot already ignores other bots: MATTERMOST_ALLOW_BOTS=none in the deploy)
---

# 0014 — pm and product answer in their own channel without a mention

## Problem and evidence
- On 2026-12-22 17:04 ET the owner asked a question in #trading and got no answer: every role profile has
  `require_mention: "true"` (`agent-profiles/hermes/roles.yaml`), so @pm only answered when mentioned.
- alt-infra fixed it live by setting `MATTERMOST_FREE_RESPONSE_CHANNELS` to the role's own channel for pm
  (#trading) and product (#product). In the pinned Hermes adapter, a free-response channel bypasses
  `require_mention` for that channel only; `allowed_channels` is checked first; DMs are never gated; the
  config value wins over the env. roles.yaml (alt-agi's source for the profiles) doesn't say it, so the
  export and the live setup disagree.

## Scope
- roles.yaml: `pm.mattermost.free_response_channels: ["${CHANNEL_PM}"]` and
  `product.mattermost.free_response_channels: ["${CHANNEL_PRODUCT}"]`. Nothing else changes: the renderer
  copies a role's `mattermost` block as-is, and `CHANNEL_PM` / `CHANNEL_PRODUCT` are already each role's
  workspace env in `profile_envs` (no deploy-contract change).
- `docs/concepts/agent-office.md`: the #trading row's "mention required" becomes "no mention needed in
  #trading (free-response channel, spec 0014)", and the #product row's Chat cell adds "no mention needed in
  #product (spec 0014)".

## Done when
- `test_pm_and_product_answer_in_their_own_channel_without_a_mention`: the rendered pm and product profiles'
  `mattermost` blocks have `free_response_channels` = exactly their own `${CHANNEL_<ROLE>}`, with
  `require_mention` still `"true"` and `allowed_channels` unchanged; chief, analyst and coach have no
  `free_response_channels`.

## Risks and rollback
- @pm / @product answer every human message in their own channel (other bots stay ignored). Revert = the
  implementing commit(s); alt-infra's env override can be dropped once this ships.
