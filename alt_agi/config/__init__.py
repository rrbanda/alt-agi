"""alt-agi settings: one flat ``Settings`` composed of grouped, validated sections.

Every field is still read as ``settings.<FLAT_NAME>`` from ``ALT_AGI_<FLAT_NAME>`` (plus
the documented unprefixed / legacy aliases), with the same defaults and parsing as
before the split. The groups only organise the definitions:

    server       ENVIRONMENT, HOST/PORT, API surface, request + rate limits, CORS
    auth         API tokens (secrets) and every principal → role list (config.roles)
    storage      DuckDB file, backups, scheduled purge, retention windows
    ops          ops-alert lifecycle
    providers    alt-backend reader, Marketaux / SEC / BLS / Yahoo / Polymarket, vetoes
    extractors   LLM extractors (shadow features)
    pipeline     deterministic pre-session pipeline
    agent        advisory agent tier, MCP, evidence ledger, escalation, value, copilot
    experiments  experiment-loop evaluation plan and limits

Secrets (API_TOKEN, API_TOKENS, PIPELINE_API_TOKEN, BACKEND_READ_TOKEN, MARKETAUX_API_TOKEN,
AGENT_API_KEY, EXTRACTOR_API_KEY) are ``SecretStr``: ``repr(settings)``, ``model_dump()``
and log lines show ``**********``; call sites read them with ``.get_secret_value()``.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from alt_agi.config.agent import AgentSettings
from alt_agi.config._types import secret_value
from alt_agi.config.auth import AuthSettings
from alt_agi.config.experiments import ExperimentSettings
from alt_agi.config.extractors import ExtractorSettings
from alt_agi.config.ops import OpsSettings
from alt_agi.config.pipeline import PipelineSettings
from alt_agi.config.providers import ProviderSettings
from alt_agi.config.server import ServerSettings
from alt_agi.config.storage import StorageSettings

__all__ = ["GROUPS", "KNOWN_DEFAULT_TOKENS", "SECRET_FIELDS", "Settings", "secret_value", "settings"]

# Tokens that have appeared in checked-in compose files / docs. Production refuses them.
KNOWN_DEFAULT_TOKENS: frozenset[str] = frozenset(
    {
        "altagi-dev-token",
        "altagi-dev-hermes-token",
        "altagi-dev-hermes-gateway-key",
        "changeme",
        "change-me",
        "placeholder-set-agent-api-key",
        "your-alt-agi-token",
        "<your-alt-agi-token>",
        "test",
        "token",
        "secret",
    }
)

# Section name → the group model defining its fields (documentation / introspection).
GROUPS: dict[str, type[BaseModel]] = {
    "server": ServerSettings,
    "auth": AuthSettings,
    "storage": StorageSettings,
    "ops": OpsSettings,
    "providers": ProviderSettings,
    "extractors": ExtractorSettings,
    "pipeline": PipelineSettings,
    "agent": AgentSettings,
    "experiments": ExperimentSettings,
}


class Settings(
    ServerSettings,
    AuthSettings,
    StorageSettings,
    OpsSettings,
    ProviderSettings,
    ExtractorSettings,
    PipelineSettings,
    AgentSettings,
    ExperimentSettings,
    BaseSettings,
):
    model_config = SettingsConfigDict(env_prefix="ALT_AGI_", env_file=".env", extra="ignore")

    def __setattr__(self, name: str, value: Any) -> None:
        # Runtime overrides (tests, monkeypatch) may assign a plain string to a secret
        # field; keep the field a SecretStr so call sites and repr behave the same.
        if isinstance(value, str) and name in SECRET_FIELDS:
            value = SecretStr(value)
        super().__setattr__(name, value)

    @property
    def agent_required(self) -> bool:
        """AGENT_REQUIRED when set, else true exactly when ENVIRONMENT=production."""
        if self.AGENT_REQUIRED is not None:
            return self.AGENT_REQUIRED
        return self.ENVIRONMENT == "production"

    def group(self, name: str) -> dict[str, Any]:
        """The current values of one section (secrets stay SecretStr)."""
        return {f: getattr(self, f) for f in GROUPS[name].model_fields}

    # Intelligence consumer mode documentation:
    # ALT_AGI_CONSUMER_MODE in alt-backend:
    #   disabled     — no intelligence, baseline orders (default)
    #   shadow       — intelligence evaluated, baseline submitted, counterfactual logged
    #   active_paper — intelligence-adjusted quantity submitted to Paper broker
    #                  LIVE_EXECUTION_ENABLED must remain False


SECRET_FIELDS: frozenset[str] = frozenset(
    name for name, f in Settings.model_fields.items() if f.annotation is SecretStr
)

settings = Settings()
