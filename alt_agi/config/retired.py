"""Env vars of removed settings.

Still accepted (ignored) so existing deployments keep starting; startup logs a note when
one is set (``main._note_retired_env_vars``).
"""

from __future__ import annotations

RETIRED_ENV_VARS: tuple[str, ...] = (
    "ALT_AGI_AGENT_DAILY_TOKEN_BUDGET",  # daily token budget — removed (no budget)
    "ALT_AGI_AGENT_MAX_TOKENS_PER_RUN",  # per-run over_token_cap flag — removed
    # No direct LLM calls from alt-agi: the shadow LLM extractors and the Nemotron
    # Decision catalyst classifier were removed (LLM work runs in the agent harness).
    "ALT_AGI_EXTRACTOR_ENABLED",
    "ALT_AGI_EXTRACTOR_PROVIDER",
    "ALT_AGI_EXTRACTOR_URL",
    "ALT_AGI_EXTRACTOR_API_KEY",
    "ALT_AGI_EXTRACTOR_MODEL",
    "ALT_AGI_EXTRACTOR_TIMEOUT",
    "ALT_AGI_EXTRACTOR_RESPONSE_FORMAT",
    "ALT_AGI_EXTRACTOR_SEED",
    "ALT_AGI_EXTRACTOR_MAX_TOKENS",
    "ALT_AGI_EXTRACTOR_BUDGET_SECONDS",
    "ALT_AGI_EXTRACTOR_MAX_CONCURRENCY",
    "ALT_AGI_EXTRACTOR_PIPELINE_TASKS",
    "ALT_AGI_EXTRACTOR_CACHE_TTL_SECONDS",
    "ALT_AGI_PIPELINE_NEMOTRON_URL",
    "ALT_AGI_PIPELINE_NEMOTRON_CONFIDENCE_THRESHOLD",
)
