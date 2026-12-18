"""Server group: process identity, HTTP surface, request limits and rate limits."""

from __future__ import annotations

from pydantic import BaseModel, Field

from alt_agi.config._types import CsvOrigins, OptionalUrl


class ServerSettings(BaseModel):
    ENVIRONMENT: str = "development"
    HOST: str = "0.0.0.0"
    PORT: int = Field(default=8090, ge=1, le=65535)
    API_URL: OptionalUrl = "http://localhost:8090"
    HTTP_TIMEOUT_SECONDS: float = Field(default=15.0, gt=0)
    LOG_LEVEL: str = "INFO"

    # /metrics exposure: false (default) = requires a read-scope token; true = unauthenticated
    # (only for a scraper on a trusted network — the port is bound to 127.0.0.1 in kube).
    METRICS_PUBLIC: bool = False
    # Interactive API docs (/docs, /redoc, /openapi.json). They describe the API surface but
    # expose no data; disable on internet-reachable deployments.
    DOCS_ENABLED: bool = True

    # Rate limits protect UPSTREAM providers (Yahoo/SEC ban abusive IPs), not alt-agi itself.
    # Per authenticated principal, moving window, "limits" syntax (e.g. "300/minute").
    RATE_LIMIT_ENABLED: bool = True
    RATE_LIMIT_MARKET_DATA: str = "300/minute"  # /v1/market-data/* (cached 5 min upstream)
    RATE_LIMIT_HEAVY_ANALYTICS: str = "60/minute"  # POST /v1/analytics/performance (GARCH)
    # Per-principal rate limit on /mcp (same moving-window syntax as the market-data limit).
    RATE_LIMIT_MCP: str = "300/minute"
    # Per-principal limit on /v1/ops/alerts* (webhook, worker, list).
    RATE_LIMIT_OPS_ALERTS: str = "300/minute"
    RATE_LIMIT_COPILOT: str = "10/hour"

    # Request body limits (bytes; 413 above). LARGE applies to the endpoints that carry
    # bulk observations / backtest series: POST /v1/snapshots, POST /v1/intelligence,
    # PUT /v1/experiments/catalog, POST /v1/experiments/{id}/runner-result and /results.
    MAX_REQUEST_BODY_BYTES: int = Field(default=2 * 1024 * 1024, ge=1024)
    MAX_LARGE_REQUEST_BODY_BYTES: int = Field(default=32 * 1024 * 1024, ge=1024)

    # CORS — origins allowed to call the API from a browser
    # Comma-separated list, e.g. "http://localhost:3000,https://dashboard.example.com"
    # Empty string blocks all cross-origin requests (safe default for production).
    # "*" permits any origin (acceptable for local dev only).
    CORS_ORIGINS: CsvOrigins = ""

    @property
    def require_auth(self) -> bool:
        return self.ENVIRONMENT not in ("test", "fixture")

    @property
    def is_test(self) -> bool:
        return self.ENVIRONMENT in ("test", "fixture")
