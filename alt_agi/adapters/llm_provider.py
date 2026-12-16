"""LLM provider adapter — decouples the pipeline from Hermes.

Supported providers:
    hermes    — NousResearch hermes-agent (OpenAI-compatible chat/completions)
    openai    — OpenAI API (gpt-4o, gpt-4o-mini, etc.)
    anthropic — Anthropic Claude API (claude-* models) via OpenAI-compat shim
    ollama    — Local Ollama (http://localhost:11434)

All providers use the OpenAI chat/completions JSON format.
Provider-specific defaults are overridden by ALT_AGI_LLM_API_URL and ALT_AGI_LLM_API_KEY.
"""
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

_PROVIDER_DEFAULTS: dict[str, dict[str, str]] = {
    "hermes": {
        "url_env": "ALT_AGI_PIPELINE_HERMES_URL",
        "key_env": "ALT_AGI_PIPELINE_HERMES_API_KEY",
        "model": "hermes",
    },
    "openai": {
        "url": "https://api.openai.com/v1",
        "model": "gpt-4o",
    },
    "anthropic": {
        # Anthropic supports OpenAI-compat via SDK shim; use direct API instead
        "url": "https://api.anthropic.com/v1",
        "model": "claude-sonnet-4-5",
    },
    "ollama": {
        "url": "http://localhost:11434/v1",
        "model": "llama3",
    },
}


def resolve_llm_config(settings) -> tuple[str, str, str]:
    """Return (base_url, api_key, model) for the configured LLM provider.

    Priority: ALT_AGI_LLM_API_URL > provider default URL.
    """
    provider = (settings.LLM_PROVIDER or "hermes").lower()
    defaults = _PROVIDER_DEFAULTS.get(provider, _PROVIDER_DEFAULTS["hermes"])

    # URL resolution
    if settings.LLM_API_URL:
        base_url = settings.LLM_API_URL
    elif provider == "hermes":
        base_url = settings.PIPELINE_HERMES_URL
    else:
        base_url = defaults.get("url", "")

    # API key resolution
    if settings.LLM_API_KEY:
        api_key = settings.LLM_API_KEY
    elif provider == "hermes":
        api_key = settings.PIPELINE_HERMES_API_KEY
    else:
        api_key = ""

    # Model resolution
    model = settings.LLM_MODEL or defaults.get("model", provider)

    return base_url, api_key, model


async def call_llm(
    base_url: str,
    api_key: str,
    model: str,
    prompt: str,
    timeout: float = 120,
    system_prompt: str | None = None,
) -> dict:
    """POST a prompt to the chat/completions endpoint.

    Returns the full response dict. Raises on HTTP error.
    Compatible with OpenAI, Hermes, Anthropic (via shim), and Ollama.
    """
    import httpx  # noqa: PLC0415

    hdrs: dict[str, str] = {"Content-Type": "application/json"}
    if api_key:
        hdrs["Authorization"] = f"Bearer {api_key}"

    messages: list[dict[str, str]] = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": prompt})

    payload = {
        "model": model,
        "messages": messages,
    }

    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.post(
            f"{base_url.rstrip('/')}/chat/completions",
            json=payload,
            headers=hdrs,
        )
        resp.raise_for_status()
        return resp.json()
