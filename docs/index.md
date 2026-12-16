# alt-agi Documentation

**Typed, evidence-backed intelligence for any algorithmic trading strategy.**

alt-agi is a FastAPI REST service that provides structured, versioned market intelligence to execution engines. It is not a trading engine. It publishes intelligence records that strategy engines consume — from autonomous deterministic pipelines to LLM-enhanced Hermes skills to custom integrations.

---

## Get started in 5 minutes

→ **[Quickstart](quickstart.md)** — install, run, publish your first intelligence record, consume it.

---

## Learn the concepts

Understanding how alt-agi works before building against it saves debugging time.

| Guide | What it explains |
|---|---|
| [Architecture](concepts/architecture.md) | Two-tier design, DuckDB, evidence chain, source isolation |
| [Intelligence lifecycle](concepts/intelligence-lifecycle.md) | publish → supersede → expire → purge |
| [Source isolation](concepts/source-isolation.md) | LIVE_ACTUAL vs PAPER_ACTUAL vs PUBLIC_OBSERVATION |
| [Typed outputs](concepts/typed-outputs.md) | All 16 output types with field reference |

---

## How-to guides

Task-oriented guides for specific integration scenarios.

| Guide | What it covers |
|---|---|
| [Strategy integration](guides/strategy-integration.md) | Connect any execution engine to the intelligence API |
| [Dashboard integration](guides/dashboard-integration.md) | SSE push, timeseries queries, skill coverage charts |
| [Pipeline setup](guides/pipeline-setup.md) | Autonomous deterministic pipeline + LLM enhancement |
| [Skill development](guides/skill-development.md) | Write custom Hermes skills (SKILL.md format) |

---

## Reference

Complete, authoritative specifications for all configurable behavior.

| Reference | What it documents |
|---|---|
| [Configuration](reference/configuration.md) | All environment variables with types, defaults, production checklist |
| [API reference](reference/api.md) | All 56 endpoints grouped by domain with request/response shapes |
| [Error codes](reference/error-codes.md) | HTTP status codes, validation error envelope, common fixes |

---

## Deployment

Operational runbooks for running alt-agi in production.

| Guide | What it covers |
|---|---|
| [Production deployment](deployment/production.md) | Podman/Docker, TLS, backup, upgrade procedure |
| [Monitoring](deployment/monitoring.md) | Prometheus metrics, Grafana dashboard, alerting rules |

---

## Project

| Document | Purpose |
|---|---|
| [Contributing](../CONTRIBUTING.md) | How to submit bugs, features, and pull requests |
| [Changelog](../CHANGELOG.md) | Release history and migration notes |
| [Security policy](../SECURITY.md) | Vulnerability reporting, responsible disclosure |
| [AGENTS.md](../AGENTS.md) | Complete system specification — read before making changes |
