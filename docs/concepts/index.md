---
title: Concepts
description: Understand how alt-agi works before building against it.
---

# Concepts

Understanding the design decisions behind alt-agi helps you use it correctly and debug unexpected behavior. These pages explain the *why* — read them before diving into the guides or reference.

---

### [Architecture](architecture.md)

How the two-tier model works: the deterministic pipeline always fires first (~25 seconds, no LLM), and the agentic tier enhances it asynchronously. Covers DuckDB's single-writer constraint and what it means for deployment, the evidence chain, and what alt-agi explicitly never does.

---

### [Intelligence Lifecycle](intelligence-lifecycle.md)

How a record moves from PUBLISHED → EXPIRED → SUPERSEDED → PURGED. Explains the evidence chain (`observed_at` vs `available_at`, why future evidence is rejected), idempotency rules (same ID + same content = 200; same ID + different content = 409), and how `valid_until` and retention windows interact.

---

### [Source Isolation](source-isolation.md)

Why `LIVE_ACTUAL` and `PAPER_ACTUAL` intelligence are strictly separated, and why `PUBLIC_OBSERVATION` records (market regime, SEC filings, news) are shared across all environments. Explains what a strategy engine actually sees when it queries `environment=live` vs `environment=paper`, and the common mistake of using `SYNTHETIC_FIXTURE` for data you then try to retrieve.

---

### [Agent Value Measurement](agent-value.md)

The agent tier is mandatory and advisory. How its claims become reviewable findings, how operators grade them, and how `GET /v1/agent/value` reports — honestly — whether the agent earns its token cost.

---

### [Agent Learning](agent-learning.md)

What Hermes means by "the agent learns itself", why its native memory/skill loop stays off in alt-agi, and the governed replacement: failed tool calls are recorded, the agent proposes a one-line rule after its main output, a deterministic gate accepts or refuses it, later runs receive it scope-filtered, and it is retired automatically if the failure keeps recurring.

---

### [Experiment Loop](experiment-loop.md)

How an agent proposal becomes a deterministic backtest: the runner's parameter catalog, variant validation, the pre-registered evaluation plan, server-computed verdicts, automatic replication on an independent window, and the promotion PR a human merges. Includes the honest caveats (BAR_MODELED, SIP vs IEX, data window, many INCONCLUSIVE results).

---

### [Strategy Copilot](strategy-copilot.md)

Ask in plain English, get 0–3 experiments strictly from the backtest catalog plus a plain-language answer: what was proposed, what was not possible and why, and a proof-card link per experiment. The request is untrusted data, the catalog check is the hard boundary, verdicts stay deterministic and nothing is auto-applied.

---

### [Typed Outputs](typed-outputs.md)

All 16 typed output types with field tables and example JSON. Covers what each type means, which skill produces it, and how to filter by `typed_output_type` in queries. Includes `MarketRegimeAssessment`, `CatalystAssessment`, `CandidateRanking`, `TradeSignal`, `PositionSizeRecommendation`, and 11 others.

---

### [Extractors](extractors.md)

The narrow role LLMs play: schema-constrained classification of point-in-time filings and headlines, recorded with full provenance as shadow features. Covers untrusted-text handling, the `extractor_runs` audit table, the evaluation harness, and the promotion policy an extractor must pass before it may influence anything.

