---
title: Architecture
description: How the two-tier intelligence model works, why DuckDB is embedded, and the single-writer constraint.
---

# Architecture

alt-agi is a FastAPI REST service that provides typed, evidence-backed intelligence to any algorithmic trading strategy. It never submits orders, never reads broker credentials, and has no opinion about what trades you take. Its job is to answer one question well: *what does the market look like right now, for this strategy, in this environment?*

## Components

```mermaid
graph TB
    SE["Strategy Engine\n(ORB worker / any algo)"]
    AGI["alt-agi :8090"]
    DET["Tier 1 — Deterministic Pipeline\nmarket-regime · catalyst-research\nopportunity-ranking\n~25s, always fires"]
    LLM["Tier 2 — Agent Tier\nany OpenAI-compatible agent gateway\nasync, supersedes Tier 1"]
    DB[("DuckDB\nintelligence · snapshots\nexperiments · quarantine")]
    MD["Market Data Proxies\nYahoo Finance · SEC EDGAR\nMarketaux · TickerTrace"]

    SE -->|"POST /v1/snapshots"| AGI
    AGI -->|"GET /v1/intelligence"| SE
    AGI --> DET
    DET -->|"supersedes_id →"| LLM
    DET --> DB
    LLM --> DB
    MD -->|"cached 5 min"| AGI
```

**Strategy engine** — your trading code. It publishes observation snapshots to alt-agi, then reads intelligence records to adjust its decisions. It never waits in the hot path; intelligence is pre-computed and cached in DuckDB.

**alt-agi service** — the brain. It runs analytics, stores evidence, validates typed outputs at write time, and enforces source isolation rules at read time. It has no broker client, no order submission, no account balance management.

**Deterministic pipeline** — three skills (market-regime, catalyst-research, opportunity-ranking) run in sequence using only math and public data. No LLM required. Completes in roughly 25 seconds. Always fires when `PIPELINE_ENABLED=true`.

**Agent tier (any pluggable agent harness)** — not optional for the full product value. The deterministic tier covers 3 of 8 skills. The remaining 5 skills — portfolio analysis, execution analysis, performance evaluation, strategy optimization, and quantitative research — only produce output when an agent gateway is configured. For the core ORB use case (market regime + catalyst + ranking), the deterministic tier is a functional baseline. For the full intelligence layer, the agent tier is required. Its output supersedes the deterministic record via `supersedes_id`; the strategy engine always reads the latest non-superseded, non-expired record.

**DuckDB** — embedded analytics database. Runs inside the FastAPI process on a named Podman volume. The strategy engine reads from it via the REST API; nothing talks to DuckDB directly.

## Why DuckDB?

DuckDB fits this use case better than PostgreSQL for three reasons.

First, it's embedded. No separate database server to run, no connection pooling to configure, no network hop between the API and storage. The database file lives on a Podman volume; a fresh deployment mounts the same volume and all historical intelligence is immediately available.

Second, it's analytical. Intelligence aggregation queries — `GROUP BY session_date`, window functions over skill history, time-series rollups — execute efficiently on DuckDB's columnar engine without any index tuning.

Third, it's simple to operate. `POST /v1/db/checkpoint` flushes the WAL and writes a clean checkpoint. `GET /v1/db/stats` shows row counts and file size. No replication, no WAL archiving, no vacuuming.

The tradeoff is **single-writer**. DuckDB file locking prevents more than one OS process from opening the same file. Within the process, a `ThreadPoolExecutor(max_workers=1)` serializes all database operations. This means:

> [!CAUTION]
> Never run more than one uvicorn worker against the same DuckDB file. `--workers 2` will fail — the second worker crashes with a DuckDB IOException on startup. Never mount the same volume on two containers simultaneously. Horizontal scaling is not supported; scale vertically or partition by strategy.

## Skill coverage by tier

Of the 8 skills, 3 are fully covered by the deterministic tier. The remaining 5 require an LLM provider.

| Skill | Deterministic | LLM required | Typed output |
|---|---|---|---|
| `market-regime` | ✅ Full | enhances quality | `MarketRegimeAssessment` |
| `catalyst-research` | ⚠️ Keyword matching only | reads filing text | `CatalystAssessment` |
| `opportunity-ranking` | ✅ Full | enhances quality | `CandidateRanking` |
| `portfolio-analysis` | ❌ No output | ✅ Required | `PortfolioContext` |
| `execution-analysis` | ❌ No output | ✅ Required | `ExecutionProfileRecommendation` |
| `performance-evaluation` | ⚠️ Math only | interprets patterns | `PerformanceEvaluation` |
| `strategy-optimization` | ❌ No output | ✅ Required | `ExperimentSpecification` |
| `quantitative-research` | ❌ No output | ✅ Required | `ExperimentResult` |

> [!NOTE]
> `ALT_AGI_PIPELINE_ENABLED=true` runs only the deterministic tier. Setting `ALT_AGI_AGENT_URL` enables the agent tier for all 8 skills. The service starts and runs without an agent gateway — but 5 skills produce no intelligence records until one is configured.

## The two-tier guarantee

The strategy gate — the moment your trading code decides whether to act — must never block waiting for an LLM.

Tier 1 (deterministic) is the guarantee. It runs on a fixed schedule, uses only math and cached public data, and produces a typed `MarketRegimeAssessment`, `CatalystAssessment`, and `CandidateRanking` in roughly 25 seconds. If the agent tier is unavailable, misconfigured, or slow, Tier 1 intelligence is still there.

Tier 2 (agent) is a best-effort enhancement. It fires asynchronously after Tier 1 completes. If it succeeds, it publishes a new intelligence record with `supersedes_id` pointing to the Tier 1 record. The strategy engine reads whichever non-superseded, non-expired record exists when it queries — usually Tier 2 by the time the trading session opens, but Tier 1 if the agent hasn't finished yet.

```mermaid
sequenceDiagram
    participant P as Pipeline Poller
    participant D as Tier 1 (Deterministic)
    participant L as Tier 2 (LLM)
    participant DB as DuckDB
    participant S as Strategy Engine

    P->>D: 09:00 trigger
    D->>DB: 09:25 publish MarketRegimeAssessment<br/>[model_id=deterministic]
    D-->>L: trigger async (non-blocking)
    S->>DB: 09:28 GET /v1/intelligence → Tier 1 record
    L->>DB: 09:35 publish MarketRegimeAssessment<br/>[model_id=publishers/prelude-maas/models/glm-53-flash, supersedes_id=det-id]
    S->>DB: 09:40 GET /v1/intelligence → Tier 2 record
```

## Threat model — what alt-agi never does

- Never submits orders or cancellations to any broker
- Never reads broker API credentials or account tokens
- Never modifies your strategy's position sizing logic
- Never calls yfinance, SEC EDGAR, or Marketaux directly from outside its own proxies
- Never shares `LIVE_ACTUAL` intelligence with a `paper` environment query (source isolation enforced in DB)
- Never silently overwrites an intelligence record — same ID + different content = HTTP 409

---

## Next steps

- [Intelligence Lifecycle](intelligence-lifecycle.md) — how records move from PUBLISHED to EXPIRED to SUPERSEDED to PURGED
- [Source Isolation](source-isolation.md) — why LIVE_ACTUAL and PAPER_ACTUAL intelligence never mix
- [Pipeline Setup](../guides/pipeline-setup.md) — enable the autonomous pipeline and add LLM enhancement
