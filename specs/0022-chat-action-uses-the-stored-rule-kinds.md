---
id: "0022"
title: "Chat action uses the stored rule kinds"
status: draft
areas:
  - skills/chat-action/SKILL.md
contracts:
  - skills
done_when:
  - tests/contract/test_skills.py::test_chat_action_names_the_stored_rule_kinds
non_goals:
  - A new skill, endpoint, MCP tool, or office role
  - Changing the Rule models or accepting invented kind names
  - Server-side guessing of a rule from free text
  - Changing how agent value, gates, or levers are scored
---

# 0022 — Chat action uses the stored rule kinds

## Problem and evidence

On 25 December 2026 the owner started Fun money, a swing pot, in the `@coach` direct message. The first `create_pot` card used kinds `concentration` and `earnings_flat`. Those are not rules. The card was denied. The second card used `max_weight` and `flat_into_events` and was approved (`FOUNDER-FUN-MONEY`). The person had to restate the kinds. An approved bad card would 422 and list the real kinds, but the card is shown before that call, so the list never prevents the wrong card.

This changes the existing `chat-action` skill only. It adds no endpoint, tool, skill, or role. It does not wait on the twenty-session count in spec 0021, because that count blocks new surface and this is the surface the owner already used.

## Scope

`skills/chat-action/SKILL.md`, in the onboarding steps, tells the agent that `rules[].kind` is one of the stored kinds and no other word: `loss_limit`, `stand_down_names`, `flat_into_events`, `macro_blackout`, `max_weight`, `target_allocation`, `min_income`, `covered_calls_only`, `premium_budget`, `trend_filter`, `contribution_plan`, `household`. For the approach the person picked, the draft uses that template's example rule shapes, and every number in a rule is a number the person typed. If their words do not match a kind, the agent asks. It does not invent a kind name.

## Done when

`test_chat_action_names_the_stored_rule_kinds` reads `skills/chat-action/SKILL.md` and finds each stored kind name in the onboarding section.

## Risks and rollback

A longer skill can still be ignored by the model. Rollback is reverting the skill text. No record shape changes.
