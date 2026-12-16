from __future__ import annotations

import os

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# Tokens that have appeared in checked-in compose files / docs. Production refuses them.
KNOWN_DEFAULT_TOKENS: frozenset[str] = frozenset({
    "altagi-dev-token",
    "changeme",
    "change-me",
    "placeholder-set-agent-api-key",
    "your-alt-agi-token",
    "<your-alt-agi-token>",
    "test",
    "token",
    "secret",
})


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ALT_AGI_", env_file=".env", extra="ignore")

    ENVIRONMENT: str = "development"
    HOST: str = "0.0.0.0"
    PORT: int = 8090
    DB_PATH: str = "/data/intelligence.duckdb"
    # Legacy single shared token — full (admin) access. Deprecated: use API_TOKENS.
    API_TOKEN: str = ""
    # Scoped tokens (JSON list). Each entry: {"name": str, "scopes": ["read"|"write"|"admin"],
    # and exactly one of "token" (plaintext) or "token_sha256" (hex digest, preferred)}.
    # Scopes are hierarchical: admin ⊇ write ⊇ read.
    API_TOKENS: str = ""
    # Token the in-process pipeline uses to call this API (needs write). Falls back to API_TOKEN.
    PIPELINE_API_TOKEN: str = ""
    # Principal names (from ALT_AGI_API_TOKENS) allowed to publish model_id="deterministic".
    # Consumers treat deterministic records as the decision of record, so the claim must
    # be tied to the pipeline's identity rather than asserted by any writer.
    DETERMINISTIC_PRODUCERS: str = "pipeline,legacy-api-token,anonymous-test"
    API_URL: str = "http://localhost:8090"
    BACKEND_BASE_URL: str = ""
    BACKEND_READ_TOKEN: str = ""
    HTTP_TIMEOUT_SECONDS: float = 15.0
    LOG_LEVEL: str = "INFO"
    # Canonical names carry the ALT_AGI_ prefix; the unprefixed names are accepted for
    # backwards compatibility with older compose files.
    MARKETAUX_API_TOKEN: str = Field(
        default="",
        validation_alias=AliasChoices("ALT_AGI_MARKETAUX_API_TOKEN", "MARKETAUX_API_TOKEN"),
    )
    SEC_EDGAR_USER_AGENT: str = Field(
        default="",
        validation_alias=AliasChoices("ALT_AGI_SEC_EDGAR_USER_AGENT", "SEC_EDGAR_USER_AGENT"),
    )
    # BLS rejects anonymous scripted clients; its policy asks for a User-Agent with contact
    # details. Used for the BLS release-schedule iCal (CPI/PPI/NFP dates in EventCalendar).
    # Falls back to SEC_EDGAR_USER_AGENT; when both are empty the BLS source is skipped.
    BLS_USER_AGENT: str = ""
    YAHOO_TIMEOUT_SECONDS: float = 10.0       # per-request timeout for yfinance history() calls

    # /metrics exposure: false (default) = requires a read-scope token; true = unauthenticated
    # (only for a scraper on a trusted network — the port is bound to 127.0.0.1 in kube).
    METRICS_PUBLIC: bool = False
    # Interactive API docs (/docs, /redoc, /openapi.json). They describe the API surface but
    # expose no data; disable on internet-reachable deployments.
    DOCS_ENABLED: bool = True

    # Rate limits protect UPSTREAM providers (Yahoo/SEC ban abusive IPs), not alt-agi itself.
    # Per authenticated principal, moving window, "limits" syntax (e.g. "300/minute").
    RATE_LIMIT_ENABLED: bool = True
    RATE_LIMIT_MARKET_DATA: str = "300/minute"       # /v1/market-data/* (cached 5 min upstream)
    RATE_LIMIT_HEAVY_ANALYTICS: str = "60/minute"    # POST /v1/analytics/performance (GARCH)

    # Backups — DuckDB EXPORT DATABASE into timestamped dirs on the data volume.
    BACKUP_DIR: str = "/data/backups"
    BACKUP_RETENTION_COUNT: int = 7
    BACKUP_SCHEDULE_ENABLED: bool = True
    BACKUP_SCHEDULE_TIME_ET: str = "16:30"      # daily, after the 16:00 ET close (trading days)

    # Data retention windows (days). Set to 0 to disable category from automatic purge.
    INTEL_RETENTION_DAYS: int = 90       # operational intelligence eligible for purge after this
    SNAPSHOT_RETENTION_DAYS: int = 90    # operational snapshots eligible for purge after this
    FIXTURE_RETENTION_DAYS: int = 7      # SYNTHETIC_FIXTURE / QUARANTINED_FIXTURE purge window
    DB_ALERT_ROW_THRESHOLD: int = 100000 # log WARNING when any single table exceeds this count

    # Autonomous pre-session pipeline
    PIPELINE_ENABLED: bool = False             # must explicitly opt in
    PIPELINE_POLL_INTERVAL_SECONDS: int = 30   # how often to check for unprocessed snapshots
    PIPELINE_MAX_RUNTIME_SECONDS: int = 90     # circuit breaker — abort if skill chain exceeds this
    PIPELINE_INSTALLATION_ID: str = "pipeline-runner-01"  # installation_id for pipeline-published records
    PIPELINE_NEMOTRON_URL: str = ""            # Nemotron 3.5 Decision base URL (ALT_AGI_PIPELINE_NEMOTRON_URL)
    PIPELINE_NEMOTRON_CONFIDENCE_THRESHOLD: float = 0.75  # minimum confidence to act on Decision result
    # Dedicated thread pool for pipeline skill execution, so hung provider calls can never
    # occupy the default executor used by API request handlers.
    PIPELINE_EXECUTOR_WORKERS: int = 4

    # LLM extractors (alt_agi/extractors) — schema-constrained classification of
    # point-in-time text (8-K items, headlines) recorded as SHADOW features on catalyst
    # items. Never changes deterministic status/boost. See docs/concepts/extractors.md.
    EXTRACTOR_ENABLED: bool = False            # must explicitly opt in
    EXTRACTOR_PROVIDER: str = "openai"         # "openai" (any OpenAI-compatible endpoint) | "nemotron"
    EXTRACTOR_URL: str = ""                    # base URL, e.g. https://api.example.com/v1
    EXTRACTOR_API_KEY: str = ""                # bearer token for the endpoint (never logged/recorded)
    EXTRACTOR_MODEL: str = ""                  # pinned model id/version, e.g. "gpt-4.1-2025-04-14"
    EXTRACTOR_TIMEOUT: float = 8.0             # hard per-call wall-clock timeout (seconds)
    EXTRACTOR_RESPONSE_FORMAT: str = "json_schema"  # json_schema | json_object | none
    EXTRACTOR_SEED: int | None = 7             # fixed seed where the provider supports it
    EXTRACTOR_MAX_TOKENS: int = 600
    EXTRACTOR_BUDGET_SECONDS: float = 20.0     # total wall-clock per catalyst-research run
    EXTRACTOR_MAX_CONCURRENCY: int = 4
    EXTRACTOR_PIPELINE_TASKS: str = "catalyst_classification,dilution_detection"
    EXTRACTOR_CACHE_TTL_SECONDS: int = 43200   # reuse a valid result for identical inputs (12h)

    # Agent harness — pluggable tier-2 intelligence via any OpenAI-compatible agent gateway.
    # Set AGENT_URL to enable the agent tier. The agent auto-loads SKILL.md files from its
    # external_dirs and executes them via its terminal tool (Python + httpx calls to alt-agi).
    AGENT_URL: str = ""                       # ALT_AGI_AGENT_URL — agent gateway endpoint
    AGENT_API_KEY: str = ""                   # ALT_AGI_AGENT_API_KEY — bearer token for agent gateway
    AGENT_MODEL: str = "hermes-agent"         # model name the gateway exposes (e.g. "hermes-agent")
    AGENT_INVOCATION_MODE: str = "async"      # "async" (POST /v1/runs + SSE) or "sync" (POST /v1/chat/completions)
    AGENT_COMPLETIONS_PATH: str = "/v1/chat/completions"  # sync path (per contracts/agent-harness-api.yaml)
    AGENT_RUNS_PATH: str = "/v1/runs"         # async path (per contracts/agent-harness-api.yaml)

    # CORS — origins allowed to call the API from a browser
    # Comma-separated list, e.g. "http://localhost:3000,https://dashboard.example.com"
    # Empty string blocks all cross-origin requests (safe default for production).
    # "*" permits any origin (acceptable for local dev only).
    CORS_ORIGINS: str = ""

    @property
    def require_auth(self) -> bool:
        return self.ENVIRONMENT not in ("test", "fixture")

    @property
    def pipeline_token(self) -> str:
        return self.PIPELINE_API_TOKEN or self.API_TOKEN

    @property
    def db_url(self) -> str:
        path = self.DB_PATH
        if path == ":memory:" or path.startswith("/"):
            return path
        return os.path.abspath(path)

    @property
    def is_test(self) -> bool:
        return self.ENVIRONMENT in ("test", "fixture")

    # Intelligence consumer mode documentation:
    # ALT_AGI_CONSUMER_MODE in alt-backend:
    #   disabled     — no intelligence, baseline orders (default)
    #   shadow       — intelligence evaluated, baseline submitted, counterfactual logged
    #   active_paper — intelligence-adjusted quantity submitted to Paper broker
    #                  LIVE_EXECUTION_ENABLED must remain False


settings = Settings()
