"""Extractors group: LLM extractors (alt_agi/extractors).

Schema-constrained classification of point-in-time text (8-K items, headlines) recorded
as SHADOW features on catalyst items. Never changes deterministic status/boost. See
docs/concepts/extractors.md.
"""

from __future__ import annotations

from pydantic import BaseModel, Field, SecretStr

from alt_agi.config._types import CsvNames, OptionalUrl


class ExtractorSettings(BaseModel):
    EXTRACTOR_ENABLED: bool = False  # must explicitly opt in
    EXTRACTOR_PROVIDER: str = "openai"  # "openai" (any OpenAI-compatible endpoint) | "nemotron"
    EXTRACTOR_URL: OptionalUrl = ""  # base URL, e.g. https://api.example.com/v1
    EXTRACTOR_API_KEY: SecretStr = SecretStr("")  # bearer token for the endpoint (never logged/recorded)
    EXTRACTOR_MODEL: str = ""  # pinned model id/version, e.g. "gpt-4.1-2025-04-14"
    EXTRACTOR_TIMEOUT: float = Field(default=8.0, gt=0)  # hard per-call wall-clock timeout (seconds)
    EXTRACTOR_RESPONSE_FORMAT: str = "json_schema"  # json_schema | json_object | none
    EXTRACTOR_SEED: int | None = 7  # fixed seed where the provider supports it
    EXTRACTOR_MAX_TOKENS: int = Field(default=600, ge=1)
    EXTRACTOR_BUDGET_SECONDS: float = Field(default=20.0, gt=0)  # total wall-clock per catalyst-research run
    EXTRACTOR_MAX_CONCURRENCY: int = Field(default=4, ge=1)
    EXTRACTOR_PIPELINE_TASKS: CsvNames = "catalyst_classification,dilution_detection"
    EXTRACTOR_CACHE_TTL_SECONDS: int = Field(default=43200, ge=0)  # reuse a valid result for identical inputs (12h)
