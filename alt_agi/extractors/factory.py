"""Build backends/extractors from settings."""

from __future__ import annotations

import logging
from typing import Any

from alt_agi.config import secret_value
from alt_agi.extractors.backends import ExtractorBackend, NemotronBackend, OpenAICompatibleBackend
from alt_agi.extractors.extractor import Extractor
from alt_agi.extractors.recorder import HttpRunRecorder, RunRecorder

logger = logging.getLogger(__name__)


class ExtractorConfigError(ValueError):
    pass


def build_backend(settings: Any) -> ExtractorBackend:
    provider = (settings.EXTRACTOR_PROVIDER or "openai").lower()
    if provider == "nemotron":
        from alt_agi.adapters.nemotron_decision import NemotronDecisionAdapter  # noqa: PLC0415

        url = settings.EXTRACTOR_URL or settings.PIPELINE_NEMOTRON_URL
        if not url:
            raise ExtractorConfigError("EXTRACTOR_PROVIDER=nemotron needs EXTRACTOR_URL or PIPELINE_NEMOTRON_URL")
        adapter = NemotronDecisionAdapter(base_url=url, timeout=settings.EXTRACTOR_TIMEOUT)
        return NemotronBackend(adapter, model=settings.EXTRACTOR_MODEL or "nemotron-3.5-decision-8b")
    if provider == "openai":
        if not settings.EXTRACTOR_URL or not settings.EXTRACTOR_MODEL:
            raise ExtractorConfigError("EXTRACTOR_PROVIDER=openai needs EXTRACTOR_URL and EXTRACTOR_MODEL")
        return OpenAICompatibleBackend(
            base_url=settings.EXTRACTOR_URL,
            model=settings.EXTRACTOR_MODEL,
            api_key=secret_value(settings.EXTRACTOR_API_KEY),
            response_format=settings.EXTRACTOR_RESPONSE_FORMAT,
            seed=settings.EXTRACTOR_SEED,
            max_tokens=settings.EXTRACTOR_MAX_TOKENS,
        )
    raise ExtractorConfigError(f"unknown EXTRACTOR_PROVIDER {provider!r}")


def build_extractor(settings: Any, recorder: RunRecorder | None) -> Extractor:
    return Extractor(
        build_backend(settings),
        recorder=recorder,
        timeout=settings.EXTRACTOR_TIMEOUT,
        cache_ttl_seconds=settings.EXTRACTOR_CACHE_TTL_SECONDS,
    )


def build_pipeline_extractor(
    base_url: str, token: str, settings: Any | None = None, recorder: RunRecorder | None = None
) -> Extractor | None:
    """Extractor for the in-process pipeline, or None when disabled/misconfigured.

    ``recorder`` defaults to ``HttpRunRecorder`` (the pipeline passes the one matching
    ``PIPELINE_TRANSPORT``). Misconfiguration is logged and disables the feature (fail open): the deterministic
    pipeline must never stop because the shadow LLM tier is mis-set.
    """
    if settings is None:
        from alt_agi.config import settings as _s  # noqa: PLC0415

        settings = _s
    if not settings.EXTRACTOR_ENABLED:
        return None
    try:
        return build_extractor(settings, recorder or HttpRunRecorder(base_url, token))
    except ExtractorConfigError as exc:
        logger.error("extractor: disabled — %s", exc)
        return None
