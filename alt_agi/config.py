from __future__ import annotations

import os
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ALT_AGI_", env_file=".env", extra="ignore")

    ENVIRONMENT: str = "development"
    HOST: str = "0.0.0.0"
    PORT: int = 8090
    DB_PATH: str = "/data/intelligence.duckdb"
    API_TOKEN: str = ""
    API_URL: str = "http://localhost:8090"
    BACKEND_BASE_URL: str = ""
    BACKEND_READ_TOKEN: str = ""
    HTTP_TIMEOUT_SECONDS: float = 15.0
    LOG_LEVEL: str = "INFO"
    MARKETAUX_API_TOKEN: str = ""
    SEC_EDGAR_USER_AGENT: str = ""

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
