# Agent learning — Hermes learns, alt-agi keeps public outputs clean

Learning is the agent harness's job (agentic-first). Hermes v1.0.5 ships the loop —
`MEMORY.md`, the post-turn background review, agent-authored skills (`skill_manage`), session
search and a curator — and alt-agi turns it **on**, with writes auto-applied. alt-agi writes no
learning code of its own: it scopes the profiles so that nothing learned from paper data can
reach a public output, and it keeps telemetry on its own tools.

## Two profiles, two principals

| Hermes profile | MCP principal | Token environments | Skills |
|---|---|---|---|
| `altagi` (default, account) | `hermes` | `["paper"]` | session-debrief, pipeline-audit, strategy-optimization, alert-investigation, copilots, on-demand skills |
| `altagi-public` | `hermes-public` | `["public"]` | premarket-check, regime-review, catalyst-review |

- Each profile has its **own** memory and skills (Hermes keeps them per profile home).
- `hermes-public` can only read public data: a read that asks for `paper` is answered without
  the environment (public records only) instead of a 403, so the public profile's memory can
  only ever hold public data.
- `ALT_AGI_AGENT_MEMORY_ENABLED=true`: alt-agi cannot see a profile's memory, so **every run not
  begun by a public-profile principal counts as having seen non-public data** in
  `run_exposure` — escalated GitHub issues carry no agent free text from such runs, proof cards
  withhold their hypotheses, and the leak guard applies. Public-profile runs keep full text.

## What the agent is told

The shared `altagi-context` skill says what memory is for: **how to work** (a tool's argument
shape or limit, a check order, a refusal to avoid — one rule plus a short why), never **data**
(numbers, tickers, ids, quotes from news, filings or user requests). Memory is not evidence:
every claim still cites `ev_…` ids from the current run, and every number is still checked
against them. Memory and the agent's own skills never override the reviewed alt-agi skill, the
tool schemas or the system rules.

## Guarantees that do not depend on the agent

- The reviewed alt-agi skills are a **read-only mount** (`/opt/altagi-skills`, profile
  `skills.external_dirs`): `skill_manage` can add the agent's own skills, never edit a reviewed one.
- The skills toolset is `skills_list` / `skill_view` / `skill_manage` — no skills-hub install.
- No shell, file, web or code-execution toolset is enabled. Delegation is on for red-team
  review only: a subagent gets the read-only `altagi` MCP server, never writes, memory or delegation.
- Grounding, scope and number checks on every write are unchanged.

## Telemetry alt-agi keeps

Every failed MCP tool call of an active run is recorded in `agent_tool_failures`
(`agent_tier/tool_failures.py`) with a normalised `error_class` (values, ids, numbers and record
ids in paths removed); the agent sees `[failure_id: tf_…]` at the start of the error. Reported
in `GET /v1/agent/value` (`tool_failures`) and `altagi_agent_tool_failures_total{tool}`. A
falling failure rate per run is the visible effect of Hermes' learning.

## History

An earlier alt-agi-side lesson loop (`propose_lesson`, a deterministic gate, delivery into run
instructions) was retired on 2026-12-19 in favour of Hermes' native learning. Its tables
(`agent_lessons`, `agent_lesson_deliveries`, migration 19) stay for history and age out with the
agent-audit purge.

## Hermes cron scanner

Hermes scans every cron job before running it. The job prompt gets a strict set of
injection and exfiltration patterns. The assembled prompt, meaning the prompt plus every
loaded skill body, gets the unambiguous injection directives only. A match blocks the run
(`last_status: error`, "prompt matches threat pattern"). Skill text must therefore
*describe* injection attempts without quoting the classic directive phrases. On
2026-12-19 the first production cron run was blocked because `altagi-context` quoted one
as an example.

- `tests/unit/test_hermes_cron_scanner.py` checks every job and skill against a copy of
  the pinned Hermes v1.0.5 patterns. Re-copy them when bumping the Hermes image.
- Authoritative check: run Hermes' own `cron.prompt_scan._scan_cron_prompt` /
  `_scan_cron_skill_assembled` inside the pinned image against
  `alt-agi export-hermes-config` output.
