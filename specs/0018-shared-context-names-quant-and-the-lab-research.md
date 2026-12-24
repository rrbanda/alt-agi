---
id: "0018"
title: "Shared context names @quant and the lab research"
status: approved
areas:
  - skills/altagi-context/SKILL.md
contracts:
  - skills
done_when:
  - tests/unit/test_roles.py::test_shared_context_and_personas_name_every_role
non_goals:
  - any other skill or role change (spec 0017 owns the Strategy Lab)
---

# 0018 — Shared context names @quant and the lab research

## Problem and evidence
Spec 0017 adds the `@quant` role (#lab). Every agent reads `skills/altagi-context` for the office: who
works where and who owns what. `tests/unit/test_roles.py::test_shared_context_and_personas_name_every_role`
requires every role to be named there. 0017's areas leave out that file, so its build can't pass that
test; this spec is the missing line.

## Scope
Two edits to the office table in `skills/altagi-context/SKILL.md`, nothing else:
- a `@quant` row: `#lab`, the Strategy Lab (intake, specs the owner approves, trial reports; never trades);
- the `@analyst` row gains "Strategy Lab research".

Built on top of 0017 (its branch is merged first).

## Done when
- The shared context names every role, `@quant` included.

## Risks and rollback
- Text only. Rollback: remove the row.
