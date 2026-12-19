# Agent learning — the agent reflects, alt-agi governs

The agent tier gets better at its own job over time: when one of its tool calls fails, it
can turn the cause into a short procedural rule, and later runs receive that rule as a
hint. alt-agi decides what may become a rule, who sees it, and when it is withdrawn.

## What "the agent learns" means in Hermes

Hermes (the agent harness, v1.0.5) ships a learning loop built for a personal assistant
with one trusted user:

| Hermes mechanism | What it does |
|---|---|
| `MEMORY.md` / `USER.md` | Agent-curated notes and a user profile (≈2,200 / 1,375 characters), injected as a frozen snapshot into every new session's system prompt |
| Background review | After a turn, a forked agent replays the conversation and asks "should a memory or skill be saved?" (`memory.nudge_interval` user turns, `skills.creation_nudge_interval` tool iterations) |
| Agent-authored skills | `skill_manage` creates and patches skills — procedural memory, loaded when relevant |
| Curator | Lifecycle for agent-created skills: active → stale → archived |
| Session search | FTS5 recall over past sessions |
| `write_approval` | Stages memory / skill writes for `/memory` or `/skills` approval |

## Why alt-agi does not switch it on as-is

Read against the v1.0.5 code, each mechanism conflicts with an alt-agi invariant:

- **The review fork inherits the run's toolsets.** To let it write memory, the run itself
  would get the memory tool — a run could persist text right after reading untrusted news,
  filings or a copilot request.
- **One memory file per profile.** Every run shares it, so notes written after reading paper
  data would reach the public-scope runs whose defects are filed as public GitHub issues.
- **Approval is interactive only.** The Hermes API server has no endpoint for staged writes.
- **No provenance.** alt-agi could not record what a run's prompt contained.
- **Self-edited instructions.** A live run already edited its own SKILL.md through
  `skill_manage` (the reason the `skills` toolset is disabled).

Two Hermes features look like they could close these gaps; checked against the docs and the
v1.0.5 code, neither does:

- `auxiliary.background_review.extra_tools` can whitelist a proposal tool such as
  `propose_lesson` for the review fork (the docs recommend "tools that stage proposals"). But a
  review is only spawned when a memory review is due (built-in memory on) or a skill review is
  due (`skill_manage` among the agent's tools — `agent/review_signals.py`). With both off it
  never fires, and turning either on brings back the problems above.
- Separate profiles have separate memory files, which would split public from account runs.
  But approval would still be interactive only, and provenance would still be missing.

Hermes publishes no evaluation of whether learned content helps (its `evals/evo_skills`
benchmark measures skill lookup speed), so the evaluation step below is alt-agi's own.

So `memory`, `session_search` and `skills` stay disabled in the profile, and alt-agi keeps
the useful part of the loop — reflection after a mistake, a bounded rule budget, a frozen
snapshot per run, rule-plus-why lessons, an audit ledger and a lifecycle — under its own rules.

## The loop

```
tool call fails ──▶ alt-agi records tf_<run>_<n>      (deterministic, every failed MCP call)
        │                 error text starts with [failure_id: tf_…]
        ▼
run publishes its main output, then propose_lesson(text, failure_ids)     (the agent)
        │
        ▼
gate ── accept / refuse with a reason code                     (deterministic)
        │
        ▼
later runs: <alt_agi_lessons> block after the reviewed skill   (scope-filtered, digest recorded)
        │
        ▼
evaluation after N deliveries ── effective (kept) | no_improvement (retired)
```

### 1. Signal

Every MCP tool call of an active agent run that ends in an error — argument validation, an
alt-agi refusal, an HTTP error behind the tool — is stored in `agent_tool_failures` with the
tool, the message (truncated), an args digest and an `error_class`: the message with ids,
quoted values, numbers and record ids in paths removed, so the same mistake with different
inputs has the same signature (`kind=sec-filings takes exactly one symbol`,
`validation: checks.N.check: string_too_long`, `http404 GET /v1/intelligence/{id}: …`).
Failure ids are not evidence: they cannot be cited in any record.

### 2. Reflection

After its main output (so a lesson never costs the run its result), a run may call
`propose_lesson` with one rule per distinct cause, citing the failure ids of that cause.

### 3. Gate

| Rule | Refusal code |
|---|---|
| Lessons enabled (`ALT_AGI_AGENT_LESSONS_ENABLED`) | `LESSONS_DISABLED` |
| Not a copilot run (strategy / operator copilot handle untrusted user text) | `LESSON_FORBIDDEN` |
| Cites 1–5 failures of **this** run, one tool and one error class, not `propose_lesson` / `report_no_op` | `LESSON_CITATIONS` |
| One line, 24–280 characters, ≥ 4 words, plain text (printable ASCII + typographic marks — no invisible, bidi or look-alike characters, as Hermes scans its own memory entries); no digits, tickers or ids (the leak-guard tokenizer), no links, e-mail, markup or backticks; no instruction-override wording; no write tool named other than the failing one | `LESSON_TEXT` |
| No active lesson with the same text or failure signature | `LESSON_DUPLICATE` |
| ≤ `AGENT_LESSONS_MAX_PER_RUN` per run | `LESSON_RUN_LIMIT` |
| ≤ `AGENT_LESSONS_MAX_ACTIVE` active, ≤ 2 per tool | `LESSON_CAPACITY` |

### 4. Scope

A lesson is `public` when the proposing run had seen no non-public data at that moment (the
same `run_exposure` the escalation redaction uses), else `account`.

Scope does not limit who receives a lesson — lesson text carries no data, so a restriction
there would only stop a pipeline audit (which reads paper snapshots) from learning from its own
mistakes. Scope instead protects public outputs: **a run that receives an account-scope lesson
counts as having seen non-public data**. Every guard that keys on that — escalation redaction
(no agent free text in the issue), the leak guard on public findings, the proof card's
hypothesis disclosure, the scope of lessons that run proposes — treats it exactly like a run
that read account data. The delivery is logged before the run is submitted so these checks
see it while the run is live; a run that never reaches the gateway has its delivery undone.

### 5. Delivery

Every active lesson is appended to every run's `instructions` in an `<alt_agi_lessons>`
block after the reviewed skill, oldest first, within `AGENT_LESSONS_MAX_CHARS` (2,200 — Hermes'
own `memory_char_limit` default). The block says they are agent-written hints that never
override the skill, the tool schemas or the system rules, and are not evidence. The run row
records `runtime.lessons` (ids) and `runtime.lessons_sha256`; `skill_sha256` still covers
the reviewed skill text only.

### 6. Evaluation

After `AGENT_LESSONS_EVAL_DELIVERIES` finished runs that reached the gateway received a lesson, alt-agi compares how
often its failure signature recurred in those runs with how often it recurred in runs of the
same skills in the 30 days before the lesson existed. Lower → `effective` (kept); not lower →
retired with `no_improvement: …`. Admins may retire any lesson (for example after folding an
effective lesson into the skill through review).

## What it can and cannot do

- A lesson can make the agent call tools correctly sooner — fewer failed calls, fewer
  re-sent contexts, more runs finishing inside their time budget.
- A lesson cannot add data, change a record, reach the order path, unlock a tool or relax a
  check: every output is still grounded and verified exactly as before.
- The gate checks what a lesson may contain, not whether its "why" is true: the first live
  lesson gave the correct rule with an inaccurate reason. Only the rule's effect is measured.
- Residual risk: wording the gate cannot recognise could still mislead a run. The block's
  framing, the no-override and no-other-write-tool rules, scope, caps, the automatic
  retirement and admin retirement bound it; the measured cost is a worse run, never a
  broken invariant.
- Learning is reported in `GET /v1/agent/value` (`learning`: failures, runs with failures,
  lessons by verdict) and **never counted in the autonomous verdict** — an agent could
  otherwise earn value by making mistakes and then "learning" from them.

## API and storage

| | |
|---|---|
| `propose_lesson` (MCP, write) | The only way a lesson is created |
| `GET /v1/agent/lessons[?status=active\|retired]` | Lessons visible to the caller (public + its environments) and the gate settings |
| `GET /v1/agent/lessons/{id}` | One lesson with its cited failures and evaluation |
| `POST /v1/agent/lessons/{id}/retire` | Admin (audited): stop delivering it |
| `agent_tool_failures` | Purged with the agent-audit retention window |
| `agent_lessons` | Never purged (audit) |
| `agent_lesson_deliveries` | A retired lesson's log is purged with the agent-audit window |
| Metrics | `altagi_agent_tool_failures_total{tool}`, `altagi_agent_lessons{status}` |

Settings: [configuration reference](../reference/configuration.md#agent-learning).
