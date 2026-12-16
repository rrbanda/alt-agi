<p align="center">
  <h1 align="center">alt-agi</h1>
  <p align="center">Intelligence layer for algorithmic trading strategies</p>
</p>

<p align="center">
  <img alt="Build" src="https://img.shields.io/github/actions/workflow/status/rrbanda/alt-agi/ci.yml?branch=main">
  <img alt="License" src="https://img.shields.io/badge/license-MIT-blue">
  <img alt="Python" src="https://img.shields.io/badge/python-3.11%2B-blue">
</p>

---

Your trading algorithm knows how to execute. It doesn't know what the market is doing.

**alt-agi** answers three questions before every session opens:

1. **What is the market doing today?** — trending, choppy, fear-driven, or range-bound
2. **Which of your candidates have real catalysts?** — earnings surprise, SEC filing, analyst action, sector rotation
3. **Which candidates should you prioritize?** — ranked by regime fit, catalyst strength, and predicted return

Your strategy reads the answers from a simple API call. Intelligence is precomputed and cached — your execution path never waits for it. If alt-agi is unreachable, your strategy falls back to baseline behavior automatically.

---

## A day in the life

```
9:00 AM  Pipeline fires. Market data collected from Yahoo Finance, SEC EDGAR, news feeds.

9:25 AM  Intelligence published:
         Market: BULLISH · TRENDING · NORMAL volatility
         NVDA: CONFIRMED catalyst (earnings surprise), predicted +1.8%, risk 0.8%
         AMD:  UNVERIFIED catalyst (sector news), predicted +1.2%, risk 1.6%
         Tail risk: VIX spike scenario (12% probability if regime breaks)

9:28 AM  Your ORB worker calls GET /v1/intelligence
         Gate opens. NVDA gets larger allocation. AMD gets reduced sizing.

9:40 AM  LLM-enhanced intelligence arrives — deeper SEC filing analysis
         Supersedes the 9:25 record. Next gate decision uses the updated view.

4:30 PM  Session debrief: intelligence vs. trade outcomes compared.
         NVDA +2.1% actual vs +1.8% predicted ✓
         AMD  -0.4% actual vs +1.2% predicted ✗ — ranking weights adjusted.
```

---

## What it provides

**Market regime assessment** — SPY trend, realized volatility, advance/decline breadth, VIX level, follow-through day detection, sector uptrend participation. Tells you whether the market environment supports your strategy's edge.

**Catalyst research** — per-symbol classification of SEC filings (8-K, earnings releases), news headlines, analyst actions. Tells you whether a gap has fundamental backing or is likely to fade.

**Opportunity ranking** — your candidate list scored and ordered by contextual fit. Each entry includes predicted return, risk estimate, and the evidence chain behind the rank.

**Portfolio and execution analytics** — exposure, concentration, sector weights, slippage analysis, fill quality. Gives your post-session review the numbers it needs.

**Performance evaluation** — Sortino, Calmar, historical VaR, GARCH volatility forecasting, information ratio. Tracks whether intelligence-adjusted decisions outperform your baseline.

**Evidence trail** — every record is traceable to its source data, the model that produced it, and the exact timestamp when it was observed. Nothing is stored silently malformed; every write is schema-validated.

---

## How it fits your stack

```
Your trading backend
    │
    ├── POST /v1/snapshots     ← publish candidates, executions, performance
    │
    └── GET  /v1/intelligence  ← read typed, pre-computed intelligence
              ↑
         alt-agi :8090
              │
              ├── Deterministic pipeline   (~25s, always fires, no LLM)
              ├── Agent tier (optional)    (advisory, off the order path; typed MCP tools)
              ├── Yahoo Finance / SEC EDGAR / Marketaux proxy
              └── DuckDB (embedded, no separate server)
```

alt-agi never submits orders. It has no access to broker APIs or account credentials. It is not in your critical execution path — your strategy caches intelligence locally and refreshes it in the background.

---

## Two tiers, one guarantee

**Tier 1 — Deterministic** fires on a fixed schedule using only math and cached public data. It always produces market regime, catalyst classification, and candidate rankings within ~25 seconds. No LLM, no external dependency beyond Yahoo Finance.

**Agent tier (advisory)** runs off the order path: a post-close session debrief on every trading day and on-demand research, experiment evaluation and performance / execution / portfolio analysis. It calls alt-agi only through typed MCP tools with its own write-scoped token, and its output (advisory analyses, experiment proposals) never supersedes the deterministic records your strategy trades on.

---

## Who this is for

| Role | What you get |
|---|---|
| **Systematic trader / quant** | Your strategy adapts to market conditions. No manual regime assessment. |
| **Fund manager** | Auditable evidence trail for every intelligence-adjusted decision. |
| **Trading backend engineer** | Clean REST API — publish observations, read intelligence, never wait in the hot path. |
| **Researcher** | Experiment framework to test hypothesis variants, track results, and compare strategies. |

---

## Quick start

```bash
git clone https://github.com/rrbanda/alt-agi.git && cd alt-agi
uv sync
ALT_AGI_ENVIRONMENT=test ALT_AGI_DB_PATH=:memory: uv run alt-agi serve
# API: http://127.0.0.1:8090 | Swagger UI: http://127.0.0.1:8090/docs
```

→ [10-minute quickstart with curl examples](docs/quickstart.md)

---

## Documentation

| | |
|---|---|
| [Quickstart](docs/quickstart.md) | Up in 10 minutes, first intelligence record published |
| [Architecture](docs/concepts/architecture.md) | Two-tier model, trading day timeline, DuckDB constraints |
| [Intelligence lifecycle](docs/concepts/intelligence-lifecycle.md) | Publish → supersede → expire → purge |
| [Typed outputs](docs/concepts/typed-outputs.md) | All 12 output types with field reference |
| [Source isolation](docs/concepts/source-isolation.md) | Paper and live intelligence never mix |
| [Strategy integration](docs/guides/strategy-integration.md) | Wire your execution engine |
| [Dashboard integration](docs/guides/dashboard-integration.md) | Real-time SSE push stream |
| [Pipeline setup](docs/guides/pipeline-setup.md) | Autonomous pipeline + LLM enhancement |
| [Skill development](docs/guides/skill-development.md) | Write custom agent skills |
| [Configuration](docs/reference/configuration.md) | All environment variables |
| [Production deployment](docs/deployment/production.md) | Podman, TLS, backup |

---

## Capabilities

- **12 typed output types** — schema-validated at write time, every field typed and meaningful
- **Deterministic decision records + advisory agent tier** — the pipeline (~25s, no LLM) is the decision of record; an optional agent debriefs after the close via typed MCP tools
- **Paper / Live isolation** — live intelligence never contaminates paper decisions, enforced at the database layer
- **Kill switch + position sizing** — ATR-based Kelly sizing and trading halt signal for risk-aware execution
- **Full market data proxy** — Yahoo Finance, SEC EDGAR, Marketaux, TickerTrace ETF flow, TradingView gap scanner
- **Real-time SSE stream** — dashboards subscribe to intelligence events without polling
- **Experiment framework** — hypothesis → specification → result → weight patches
- **361 tests** — contract, unit, integration, and workflow — in-memory DuckDB, no external services required

---

## License

MIT
