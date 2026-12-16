---
title: Configuration
description: All environment variables for alt-agi with defaults, types, and when to set them.
---

# Configuration Reference

All settings use the `ALT_AGI_` prefix and can be set via environment variables or a `.env` file in the working directory. Settings are loaded at startup by `pydantic-settings` and are immutable for the lifetime of the process.

---

## Environment-specific behavior

| `ENVIRONMENT` value | Auth required | Log format | Recommended DB |
|---|---|---|---|
| `test` | No | Console | `:memory:` |
| `fixture` | No | Console | `:memory:` |
| `development` | Yes (if `API_TOKEN` set) | Console | File path OK |
| `production` | **Yes — raises if empty** | JSON (structlog) | Persistent file on named volume |

**Production startup validation:** If `ENVIRONMENT=production` and `API_TOKEN` is empty, the process raises `RuntimeError` and refuses to start. If `CORS_ORIGINS` is `*` or empty in production, a warning is logged on startup.

---

## Core

| Variable | Type | Default | Description | When to set |
|---|---|---|---|---|
| `ALT_AGI_ENVIRONMENT` | `str` | `development` | Runtime environment. Controls auth enforcement, log format, startup validation. | Always set explicitly in production. |
| `ALT_AGI_HOST` | `str` | `0.0.0.0` | Bind address for uvicorn. | Rarely changed; `127.0.0.1` for local-only. |
| `ALT_AGI_PORT` | `int` | `8090` | Listen port. | Change if 8090 conflicts with another service. |
| `ALT_AGI_DB_PATH` | `str` | `/data/intelligence.duckdb` | Absolute path to the DuckDB file. Use `:memory:` for tests. | Always set in production to point to a named volume mount. |
| `ALT_AGI_API_TOKEN` | `str` | `""` | Bearer token for all authenticated endpoints. Empty disables auth in `development`/`test`. | **Required in production.** Generate with `openssl rand -hex 32`. |
| `ALT_AGI_API_URL` | `str` | `http://localhost:8090` | Base URL the service uses for self-referential links and pipeline callbacks. | Set to the external URL when behind a reverse proxy. |
| `ALT_AGI_CORS_ORIGINS` | `str` | `""` | Comma-separated origins allowed for browser requests. `*` = allow all (dev only). Empty = block all cross-origin. | Set to your dashboard origin in production: `https://dashboard.example.com`. |

---

## External services

| Variable | Type | Default | Description | When to set |
|---|---|---|---|---|
| `ALT_AGI_BACKEND_BASE_URL` | `str` | `""` | Base URL of the alt-backend intelligence-export API (`:8000`). Empty disables the import endpoint (returns 503). | Set when you have an alt-backend instance and want to import trading observations. |
| `ALT_AGI_BACKEND_READ_TOKEN` | `str` | `""` | Bearer token for the alt-backend reader API. | Required when `BACKEND_BASE_URL` is set. |
| `ALT_AGI_HTTP_TIMEOUT_SECONDS` | `float` | `15.0` | Timeout for all outbound HTTP requests (Marketaux, SEC EDGAR, backend). | Increase if SEC EDGAR or backend is slow. |
| `MARKETAUX_API_TOKEN` | `str` | `""` | Marketaux financial news API key. | Set to enable `GET /v1/market-data/news`. Without it, the endpoint returns empty results. |
| `ALT_AGI_SEC_EDGAR_USER_AGENT` | `str` | `""` | User-Agent string for SEC EDGAR requests (required by SEC policy, e.g. `"MyApp contact@example.com"`). | Always set. Without it, SEC EDGAR may throttle or block requests. |

---

## Data retention

| Variable | Type | Default | Description | When to set |
|---|---|---|---|---|
| `ALT_AGI_INTEL_RETENTION_DAYS` | `int` | `90` | Intelligence records older than this are eligible for purge via `POST /v1/db/purge`. | Lower to reduce disk use; raise to extend history. |
| `ALT_AGI_SNAPSHOT_RETENTION_DAYS` | `int` | `90` | Snapshots older than this are eligible for purge. | Same as intel retention in most deployments. |
| `ALT_AGI_FIXTURE_RETENTION_DAYS` | `int` | `7` | `SYNTHETIC_FIXTURE` and `QUARANTINED_FIXTURE` records older than this are purged. | Leave at default; fixture data is cheap and short-lived. |
| `ALT_AGI_DB_ALERT_ROW_THRESHOLD` | `int` | `100000` | Log a `WARNING` when any single table exceeds this row count. | Lower for small deployments; raise for high-frequency systems. |

---

## Pipeline

| Variable | Type | Default | Description | When to set |
|---|---|---|---|---|
| `ALT_AGI_PIPELINE_ENABLED` | `bool` | `false` | Enable the autonomous skill pipeline background task. | Set `true` to run the deterministic pipeline automatically at session open. |
| `ALT_AGI_PIPELINE_POLL_INTERVAL_SECONDS` | `int` | `30` | How often the pipeline checks for unprocessed session snapshots. | Rarely changed. Lower only if sub-30s intelligence latency is required. |
| `ALT_AGI_PIPELINE_MAX_RUNTIME_SECONDS` | `int` | `90` | Circuit breaker — abort a pipeline run that exceeds this duration. | Raise if analytics are slow; lower to fail fast. |
| `ALT_AGI_PIPELINE_INSTALLATION_ID` | `str` | `pipeline-runner-01` | `installation_id` stamped on all pipeline-published intelligence records. | Set to a unique ID per deployment so multi-node records are traceable. |
| `ALT_AGI_PIPELINE_NEMOTRON_URL` | `str` | `""` | Base URL for Nemotron 3.5 Decision 8B model (catalyst classification). Empty = keyword fallback. | Set when you have a Nemotron inference endpoint available. |
| `ALT_AGI_PIPELINE_NEMOTRON_CONFIDENCE_THRESHOLD` | `float` | `0.75` | Minimum Nemotron confidence for its decision to override keyword classification. | Lower to prefer Nemotron; raise to prefer keyword matching. |

---

## LLM provider

The LLM provider tier is optional. When configured, it enhances deterministic pipeline output with agentic analysis and publishes superseding intelligence records.

| Variable | Type | Default | Description | When to set |
|---|---|---|---|---|
| `ALT_AGI_LLM_PROVIDER` | `str` | `hermes` | LLM provider name. Supported: `hermes`, `openai`, `anthropic`, `ollama`. | Change only if you're using a non-Hermes LLM. |
| `ALT_AGI_LLM_API_URL` | `str` | `""` | Base URL of the LLM API endpoint (OpenAI-compatible). | Required to enable LLM enhancement. |
| `ALT_AGI_LLM_API_KEY` | `str` | `""` | API key for the LLM endpoint. | Required when the endpoint requires auth. |
| `ALT_AGI_LLM_MODEL` | `str` | `""` | Model identifier (e.g., `gpt-4o`, `claude-sonnet-4-5`, `hermes`). | Required when the endpoint serves multiple models. |

---

## Logging

| Variable | Type | Default | Description | When to set |
|---|---|---|---|---|
| `ALT_AGI_LOG_LEVEL` | `str` | `INFO` | Minimum log level. One of `DEBUG`, `INFO`, `WARNING`, `ERROR`. | Set `DEBUG` during development. Keep `INFO` or `WARNING` in production. |

**Log format:** `ENVIRONMENT=production` activates JSON output via structlog (`JSONRenderer`). All other environments use human-readable `ConsoleRenderer`. JSON logs include `request_id`, `method`, `path`, `status`, `ms` on every request.

---

## Production `.env` template

Copy and fill in all required values before deploying:

```bash
# Required
ALT_AGI_ENVIRONMENT=production
ALT_AGI_API_TOKEN=<output of: openssl rand -hex 32>
ALT_AGI_DB_PATH=/data/intelligence.duckdb
ALT_AGI_CORS_ORIGINS=https://your-dashboard.example.com

# Recommended
ALT_AGI_LOG_LEVEL=INFO
ALT_AGI_SEC_EDGAR_USER_AGENT=YourApp contact@example.com
ALT_AGI_API_URL=https://agi.your-domain.example.com

# Optional — external data sources
# MARKETAUX_API_TOKEN=<your marketaux key>
# ALT_AGI_BACKEND_BASE_URL=http://alt-backend:8000
# ALT_AGI_BACKEND_READ_TOKEN=<your backend read token>

# Optional — pipeline
# ALT_AGI_PIPELINE_ENABLED=true
# ALT_AGI_PIPELINE_INSTALLATION_ID=prod-runner-01
# ALT_AGI_LLM_PROVIDER=openai
# ALT_AGI_LLM_API_URL=https://api.openai.com/v1
# ALT_AGI_LLM_API_KEY=<your openai key>
# ALT_AGI_LLM_MODEL=gpt-4o
```

> [!CAUTION]
> Never commit `ALT_AGI_API_TOKEN` or any secret to git. Use a `.env` file (add `.env` to `.gitignore`) or a secrets manager. Rotating a leaked token requires a service restart.

**Security:** Never commit `.env` to git. Add `.env` to `.gitignore`.

## Next steps

- [Production Deployment](../deployment/production.md) — Podman Compose runbook with TLS and volume setup
- [Error Codes](error-codes.md) — HTTP status codes and validation error formats
- [Monitoring](../deployment/monitoring.md) — Prometheus scrape config uses the API token for authentication
