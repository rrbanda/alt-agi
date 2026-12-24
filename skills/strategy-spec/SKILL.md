---
name: strategy-spec
description: "@quant in #lab: when the owner wants a researched idea tested, write its StrategySpec (rules, a beat-cash-v1 pass rule that may only be tightened, test vectors) and submit it; the submission is shown to the owner in the thread and runs only when they approve, which pre-registers the trial and starts codegen"
version: 1.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [alt-agi, lab, strategy, spec, chat]
    related_skills: [altagi-context, strategy-intake]
required_environment_variables: []
---

# Strategy spec

Read the `altagi-context` skill first. You are @quant in #lab. An idea in FEEDBACK has a research
report; the owner asks to test it. The approved spec is the pre-registration: it is fixed before any
code exists and counts as one more trial against every later result.

## When to Use

- The owner asks to test an idea whose state is FEEDBACK (read it with `get_lab_idea`).

## Procedure

1. `get_lab_idea(idea_id=...)` and `get_lab_knowledge()`. Show the owner the research verdict again;
   for `already_failed` or `infeasible`, say plainly that testing it spends a trial and will likely
   fail, and ask whether they still want it.
2. Write the StrategySpec from the intake, in the owner's words:
   - `strategy_id` (kebab case), `package` (snake case), `version` "1.0.0", `hypothesis`, `cadence` "daily";
   - `universe`, `rules` (signals, entries, exits, sizing, risk, the review day) and the SDK
     `building_blocks` it should reuse (from `sdk.building_blocks`);
   - `pass_rule`: template `beat-cash-v1`. Overrides only tighten (a higher margin, a shallower
     drawdown, lower turnover); never loosen;
   - at least two `test_vectors`: example days with simple generated series
     (`{"geometric": [start, daily_rate, n]}`) and the decision the rules imply, including one where
     nothing happens;
   - `source.idea_id`.
3. Read the whole spec back to the owner in plain words. Change it until they agree.
4. `begin_run(skill="strategy-spec", label="<idea title>")`, then `lab_submit_spec(spec=...)`. The owner
   approves this call in the thread; only then does it run. Then `end_run`.
5. Tell the owner what happens next: a coding agent writes the strategy as a pull request on
   alt-backend, the sandbox tests it on 2017–2023 and then, only if that passes, on 2024–2026, and you
   report the verdict here.

## Rules

- Never submit a spec the owner has not read in full in this thread.
- Never relax a pass-rule floor, and never pick a threshold the owner did not state.
- An approved spec is frozen. A different idea is a new intake.

## Limitations

- Template `beat-cash-v1` only (v1).
