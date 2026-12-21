---
id: "0010"
title: "Scope gate: merges of main into a work branch"
status: approved
areas:
  - scripts/scope_gate.py
contracts:
  - process
done_when:
  - tests/unit/test_scope_gate.py::test_a_merge_of_main_is_judged_like_the_push
  - tests/unit/test_scope_gate.py::test_a_merge_still_refuses_the_branchs_own_out_of_area_edits
  - tests/unit/test_scope_gate.py::test_a_merge_of_another_branch_is_judged_against_head
  - tests/unit/test_scope_gate.py::test_a_merge_past_a_stale_origin_main_refuses_and_says_fetch
  - tests/unit/test_scope_gate.py::test_without_origin_main_a_merge_is_judged_against_head
  - tests/unit/test_scope_gate.py::test_a_forged_or_unusable_merge_head_hides_nothing
  - tests/unit/test_scope_gate.py::test_a_merge_keeps_the_branchs_approved_spec_valid
  - tests/unit/test_scope_gate.py::test_an_ordinary_commit_is_judged_against_head
non_goals:
  - changing any tier, area, contract, line-cap, done_when or approval rule
  - the pre-push hook, the CI scope-gate check or the Claude Code PreToolUse check (all unchanged; `range_change` unchanged)
  - a pre-merge-commit hook (a merge without conflicts runs no commit hook today; pre-push / CI judge it)
  - rebase, cherry-pick, revert and `git merge --squash` (CHERRY_PICK_HEAD, REVERT_HEAD, rebase-merge, SQUASH_MSG; no MERGE_HEAD) — still judged against HEAD
  - judging a merge of a branch other than main any differently from today (it stays judged against HEAD)
  - fetching origin/main in the pre-commit hook (it uses the local ref; .githooks unchanged)
  - making the local pre-commit hook a security boundary (local refs and files are the committer's own; pre-push fetches and the required CI check judge against the real main)
---

# 0010 — Scope gate: merges of main into a work branch

Issue #124.

## Problem and evidence
- A merge of `origin/main` into a `spec/`, `fix/` or `chore/` branch that hits a conflict ends in
  `git commit`, which runs the pre-commit hook: `scripts/scope_gate.py --staged`.
- `--staged` judges `git diff --cached --numstat` (`staged_change`), i.e. the staged tree against
  HEAD. For a merge commit that diff holds everything main brought in, so main's files count as
  out-of-area edits (or as contract changes / extra lines on a fix or chore branch). The merge is refused.
- `--range origin/main` (pre-push and CI, `range_change`) judges the same tree once committed against
  `merge-base(origin/main, HEAD)` and passes. The two checks disagree on one change.
- Seen 2026-12-21 merging main into spec/0002 (CHANGELOG), spec/0005 (AGENTS.md, CHANGELOG) and
  spec/0003 (AGENTS.md, configuration.md). The workaround each time was to commit the conflicting
  lines on the branch first, so the merge resolved without a conflict (never `--no-verify`).

## Scope
One change in `scripts/scope_gate.py`: when a merge **of main** is in progress, `--staged` judges the
change set that `--range origin/main` will judge after the commit. Anything else is judged as today.

**Merge mode** applies only when all of these hold; otherwise `--staged` is today's diff against HEAD
(fail closed):
- the file at `git rev-parse --path-format=absolute --git-path MERGE_HEAD` (run in `ROOT`, so the
  path never depends on the process's working directory; per worktree, so worktrees work) exists and
  holds one or more ids (octopus), each of which resolves to a commit
  (`git rev-parse --verify --quiet <id>^{commit}`);
- `refs/remotes/origin/main` resolves. The full ref name is used, so a local branch or tag named
  `origin/main` is never taken for it;
- every MERGE_HEAD commit is an ancestor of (or equal to) `refs/remotes/origin/main`
  (`git merge-base --is-ancestor`) — i.e. the merge brings in only commits main already holds, as
  this clone last fetched it.

**In merge mode:**
- The base is `git merge-base refs/remotes/origin/main HEAD <every MERGE_HEAD id>`: the merge base of
  main and the hypothetical merge commit, which is what `range_change` computes once the merge is
  committed. An empty result (e.g. unrelated histories) falls back to the diff against HEAD.
- The judged change is `git diff --cached --numstat <base>`, parsed by the existing `_numstat`.
  When merging main's tip the base is that tip, so only the branch's own changes remain, including
  any edit made while resolving the conflict (a resolution that differs from main's version, or that
  reverts main's change, is in the set).

**Approval input.** `main()` passes `approval_problem` the files staged **against HEAD** (today's
`git diff --cached` set), never the merge-mode judged set. On a spec branch the signed approval commit
lives on the branch, so the spec differs from main and is in the judged set; passing that set would
refuse every merge as `the spec has uncommitted edits`. A merge that brings in a change to this
branch's own spec is still refused that way, as today (the spec is staged against HEAD).

**Refusal message.** When a merge is in progress but merge mode does not apply (no
`refs/remotes/origin/main`, or a MERGE_HEAD commit is not in it) and the commit is refused, the message
adds one line: the merge is judged against HEAD because <origin/main is missing | `<short id>` is not
in origin/main as this clone last fetched it (`<short sha>`)>; if you merged main, run
`git fetch origin main` and commit again. (After the fetch the in-progress merge is in origin/main,
so the same commit passes without redoing the merge.) An empty MERGE_HEAD, or one holding an id that
is not a commit, is judged against HEAD with no added line (it is no merge the fetch could fix).

Unchanged: an ordinary commit (no MERGE_HEAD); `range_change`; everything `evaluate` checks (tiers,
areas, contracts, line caps, approval).

## Done when
Every test uses real temporary git repos (like `test_tool_check_judges_a_worktree_file_by_its_own_branch`).
`refs/remotes/origin/main` is set with `git update-ref`. `gate.ROOT` / `CONFIG` are pointed at the
temporary repo.
- `test_a_merge_of_main_is_judged_like_the_push`:
  - setup: a `spec/0042-x` branch edits an in-area file and `CHANGELOG.md`; main edits `CHANGELOG.md`
    (a conflict) and an out-of-area `alt_agi/main.py`;
  - after `git merge origin/main` and the conflict resolved and staged, `staged_change()` lists only
    `CHANGELOG.md` and the in-area file;
  - `evaluate` with that change and an approved spec returns no problem;
  - after the commit, `range_change("origin/main")` returns the same files and line counts;
  - an octopus merge of two main commits behaves the same: main holds a merge commit, its two parents
    (neither an ancestor of the other, no conflict) are merged with `git merge --no-commit`, and the
    staged set is again only the branch's own changes;
  - the same merge on a `fix/7-x` branch counts only the fix's own lines.
- `test_a_merge_still_refuses_the_branchs_own_out_of_area_edits`: during the conflict resolution an
  out-of-area file is edited to differ from main's version, and another one has main's change reverted;
  both are in the set and refused, `outside spec 0042's areas`. An undeclared contract file edited
  then is refused too.
- `test_a_merge_of_another_branch_is_judged_against_head`: merging a non-main branch (not in
  origin/main) that changed an out-of-area file → the set is the diff against HEAD (that file
  included, refused). An octopus merge of main plus that branch (`git merge --no-commit`, no
  conflict) is judged against HEAD too.
- `test_a_merge_past_a_stale_origin_main_refuses_and_says_fetch`: main has a commit newer than the
  local `refs/remotes/origin/main`; merging it (by id) → judged against HEAD, `main(["--staged"])`
  exits 1 and stderr names `git fetch origin main`. After `update-ref` to the newer commit (the fetch),
  the same staged merge is judged in merge mode and passes.
- `test_without_origin_main_a_merge_is_judged_against_head`: no `refs/remotes/origin/main` → the set is
  the diff against HEAD (today's behaviour, main's files included) and the refusal names the fetch.
  A local tag and a local branch named `origin/main` pointing at main's tip do not change that.
  Unrelated histories: an orphan branch merging main (`--allow-unrelated-histories`, origin/main set)
  has an empty merge base → the set is the diff against HEAD.
- `test_a_forged_or_unusable_merge_head_hides_nothing`:
  - MERGE_HEAD written by hand (no merge) holding origin/main's tip, with an ordinary staged
    out-of-area edit → still in the set and refused;
  - MERGE_HEAD holding a non-commit id, or empty, with a staged out-of-area edit → judged against
    HEAD: `main(["--staged"])` exits 1, the out-of-area file is refused and stderr has no fetch hint
    (no `git fetch origin main`).
- `test_a_merge_keeps_the_branchs_approved_spec_valid`: the branch's own commit changed
  `specs/0042-x.md` (as the approval commit does); during a merge of main, `staged_change()` lists the
  spec, yet `main(["--staged"])` does not report `the spec has uncommitted edits` (it reports only the
  test repo's missing signature). A merge that brings in main's change to that spec still reports it.
- `test_an_ordinary_commit_is_judged_against_head`: with no merge in progress, `staged_change()`
  equals `git diff --cached --numstat`, even when the branch is behind main.

## Risks and rollback
- **Stale local origin/main** (the pre-commit hook does not fetch): merging a main commit the local ref
  does not hold falls back to the diff against HEAD, so main's files are judged and the commit is
  refused, with the message to fetch. Fail-safe: a false refusal, never a pass the push would refuse.
- **Local refs are not trusted for security.** A committer can forge `refs/remotes/origin/main` or
  MERGE_HEAD locally (as they can edit any local file). Nothing is gained: merge mode only ever
  compares the staged tree with a commit main holds, so every difference from main stays in the set,
  and pre-push (which fetches) and the required CI check judge the pushed commits against the real main.
- **Criss-cross histories:** `git merge-base` picks one best base, as `range_change` does; if the two
  ever differ, the pre-push / CI result stands.
- On a fix or chore branch the merge commit is judged on the branch's whole change against main, as
  pre-push already judges it. It is never judged on less than pre-push judges.
- Revert = this spec's commit: merges are judged against HEAD again.
