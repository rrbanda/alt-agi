---
title: Guides
description: Task-oriented instructions for specific integration goals.
---

# Guides

These guides are task-oriented. They assume you've read the [Quickstart](../quickstart.md) and understand the basic model. Each guide takes you from a specific starting point to a working outcome.

---

### [Strategy Integration](strategy-integration.md)

Connect any algorithmic trading strategy to alt-agi's intelligence layer. Covers the polling pattern for consuming intelligence without blocking the hot path, the kill switch check (`GET /v1/risk/status`), publishing candidate and execution snapshots, incremental sync with `updated_since`, and attribution events.

**Use this if:** You're building an ORB worker, momentum strategy, or any execution engine that wants to consume intelligence.

---

### [Dashboard Integration](dashboard-integration.md)

Build a monitoring UI on top of alt-agi. Covers the single-call session dashboard (`GET /v1/session/today`), real-time SSE event subscription (browser and Python), historical trend charts via the timeseries endpoint, skill coverage widgets, bulk JSONL export, and CORS configuration for browser access.

**Use this if:** You're building a React/Svelte dashboard, a monitoring panel, or a Jupyter-based analysis workflow.

---

### [Pipeline Setup](pipeline-setup.md)

Enable and configure the autonomous three-skill pipeline. Covers shadow mode vs active mode, the deterministic 3-skill chain, the agent tier configuration, circuit breaker tuning, and monitoring pipeline runs.

**Use this if:** You want intelligence published automatically on each session, with or without the advisory agent tier.

---

### [Skill Development](skill-development.md)

Write an advisory agent skill. Covers the SKILL.md frontmatter, the alt-agi MCP tools a skill may use, the untrusted-content and numbers rules, and running a skill on demand via POST /v1/agent/runs.

**Use this if:** You want to extend alt-agi with custom intelligence beyond the 8 built-in skills.

---

### [Off-session curl](off-session-curl.md)

Call the API while the NYSE is closed. Lists every read and pure calculation that still answers, what each one does, the token it needs, and the calls that write or start a model.

**Use this if:** You want to exercise a running alt-agi on a holiday, a weekend, or after the close.

---

### [Hermes endpoint curls](hermes-endpoint-curl.md)

The recorded responses from curling every route that calls Hermes, taken on a closed day. Includes the live gateway probe and the refusals that stopped a run, a lab write, and an alert forward.

**Use this if:** You want the exact bodies from that pass, next to what each route asks Hermes to do.

---

### [One evening in Mattermost](mattermost-scenarios.md)

The journey walked on a closed evening: `@pm` on the last session, `@quant` on an idea, then a swing pot with `@coach` — the words that created it, the card that was denied, the cash, and a 15% check that came back a breach.

**Use this if:** You want the path a person actually took, in the rooms where each reply arrived.
