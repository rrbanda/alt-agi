---
title: alt-agi Documentation
description: Typed, evidence-backed intelligence for any algorithmic trading strategy.
---

# alt-agi Documentation

alt-agi is a FastAPI REST service that provides typed, evidence-backed intelligence to any algorithmic trading strategy. It is not a trading engine — it publishes intelligence records that decision systems consume, with every assessment traceable to its raw data sources.

> [!TIP]
> New here? Start with the [Quickstart](quickstart.md) — you'll have your first intelligence record published in under 5 minutes.

---

## Concepts

Understand how alt-agi works before building against it. Start with [Architecture](concepts/architecture.md) to understand the model (the deterministic pipeline is the decision of record; the optional agent tier is advisory and off the order path). Then read [Intelligence Lifecycle](concepts/intelligence-lifecycle.md) to understand how records are published, superseded, expired, and purged.

[Browse all concepts →](concepts/index.md)

---

## Guides

Task-oriented instructions for specific goals. [Strategy Integration](guides/strategy-integration.md) shows how to connect any execution engine to the intelligence layer without blocking your hot path. [Pipeline Setup](guides/pipeline-setup.md) configures the autonomous pipeline with any OpenAI-compatible LLM provider.

[Browse all guides →](guides/index.md)

---

## Reference

Complete reference for every endpoint, configuration option, and error response. The API reference covers all 56 endpoints by domain — [Intelligence](reference/api/intelligence.md), [Analytics](reference/api/analytics.md), [Risk](reference/api/risk.md), [Market Data](reference/api/market-data.md), and more.

[Browse reference →](reference/index.md)

---

## Deployment

[Production](deployment/production.md) explains that deployments run from rrbanda/alt-infra, what the image provides to operations, and the single-process DuckDB constraint. [Monitoring](deployment/monitoring.md) covers the metrics, freshness checks and the alert rules shipped in the image.

[Browse deployment guides →](deployment/index.md)
