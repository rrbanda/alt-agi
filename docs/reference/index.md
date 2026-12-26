---
title: Reference
description: Complete, accurate reference for every configuration option, API endpoint, and error response.
---

# Reference

Complete reference for every configuration option, endpoint, and error response. If you're looking up a specific value or behavior, you're in the right place.

The [machine catalog](machine-catalog.md) is the endpoint list that used to live in the README. A person uses Mattermost. These routes are for the worker and for Hermes.

> [!TIP]
> The live Swagger UI at `http://localhost:8090/docs` lets you call every endpoint interactively. ReDoc at `/redoc` is cleaner for reading. This reference gives you human-written context and examples the auto-generated docs don't.

---

## Configuration

### [Configuration Reference](configuration.md)

All 25 environment variables with type, default, and when to set each. Includes the production `.env` template and environment-specific behavior table (`development` vs `production` vs `test`).

---

## Error Codes

### [Error Codes](error-codes.md)

HTTP status codes, the validation error envelope format, common validation errors with fixes, ConflictError idempotency rules, and rate limiting behavior.

---

## API Reference

All 56 endpoints, grouped by domain. Each page documents auth requirements, all parameters, request/response shapes, and curl examples.

### [Intelligence](api/intelligence.md)
Publish and query typed intelligence records — `POST /v1/intelligence`, `GET /v1/intelligence`, history, skill coverage, generating status, bulk export.

### [Analytics](api/analytics.md)
Deterministic math: market analytics, candidate ranking, portfolio metrics, execution quality, performance with Sortino/Calmar/VaR/GARCH, and historical timeseries.

### [Risk](api/risk.md)
Kill switch (`GET /v1/risk/status`, `POST /v1/risk/halt`) and ATR-based position sizing (`GET /v1/risk/position-size`).

### [Market Data](api/market-data.md)
Proxied market data: Yahoo Finance daily/intraday bars, SEC EDGAR filings, Marketaux news, TickerTrace ETF flow, TradingView gap scanner, sector uptrend, earnings calendar, economic calendar.

### [Pipeline](api/pipeline.md)
Autonomous pipeline: status, manual trigger, run history.

### [Session](api/session.md)
Session dashboard (`GET /v1/session/today`), SSE event stream, session history, session dates.

### [Snapshots](api/snapshots.md)
Write and read observation snapshots — the raw input that intelligence records cite as evidence.

### [Experiments](api/experiments.md)
Create experiment specifications and record results for A/B strategy research.

### [Admin](api/admin.md)
Database stats, purge, checkpoint, quarantine, skill registry, backend import.
