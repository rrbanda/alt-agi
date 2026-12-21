---
name: triage
description: Decide the tier of a change (trivial / fix / feature) by the repo's rules before any code is written
---

<!-- generated from engineering/commands/triage.md by scripts/install-agent-commands -->
Triage the change I describe (or the issue I name) BEFORE writing any code. Do not edit files.

1. Read `specs/gate.json` and `specs/README.md`.
2. Decide the tier by the rules, not by preference:
   - **feature**: it changes behaviour, or touches any contract in `specs/gate.json` (API, MCP tools,
     schema, settings, skills, Hermes profile, contracts, deploy, dependencies, process), or it needs
     more than the fix/chore line caps.
   - **fix**: a bug with an issue number, at most `fix_max_lines` lines of code, no contract change, and
     a failing regression test first.
   - **chore**: docs / tests / refactor with no behaviour or contract change, within `chore_max_lines`.
   - **trivial**: a one-sentence diff that changes no code path (docs, specs, tests only).
3. Check for an existing spec (`scripts/spec list`) or issue covering it.
4. Answer in five lines:
   - the tier and why;
   - the branch to use (`spec/NNNN-slug` | `fix/<issue>-slug` | `chore/slug`);
   - the next step: for a feature with no approved spec → run `/spec`; for a fix → write the failing test first;
   - out-of-scope ideas you noticed → list them as parking-lot issues; never fold them in.
