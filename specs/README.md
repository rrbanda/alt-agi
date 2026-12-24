# Process before code (spec 0000)

No feature code is written before the owner approves a one-page spec, and nothing outside it is
built. This holds for every coding tool (Claude Code, Codex, OpenCode, Pi) and for people.
`scripts/scope_gate.py` enforces it in the git hooks, in CI (a required check with no bypass) and in
Claude Code before an edit.

## The flow

1. **`/triage`** decides the tier by rules (`specs/gate.json`):
   - **feature:** behaviour or any contract (API, MCP tools, schema, settings, skills, Hermes profile,
     contracts, deploy, dependencies, process).
   - **fix:** issue + failing regression test, ≤ 150 lines of code, no contract change.
   - **chore:** no behaviour or contract change, ≤ 300 lines.
   - **trivial:** docs, specs or tests only.
2. **Feature: `/spec`.** The agent interviews you and writes `specs/NNNN-slug.md` (`status: draft`).
3. **The owner approves in Mattermost.**
   - `@chief` posts an approval card in `#decisions`, and the owner reacts ✅ from their own account.
   - alt-infra's gated actuator verifies the reaction by account id, then makes the **signed**
     approval commit (`scripts/spec approve NNNN`) with its own key, which is listed in
     `specs/allowed_signers`.
   - This is portable: any Podman host, nothing tied to one machine. Coding agents never hold the
     owner's Mattermost login or the actuator's key.
4. **Build** in a fresh session on `spec/NNNN-slug` (or `fix/<issue>-slug`, `chore/slug`). The gate
   blocks:
   - files outside `areas` (tests, docs, specs, CHANGELOG and AGENTS.md are always allowed);
   - undeclared contracts;
   - a spec edited after approval;
   - missing `done_when` tests.

   Merging main into the branch (spec 0010): while the merge is in progress, the pre-commit check
   judges the change that pre-push and CI will judge once it is committed — the branch's own changes
   against main, including any edit made while resolving a conflict — not everything main brought in.
   That holds only when every merged commit is in `origin/main` as this clone last fetched it. If it
   is not (or `origin/main` is missing), the merge is judged against HEAD and the refusal says to run
   `git fetch origin main` and commit again. Merges of other branches, rebases and cherry-picks are
   judged against HEAD as before.
5. **`/review-vs-spec`** in a fresh, read-only session; its last line goes in the PR body.
6. Merge after the `scope-gate` check, then `scripts/spec ship NNNN`.

Out-of-scope ideas go to an issue (the parking lot), or the spec is amended and re-approved.

**Surface freeze (spec 0021):** until about 20 trading sessions are on record and one existing surface
has real use, a spec may not add an endpoint, MCP tool, skill or role. Fixes, measurement, deletions and
changes to existing surfaces are allowed.

## Setup (once per clone)

```sh
scripts/install-hooks                    # git hooks: the gate on commit and push
scripts/install-agent-commands --codex   # /triage /spec /review-vs-spec for Codex too
```

The approver key belongs to alt-infra's actuator, not to a person's machine. Its public key is the
first line of `specs/allowed_signers`, added once through the first-key rule. Every later change to
the signers file is a `process` contract and needs a signed, approved spec.
