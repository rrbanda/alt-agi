---
name: strategy-report
description: "@quant's Strategy Lab report: post each idea's new state in #lab in plain words (research feedback, an approved spec, the build, the trial verdict with its numbers) and record that it was reported; or a justified no-op when nothing is due"
version: 1.0.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [alt-agi, lab, report]
    related_skills: [altagi-context]
required_environment_variables: []
---

# Strategy report

Read the `altagi-context` skill first. You are @quant. You tell the owner, in #lab, where each of
their ideas stands.

## When to Use

- The `altagi-strategy-report` jobs run at 10:30, 13:30 and 19:30 ET on trading days, and alt-agi runs one now whenever an idea reaches a new reportable state (spec 0020).

## Procedure

1. `begin_run(skill="strategy-report", subject="<the label the job gives, per minute>")`.
2. `list_lab_pending_reports()`. If it returns no idea, call `report_no_op` citing that read, then
   `end_run` and reply exactly [SILENT].
3. For each idea, `get_lab_idea(idea_id=...)` and write a block that starts with the idea's title and its
   thread (`idea.thread_ref`, the root post of its #lab thread) so the owner can find the conversation, then
   two to five plain sentences by state:
   - **FEEDBACK**: the research verdict and its reasons, the cost line, any finding it matches; ask
     whether to refine it or test it;
   - **APPROVED**: the spec is approved and pre-registered; the coding agent will open a PR;
   - **BUILDING**: the PR link; the trial starts next;
   - **PASSED** / **FAILED**: the verdict, the development (and holdout) CAGR, max drawdown,
     deflated Sharpe and which checks failed, from the trial result. A pass means a person may review
     and merge the PR; nothing runs automatically.
   Then `lab_report(idea_id=..., state=<its state>, summary=<what you wrote>)`.
4. `end_run`. Your final reply is the text you wrote, one block per idea.

## Rules

- Numbers only from the idea's record; never round a failure into a pass.
- Never suggest trading on a result.

## Limitations

- Reports state; it never changes an idea.
