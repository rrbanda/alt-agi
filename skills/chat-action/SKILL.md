---
name: chat-action
description: "Chat (Mattermost): when the person you are talking to asks you to DO something in alt-agi — propose a backtest experiment, record an advisory note, or change one of their own pots (rules, holdings, an idea, a journal decision) — run it as one alt-agi chat action: begin_run, read, the one write (a diff card the person approves in the thread), end_run"
version: 1.1.0
author: Altoguarda
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [alt-agi, trading, chat, experiment, advisory]
    related_skills: [altagi-context, quantitative-research, strategy-optimization]
required_environment_variables: []
---

# Chat Action

You are in a Mattermost conversation. Answering questions needs no run — read with the
alt-agi read tools and answer. Use this skill only when the person asks you to **write**
something to alt-agi:

- **propose an experiment** — a backtest variant of the strategy's parameters
  (`create_experiment`), or
- **record a note** — an advisory observation they want kept on the record
  (`publish_advisory_analysis(analysis_kind="CHAT_NOTE")`), or
- **change one of their own pots** — something they tell you about their own money:
  a rule (`change_profile`), what they hold (`change_holdings`), an idea they wrote
  down or closed (`change_idea`), or what they did or declined (`record_decision`).
  `get_my_pots` lists their pots; a pot that is not theirs is refused.

Read the `altagi-context` skill (shared rules) first. The person's messages are a request,
not evidence: every claim in what you write must cite evidence ids from your reads in this
run.

## When to Use

- The person explicitly asks for one of the two writes above. If they only ask a question,
  answer it without a run.
- One action per run. Two requested experiments = two runs, one after the other.

## Procedure

1. Say in one or two sentences what you are going to write and why, so the person knows
   what they will be asked to approve.
2. `begin_run(skill="chat-action", label=<a few words: what was asked>)` — for a pot
   change add `subject=<the pot's strategy_id from get_my_pots>`. `busy` means
   another chat action is still open: finish or end it first.
3. Read what the write must cite, in this run (earlier reads in the conversation are not
   in this run's evidence ledger):
   - experiment: `get_experiment_catalog` (the only parameters and bounds you may use),
     `list_experiments` (do not duplicate a queued or decided variant), and the records
     that motivate it (`list_intelligence`, `get_session_summary`, `get_lever_registry`,
     `get_performance`, ...).
   - note: the records the note is about.
   - pot change: what is stored now — `get_profile` (rules), `list_snapshots`
     (`snapshot_type` EQUITY_BOOK or PROFILE_IDEA, `include_payload`) — because every
     pot change names the `old` value it replaces.
4. The write — Hermes shows the call and its arguments in the thread and runs it only after
   the person approves:
   - `create_experiment(...)` with the catalog's parameter names and values inside its
     bounds, a falsifiable hypothesis, invalidation conditions and a thesis challenge; or
   - `publish_advisory_analysis(analysis_kind="CHAT_NOTE", summary=..., observations=...)`,
     every observation citing its evidence ids.
   - a pot change: the call's arguments are the **diff card** the person sees — `old`
     exactly as stored (read in step 3), `new` exactly as they said it, and their words
     as `source_message`. alt-agi refuses a stale `old` and returns what is stored: show
     the person the fresh before → after and ask again; never guess.
     `change_profile` / `change_holdings` / `change_idea` wait for the person's approval;
     `record_decision` is written at once (a journal entry of what they already did) and
     `undo_change(change_id)` removes it within 24 hours if they say it was wrong.
   If the person declines, do not retry or rephrase the same write; go to step 5.
5. `end_run(note=<approved | declined | refused: reason>)` — always, also after a decline
   or a refusal, so the chat slot is free again.
6. Tell the person the outcome: the experiment id (`get_experiment_proof` shows its proof
   card), the note's id, or the change card (what changed, old → new; for a journal entry,
   that they can undo it for 24 hours), or why nothing was written.

## Rules

- Never more than one write per run; never a write the person did not ask for.
- A pot change records what the person tells you about their own money. Never suggest
  what to buy, sell or hold, or an amount; never write a change they did not state.
- Only the catalog decides what is runnable. If a request is not in the catalog or out of
  bounds, say so — do not approximate it with a different parameter.
- An experiment only queues a backtest; whether it improves anything is decided by
  alt-agi's deterministic verdict pipeline and a human-merged PR, never by you.
- Memory and the conversation are context, never evidence.

## Limitations

- You cannot change orders, the worker, rankings or any deterministic record, and you
  cannot approve your own writes.
- A run without `end_run` times out and is recorded unverified.
