---
name: spec
description: Interview the owner and write a one-page spec (draft) before any feature code exists
---

<!-- generated from engineering/commands/spec.md by scripts/install-agent-commands -->
Write a spec for the feature I describe. Do NOT write or edit any code in this session.

1. Read `specs/TEMPLATE.md`, `specs/gate.json`, `AGENTS.md`, and the code this touches (read only).
2. Interview me with short multiple-choice questions until you can fill in the template:
   - the problem and its **evidence** (who is hurt, how often, which records show it — no evidence, recommend parking);
   - the success measure;
   - in scope and **non-goals**;
   - the declared `areas` (path globs: the smallest set that can work);
   - the `contracts` it may change (names from `specs/gate.json`);
   - the `done_when` tests (file::test names to be written).
3. Run `scripts/spec new "<title>"` and fill in the file. Keep it to one page, and leave `status: draft`.
4. Stop. Tell me to review it and approve with `scripts/spec approve NNNN` (my signed commit). The build
   starts in a FRESH session on branch `spec/NNNN-<slug>`.

Never set `status: approved` yourself. Never widen `areas` to make later work easier.
