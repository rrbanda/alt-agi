---
title: Strategy Lab (design)
description: From an idea typed in Mattermost to a tested strategy. Agents research, give feedback and write the code; deterministic code tests and runs it; the owner approves every step.
---

# Strategy Lab (design, not built)

**Status:** design draft, 2026-12-23. Phase 1 is spec 0015. The other phases each get their own spec
when they are next.

## What it is

The owner types a strategy idea in plain English in Mattermost. The lab:

1. asks questions until the idea is precise;
2. researches it and says plainly what the evidence says, including "this already failed here" and
   "costs would eat it";
3. writes a strategy spec and a pre-registered test the owner approves;
4. has a coding agent implement the strategy against alt-backend's Strategy SDK;
5. backtests it in alt-backend, under the pre-registered rules, in a sandbox;
6. reports pass or fail with the numbers;
7. runs a passing strategy as a dry run (shadow), then on paper, beside the other strategies.

Nothing reaches the broker without passing every test and a human merge. Live trading stays
permanently disabled (alt-backend).

It extends what exists:
- the **experiment loop**: the agent proposes, deterministic code decides, the alt-backend runner pulls
  the work, a human merges;
- **Strategy Copilot**: NL intake, today limited to ORB parameters;
- the **engineer agent**: sandboxed codegen, PRs only;
- the **spec process**: owner ✅ in `#decisions`, signed approval;
- **alt-data**: pre-registration, trials, findings with `do_not_retry`.

## Why it is built this way

- **Profit is the point, and most ideas fail.** 12 daily-bar variants tested here so far have all
  failed (alt-data F-0001, F-0008, F-0009). The lab's value is honest, fast falsification and safe
  execution of the rare survivor, not producing strategies. So research and the test gate come first,
  and codegen comes last.
- **Generated code decides; it never acts.** A strategy implements only `decide()` against the SDK:
  pure, no I/O, no broker. Orders, stops, restarts, ledgers, the simulator and costs are written once
  by people and shared. A generated bug can make a bad decision, which the backtest catches, but it
  can't touch the account.
- **Skills are fixed; strategies are data.** A reviewed set of skills does the work, and each idea
  produces a *StrategySpec*, not new skills. Generated instructions are hard to review and are a
  prompt-injection surface. When an agent hits a capability gap, it proposes a new skill as a PR, as
  skill graduation already does.
- **Every attempt is counted.** Each trial adds to the global trial count used by the deflated Sharpe.
  The more ideas tested, the stricter the bar, so luck can't pass.
- **One owner per install** (workspace contract). Another person runs their own install. This also
  keeps the lab out of advising anyone else.

## Flow and who does what

| Step | Where | Who | Judgment? |
|---|---|---|---|
| 1. Idea in `#lab` (thread per idea) | alt-agi | owner → `@quant` (chat) | — |
| 2. Clarify: universe, cadence, entries/exits, risk, goal | alt-agi | `@quant`, skill `strategy-intake` | LLM |
| 3. Research: findings / do_not_retry, cost feasibility (turnover × calibrated cost), data availability, published evidence | alt-agi | `@analyst` (public principal), skill `strategy-research`; work handed over through records | LLM over records |
| 4. Feedback in the thread; loop 2–4 | alt-agi | `@quant` | LLM |
| 5. StrategySpec + draft pre-registration | alt-agi | skill `strategy-spec` → typed `StrategySpec` | LLM; validated |
| 6. Approval | alt-infra | card in `#decisions`, owner ✅ → actuator; pre-registration committed to alt-data **before** any code | owner |
| 7. Implement | alt-agi engineer → alt-backend PR | task `implement-strategy`, harness Pi or OpenCode, fixed skills; PR touches `strategies/<id>/**` only | LLM; checked |
| 8. Conformance | alt-backend CI | purity/import allowlist, no-look-ahead property test, determinism, spec test vectors | no |
| 9. Trial | alt-backend runner | claims the trial; sandbox container (no network, no secrets, read-only data); dev window → holdout only if dev passes | no |
| 10. Verdict + record | alt-agi + alt-data | pre-registered pass rule; trial.yaml / finding PR | no |
| 11. Report | alt-agi | `@quant` posts pass/fail and the numbers in plain words | — |
| 12. Merge → shadow → paper | alt-backend + alt-infra | human merge; the shared strategy host runs it | owner |

## Contracts (new)

- **`StrategySpec`:** alt-agi `contracts/strategy_spec.py`, mirrored by
  alt-backend `contracts/strategy-spec.schema.json`. Fields:
  - id, hypothesis, cadence (`daily` in v1);
  - universe rules, signals, entries, exits, sizing and risk;
  - costs, windows;
  - the pass rule, chosen from fixed templates that can't relax global minimums;
  - test vectors (example days with expected decisions) that the generated code must reproduce.
- **Lab knowledge catalog:** `PUT /v1/lab/knowledge`, published by the alt-backend runner, as it
  publishes the experiment catalog. It contains:
  - alt-data findings and `do_not_retry`;
  - datasets and their windows;
  - the calibrated cost model;
  - the SDK's building blocks;
  - the global trial count.
- **Strategy trial jobs:** `POST /v1/lab/trials/claim` and `/results`, the same claim/lease pattern as
  experiments.
- **Lab idea records:** `lab_ideas` with states:

  ```
  DRAFT → RESEARCHING ⇄ FEEDBACK → SPEC_READY → APPROVED → BUILDING → TESTING → PASSED | FAILED
                                                                          PASSED → SHADOW → PAPER
  ```

## Phases (each useful on its own)

| Phase | Delivers | Repos |
|---|---|---|
| P0 | **Strategy SDK** + shared daily simulator; swing and D2 ported, with D2 reproducing its backtest exactly | alt-backend (ADR-010) |
| P1 | **Ask and get honest feedback:** `#lab` + `@quant`, intake + research skills, knowledge catalog | alt-agi (spec 0015), alt-infra, alt-backend (catalog publish) |
| P2 | StrategySpec + pre-registration + approval card | alt-agi, alt-infra, alt-data |
| P3 | Codegen: engineer task `implement-strategy` on alt-backend; Pi vs OpenCode bake-off on 3 specs (conformance pass rate, review findings, cost) | alt-agi, alt-infra (App install, scope), alt-backend (conformance + path gate) |
| P4 | Sandboxed trial runner + automatic trial records | alt-backend, alt-data |
| P5 | Shared strategy host: N strategies on one paper account with virtual ledgers and symbol claims (Alpaca allows 3 paper accounts per login) | alt-backend, alt-infra |

## Harness

The engineer runner owns the workflow and every guard:
- the GitHub allowlist and the scope check;
- no push credentials for the agent;
- the isolated network.

The harness is only the executor behind an adapter: `pi.py` today, `opencode.py` as a candidate.
OpenCode has native `SKILL.md` skills, a headless `opencode run` / `serve`, and per-agent permissions,
and the spec commands already install for it. The choice is made by the P3 bake-off, not up front.

## Non-goals

- Live trading.
- Strategies for anyone but the install's owner.
- Intraday strategies before the daily SDK is proven.
- Porting ALT-ORB-01 (frozen, F-0007).
- Auto-merge.
- Generating skills per strategy.
