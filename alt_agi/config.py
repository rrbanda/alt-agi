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
