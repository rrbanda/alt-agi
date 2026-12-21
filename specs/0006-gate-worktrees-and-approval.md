---
id: "0006"
title: "Process fix: the hook judges each file by its own checkout and refuses edits before approval"
status: approved
areas:
  - scripts/scope_gate.py
  - .claude/settings.json
contracts:
  - process
done_when:
  - tests/unit/test_scope_gate.py::test_tool_check_judges_a_worktree_file_by_its_own_branch
  - tests/unit/test_scope_gate.py::test_tool_check_refuses_feature_code_before_approval
  - tests/unit/test_scope_gate.py::test_an_approval_only_branch_can_be_pushed
non_goals:
  - changing tiers, areas or contracts rules
---

# 0006 — Gate: worktrees and approval in the editor hook

## Problem and evidence
Found on 2026-12-20 when the four lane agents were started:
- The Claude Code hook judges every edit against the main checkout's branch, so any edit inside a
  git worktree is refused, and parallel agents can't work.
- The hook checks areas but not approval, so feature code can be written before the spec is approved;
  only the commit is refused.
- An approval-only branch can't be pushed, because `done_when` tests are required even when no code
  changed.
- Deny rules for reaching into Mattermost and the actuator were deferred until a signed spec existed.

## Scope
- `tool_check` resolves the file's own checkout (`git -C <dir> rev-parse --show-toplevel`, that
  checkout's branch and specs).
- It refuses feature-code edits while the spec's approval doesn't hold.
- `done_when` is required only once code paths changed.
- `.claude/settings.json` deny rules: no `podman exec` into the Mattermost, actuator or vault
  containers, and no reading the vault.

## Risks and rollback
A false refusal shows the next step. Revert = this spec's commit.
