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

Enable and configure the autonomous three-skill pipeline. Covers shadow mode vs active mode, the deterministic 3-skill chain, all four LLM provider configs (Hermes, OpenAI, Anthropic, Ollama), Nemotron catalyst classification, circuit breaker tuning, and monitoring pipeline runs.

**Use this if:** You want intelligence published automatically on each session, with or without LLM enhancement.

---

### [Skill Development](skill-development.md)

Write a custom Hermes skill that publishes a new typed output type. Covers the SKILL.md frontmatter schema (including the ≤60-character description constraint), the standard httpx pattern, registering a new typed output in 4 steps, and testing a skill locally without Hermes.

**Use this if:** You want to extend alt-agi with custom intelligence beyond the 8 built-in skills.
