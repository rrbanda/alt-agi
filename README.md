<!-- Logo -->
<p align="center">
  <h1 align="center">alt-agi</h1>
  <p align="center">Altoguarda Agentic Intelligence Engine</p>
</p>

> Typed, evidence-backed intelligence for any algorithmic trading strategy across Paper and Live environments.

<p align="center">
  <img alt="Build" src="https://img.shields.io/github/actions/workflow/status/rrbanda/alt-agi/ci.yml?branch=main">
  <img alt="License" src="https://img.shields.io/badge/license-MIT-blue">
  <img alt="Python" src="https://img.shields.io/badge/python-3.11%2B-blue">
</p>

---

## Features

- [x] Two-tier intelligence: deterministic (~25s, always fires) + LLM-enhanced (optional, supersedes). [Docs](docs/concepts/architecture.md)
- [x] 16 typed output types — `MarketRegimeAssessment` → `TradeSignal` — validated at write time. [Docs](docs/concepts/typed-outputs.md)
- [x] Evidence chain: every record traceable to source, observer, and timestamp. [Docs](docs/concepts/intelligence-lifecycle.md)
- [x] Paper/Live environment isolation — live intelligence never contaminates paper decisions. [Docs](docs/concepts/source-isolation.md)
- [x] LLM-agnostic: Hermes, OpenAI, Anthropic, or Ollama via one config. [Docs](docs/guides/pipeline-setup.md)
- [x] Deterministic analytics: Sortino, Calmar, VaR, GARCH, ATR, FTD, sector breadth. [Docs](docs/reference/api/analytics.md)
- [x] Market data proxy: Yahoo Finance, SEC EDGAR, Marketaux, TickerTrace, TradingView. [Docs](docs/reference/api/market-data.md)
- [x] Kill switch + ATR-based Kelly position sizing. [Docs](docs/reference/api/risk.md)
- [x] SSE real-time push stream — dashboards subscribe, no polling. [Docs](docs/guides/dashboard-integration.md)
- [x] DuckDB embedded — no separate server, single process, WAL mode. [Docs](docs/concepts/architecture.md)
- [x] 252 tests: contract, unit, integration — in-memory DuckDB, no external services.

---

## Architecture

```mermaid
graph TD
    A[Trading Backend] -->|POST snapshots/executions| B[alt-agi REST API :8090]
    B --> C[(DuckDB /data/intelligence.duckdb)]
    B -->|analytics| D[Deterministic Pipeline]
    D --> C
    E[Hermes Agent / Any LLM] -->|execute_code + httpx| B
    B -->|GET intelligence| F[Strategy Engine]
    B -->|SSE /v1/session/stream| G[Dashboard UI]
    H[Yahoo Finance / SEC / Marketaux] -->|market-data proxy| B
    B -->|POST webhooks| I[Webhook Consumers]
```

---

## Documentation

| | |
|---|---|
| [Quickstart](docs/quickstart.md) | Up in 5 minutes |
| [Architecture](docs/concepts/architecture.md) | How the two tiers work |
| [Intelligence lifecycle](docs/concepts/intelligence-lifecycle.md) | Publish → supersede → expire → purge |
| [Typed outputs](docs/concepts/typed-outputs.md) | All 16 output types with field reference |
| [Strategy integration](docs/guides/strategy-integration.md) | Connect your execution engine |
| [Dashboard integration](docs/guides/dashboard-integration.md) | SSE, timeseries, skill coverage |
| [Pipeline setup](docs/guides/pipeline-setup.md) | Autonomous pipeline + LLM enhancement |
| [Skill development](docs/guides/skill-development.md) | Write custom Hermes skills |
| [Configuration](docs/reference/configuration.md) | All environment variables |
| [API reference](docs/reference/api/) | 56 endpoints by domain |
| [Production deployment](docs/deployment/production.md) | Podman, TLS, backup |
| [Monitoring](docs/deployment/monitoring.md) | Prometheus, Grafana, alerting |

---

## Quick start

```bash
git clone https://github.com/rrbanda/alt-agi.git && cd alt-agi
uv sync
uv run alt-agi serve
# API: http://127.0.0.1:8090 | Docs: http://127.0.0.1:8090/redoc
```

---

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for development setup, test instructions, and the pull request checklist.

## License

MIT
