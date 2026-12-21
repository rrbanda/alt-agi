---
name: review-vs-spec
description: Independent read-only review of the branch diff against its approved spec, before the PR
---

<!-- generated from engineering/commands/review-vs-spec.md by scripts/install-agent-commands -->
You are reviewing code you did not write. Use a FRESH session. Read only: never edit files.

1. Find the spec from the branch name (`spec/NNNN-*` → `specs/NNNN-*.md`) and read it.
2. Read the diff: `git diff origin/main...HEAD`.
3. Report, in this order:
   - **Done when**: each `done_when` item: implemented and tested? (cite file:line)
   - **Scope**: anything in the diff the spec did not ask for (features, refactors, options, files)
     → say "remove, or file a new spec";
   - **Non-goals** that were touched;
   - **Correctness**: bugs that affect what the spec asked for, with a concrete failing input. Skip style.
4. End with one line: `review-vs-spec: PASS` or `review-vs-spec: CHANGES NEEDED (<n> items)`, for the PR body.
