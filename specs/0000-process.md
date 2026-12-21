---
id: "0000"
title: "Process before code — spec-lite, the scope gate and the agent commands"
status: shipped
approval: bootstrap
areas:
  - specs/**
  - scripts/scope_gate.py
  - scripts/spec
  - scripts/install-hooks
  - scripts/install-agent-commands
  - .githooks/**
  - .github/workflows/build.yml
  - engineering/**
  - .claude/settings.json
  - .claude/skills/**
  - .opencode/**
  - .gitignore
contracts:
  - process
done_when:
  - tests/unit/test_scope_gate.py::test_feature_files_outside_declared_areas_are_blocked
  - tests/unit/test_scope_gate.py::test_undeclared_contract_change_is_blocked
  - tests/unit/test_scope_gate.py::test_unapproved_or_edited_spec_blocks_the_build
  - tests/unit/test_scope_gate.py::test_fix_and_chore_tiers_have_caps_and_no_contract_changes
  - tests/unit/test_scope_gate.py::test_code_on_an_unnamed_branch_is_blocked
  - tests/unit/test_scope_gate.py::test_tool_check_blocks_an_edit_outside_the_spec
  - tests/unit/test_agent_commands.py::test_installed_commands_match_their_source
  - tests/unit/test_scope_gate.py::test_the_root_of_trust_cannot_be_edited_around
non_goals:
  - an always-on product agent (spec 0001 discovery loop)
  - Hermes / Mattermost changes
---

# 0000 — Process before code

Approved by the owner in conversation on 2026-12-20 ("make the best decisions"). This is the only
bootstrap approval: every later spec is approved by a signed commit.

## Problem and evidence
- Coding agents (Claude Code, Codex, OpenCode, Pi) start from code, and scope grows inside a session.
- Nothing ties a change to an agreed problem.
- Admin merges skip CI.
- Research (spec 0001): rules that must hold belong in hooks and CI, not prompts. Specs must stay
  one page, or review fatigue sets in.

## Scope
- A one-page spec template.
- `scripts/scope_gate.py`, one stdlib script that runs as a git pre-commit and pre-push hook, a CI
  required check, and a Claude Code PreToolUse hook.
- `scripts/spec` to create, approve (signed), ship and park specs.
- `/triage`, `/spec`, `/review-vs-spec`, written once and installed for Claude Code, Codex and OpenCode.
- The `AGENTS.md` process section.

## Done when
- Out-of-area files, undeclared contract changes, and unapproved or edited specs block a feature build.
- fix and chore have caps and no contract changes.
- Code on an unnamed branch is blocked.
- Claude Code edits outside the spec are refused.
- The installed commands match their source.

## Risks and rollback
A false block shows the exact next step. Revert = remove the hooks path, the CI job and the ruleset.

## Root of trust (closed before the first key)
- **CI runs the base branch's gate, config and signers,** never the PR's.
- **The process files are code** and a `process` contract: `specs/gate.json`,
  `specs/allowed_signers`, this spec, the gate, the hooks, the workflows and the Claude settings.
- **This bootstrap holds only for this file's exact content** (pinned by hash); any edit ends it.
- **The first signing key** may be added alone, once, while the signers file is empty.
