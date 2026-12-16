"""Unit tests for pipeline runner: auto-import window guard and LLM prompt enrichment."""
import asyncio
import json
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import alt_agi.pipeline.runner as runner_mod


# ── _trigger_llm_enhancement (alias: _trigger_hermes_enhancement) ────────────

def _make_llm_response(content: str) -> dict:
    """Construct an OpenAI-compatible chat/completions response dict."""
    return {"choices": [{"message": {"content": content}}]}


def _mock_http_client():
    """Return (mock_client, mock_get_resp, mock_post_resp) for patching httpx.AsyncClient."""
    # Responses are plain MagicMock — they are not awaitable; only the client calls are async
    get_resp = MagicMock()
    get_resp.status_code = 200
    get_resp.json.return_value = {
        "items": [{
            "intelligence_id": "det-regime-001",
            "model_id": "deterministic",
        }]
    }

    post_resp = MagicMock()
    post_resp.status_code = 201
    post_resp.json.return_value = {"created": True}

    mock_client = MagicMock()
    mock_client.get = AsyncMock(return_value=get_resp)
    mock_client.post = AsyncMock(return_value=post_resp)
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=False)
    return mock_client, get_resp, post_resp


_VALID_REGIME_JSON = json.dumps({
    "direction": "BULLISH",
    "structure": "TRENDING",
    "volatility": "NORMAL",
    "methodology_id": "llm-market-regime-v1",
    "methodology_version": "1.0.0",
    "observation_window_days": 10,
    "quantitative_features": {"spy_vol": "0.14"},
    "evidence_ids": ["ev-regime-llm-2024-01-02"],
})

_VALID_CATALYST_JSON = json.dumps({
    "catalysts": [{
        "symbol": "AAPL",
        "status": "CONFIRMED",
        "category": "EARNINGS",
        "publication_time": "2024-01-02T09:00:00Z",
        "availability_time": "2024-01-02T09:00:00Z",
        "source_reference": "https://sec.gov/8-K",
        "factual_summary": "AAPL beat earnings estimates",
        "evidence_ids": ["ev-catalyst-llm-2024-01-02"],
    }],
})

_VALID_RANKING_JSON = json.dumps({
    "candidate_snapshot_id": "snap123",
    "candidate_content_digest": "abc123",
    "ranking_method_id": "llm-contextual-ranking-v1",
    "ranking_method_version": "1.0.0",
    "feature_definition_version": "1.0.0",
    "completeness": "COMPLETE",
    "rankings": [
        {
            "symbol": "AAPL",
            "baseline_rank": 1,
            "contextual_rank": 1,
            "feature_contributions": {"catalyst_boost": 0.25},
            "evidence_ids": ["ev-ranking-llm-2024-01-02"],
        },
        {
            "symbol": "TSLA",
            "baseline_rank": 2,
            "contextual_rank": 2,
            "feature_contributions": {"catalyst_boost": 0.0},
            "evidence_ids": ["ev-ranking-llm-2024-01-02"],
        },
    ],
})


def test_llm_enhancement_publishes_three_intelligence_records():
    """LLM enhancement fetches data, calls LLM 3×, and publishes 3 intelligence records."""
    from alt_agi.pipeline.runner import _trigger_llm_enhancement

    candidates = [
        {"symbol": "AAPL", "relative_volume": "3.5"},
        {"symbol": "TSLA", "relative_volume": "2.1"},
    ]

    llm_responses = [
        _make_llm_response(_VALID_REGIME_JSON),
        _make_llm_response(_VALID_CATALYST_JSON),
        _make_llm_response(_VALID_RANKING_JSON),
    ]
    call_idx = [0]

    async def _fake_call_llm(base_url, api_key, model, prompt, timeout=120, system_prompt=None):
        resp = llm_responses[call_idx[0]]
        call_idx[0] += 1
        return resp

    mock_client, _, _ = _mock_http_client()

    async def run():
        with patch("alt_agi.pipeline.runner.settings") as mock_s, \
             patch("alt_agi.adapters.llm_provider.resolve_llm_config",
                   return_value=("http://hermes", "key", "hermes")), \
             patch("alt_agi.pipeline.runner.httpx.AsyncClient",
                   return_value=mock_client), \
             patch("alt_agi.pipeline.runner.call_llm", side_effect=_fake_call_llm):
            mock_s.LLM_PROVIDER = "hermes"
            mock_s.LLM_API_URL = "http://hermes"
            mock_s.LLM_API_KEY = "key"
            mock_s.LLM_MODEL = "hermes"
            mock_s.PIPELINE_HERMES_URL = ""
            mock_s.PIPELINE_HERMES_API_KEY = ""
            mock_s.PIPELINE_INSTALLATION_ID = "pipeline-test"
            mock_s.ENVIRONMENT = "test"
            mock_s.API_URL = "http://alt-agi:8090"
            mock_s.API_TOKEN = "tok"
            await _trigger_llm_enhancement(
                "snap123", "2024-01-02", "ALT-ORB-01",
                candidates=candidates, base_url="http://alt-agi:8090",
            )

    asyncio.run(run())
    # Three LLM calls must have been made
    assert call_idx[0] == 3, f"Expected 3 LLM calls, got {call_idx[0]}"
    # Three intelligence record POSTs must have been made
    post_calls = mock_client.post.call_args_list
    assert len(post_calls) == 3, f"Expected 3 intelligence POSTs, got {len(post_calls)}"
    # Verify skill names in published records
    published_skills = [
        c.kwargs["json"]["skill_name"] if "json" in c.kwargs
        else c.args[1]["skill_name"] if len(c.args) > 1 else None
        for c in post_calls
    ]
    # Fallback: check the json kwarg on each call
    published_skills = []
    for c in post_calls:
        body = c.kwargs.get("json") or (c.args[1] if len(c.args) > 1 else {})
        published_skills.append(body.get("skill_name", ""))
    assert "market-regime" in published_skills
    assert "catalyst-research" in published_skills
    assert "opportunity-ranking" in published_skills


def test_llm_enhancement_user_prompts_contain_expected_content():
    """User prompts sent to call_llm include symbols and session-relevant content."""
    from alt_agi.pipeline.runner import _trigger_llm_enhancement

    candidates = [
        {"symbol": "AAPL", "relative_volume": "3.5"},
        {"symbol": "TSLA", "relative_volume": "2.1"},
    ]
    captured_prompts: list[str] = []
    captured_system_prompts: list[str] = []

    llm_responses = [
        _make_llm_response(_VALID_REGIME_JSON),
        _make_llm_response(_VALID_CATALYST_JSON),
        _make_llm_response(_VALID_RANKING_JSON),
    ]
    call_idx = [0]

    async def _fake_call_llm(base_url, api_key, model, prompt, timeout=120, system_prompt=None):
        captured_prompts.append(prompt)
        captured_system_prompts.append(system_prompt or "")
        resp = llm_responses[call_idx[0]]
        call_idx[0] += 1
        return resp

    mock_client, _, _ = _mock_http_client()

    async def run():
        with patch("alt_agi.pipeline.runner.settings") as mock_s, \
             patch("alt_agi.adapters.llm_provider.resolve_llm_config",
                   return_value=("http://hermes", "key", "hermes")), \
             patch("alt_agi.pipeline.runner.httpx.AsyncClient",
                   return_value=mock_client), \
             patch("alt_agi.pipeline.runner.call_llm", side_effect=_fake_call_llm):
            mock_s.LLM_PROVIDER = "hermes"
            mock_s.LLM_API_URL = "http://hermes"
            mock_s.LLM_API_KEY = "key"
            mock_s.LLM_MODEL = "hermes"
            mock_s.PIPELINE_HERMES_URL = ""
            mock_s.PIPELINE_HERMES_API_KEY = ""
            mock_s.PIPELINE_INSTALLATION_ID = "pipeline-test"
            mock_s.ENVIRONMENT = "test"
            mock_s.API_URL = "http://alt-agi:8090"
            mock_s.API_TOKEN = "tok"
            await _trigger_llm_enhancement(
                "snap123", "2024-01-02", "ALT-ORB-01",
                candidates=candidates, base_url="http://alt-agi:8090",
            )

    asyncio.run(run())
    assert len(captured_prompts) == 3
    combined = " ".join(captured_prompts)
    assert "AAPL" in combined
    assert "TSLA" in combined
    assert "2024-01-02" in combined
    # System prompts should reference the skill domains
    combined_sys = " ".join(captured_system_prompts)
    assert "regime" in combined_sys.lower() or "market" in combined_sys.lower()
    assert "catalyst" in combined_sys.lower()
    assert "rank" in combined_sys.lower()


def test_llm_enhancement_no_candidates_does_not_crash():
    """_trigger_llm_enhancement works with empty candidate list (catalyst + ranking skip gracefully)."""
    from alt_agi.pipeline.runner import _trigger_llm_enhancement

    llm_responses = [_make_llm_response(_VALID_REGIME_JSON)]
    call_idx = [0]

    async def _fake_call_llm(base_url, api_key, model, prompt, timeout=120, system_prompt=None):
        resp = llm_responses[min(call_idx[0], len(llm_responses) - 1)]
        call_idx[0] += 1
        return resp

    mock_client, _, _ = _mock_http_client()

    async def run():
        with patch("alt_agi.pipeline.runner.settings") as mock_s, \
             patch("alt_agi.adapters.llm_provider.resolve_llm_config",
                   return_value=("http://hermes", "key", "hermes")), \
             patch("alt_agi.pipeline.runner.httpx.AsyncClient",
                   return_value=mock_client), \
             patch("alt_agi.pipeline.runner.call_llm", side_effect=_fake_call_llm):
            mock_s.LLM_PROVIDER = "hermes"
            mock_s.LLM_API_URL = "http://hermes"
            mock_s.LLM_API_KEY = "key"
            mock_s.LLM_MODEL = "hermes"
            mock_s.PIPELINE_HERMES_URL = ""
            mock_s.PIPELINE_HERMES_API_KEY = ""
            mock_s.PIPELINE_INSTALLATION_ID = "pipeline-test"
            mock_s.ENVIRONMENT = "test"
            mock_s.API_URL = "http://alt-agi:8090"
            mock_s.API_TOKEN = "tok"
            await _trigger_llm_enhancement("snap123", "2024-01-02", "ALT-ORB-01")

    asyncio.run(run())  # must not raise


def test_llm_enhancement_skips_when_no_url():
    """_trigger_llm_enhancement is a no-op when LLM base URL is empty."""
    from alt_agi.pipeline.runner import _trigger_llm_enhancement

    call_count: list[int] = []

    async def _fake_call_llm(*args, **kwargs):
        call_count.append(1)

    async def run():
        with patch("alt_agi.adapters.llm_provider.resolve_llm_config",
                   return_value=("", "", "")), \
             patch("alt_agi.pipeline.runner.call_llm", side_effect=_fake_call_llm):
            await _trigger_llm_enhancement("snap", "2024-01-02", "ALT-ORB-01")

    asyncio.run(run())
    assert call_count == [], "call_llm must not be called when base_url is empty"


def test_llm_enhancement_skips_on_llm_error():
    """A single LLM failure does not crash the whole enhancement; remaining skills still attempt."""
    from alt_agi.pipeline.runner import _trigger_llm_enhancement

    candidates = [{"symbol": "AAPL"}]
    call_count: list[int] = []

    async def _fake_call_llm(base_url, api_key, model, prompt, timeout=120, system_prompt=None):
        call_count.append(1)
        raise ConnectionError("LLM unreachable")

    mock_client, _, _ = _mock_http_client()

    async def run():
        with patch("alt_agi.pipeline.runner.settings") as mock_s, \
             patch("alt_agi.adapters.llm_provider.resolve_llm_config",
                   return_value=("http://hermes", "key", "hermes")), \
             patch("alt_agi.pipeline.runner.httpx.AsyncClient",
                   return_value=mock_client), \
             patch("alt_agi.pipeline.runner.call_llm", side_effect=_fake_call_llm):
            mock_s.LLM_PROVIDER = "hermes"
            mock_s.LLM_API_URL = "http://hermes"
            mock_s.LLM_API_KEY = "key"
            mock_s.LLM_MODEL = "hermes"
            mock_s.PIPELINE_HERMES_URL = ""
            mock_s.PIPELINE_HERMES_API_KEY = ""
            mock_s.PIPELINE_INSTALLATION_ID = "pipeline-test"
            mock_s.ENVIRONMENT = "test"
            mock_s.API_URL = "http://alt-agi:8090"
            mock_s.API_TOKEN = "tok"
            await _trigger_llm_enhancement(
                "snap123", "2024-01-02", "ALT-ORB-01",
                candidates=candidates, base_url="http://alt-agi:8090",
            )
        # All three skills attempted despite errors (each has independent try/except)
        assert len(call_count) == 3

    asyncio.run(run())  # must not raise


def test_llm_enhancement_uses_system_prompt():
    """call_llm receives a system_prompt kwarg for each skill."""
    from alt_agi.pipeline.runner import _trigger_llm_enhancement

    received_system_prompts: list[str | None] = []
    llm_responses = [
        _make_llm_response(_VALID_REGIME_JSON),
        _make_llm_response(_VALID_CATALYST_JSON),
        _make_llm_response(_VALID_RANKING_JSON),
    ]
    call_idx = [0]

    async def _fake_call_llm(base_url, api_key, model, prompt, timeout=120, system_prompt=None):
        received_system_prompts.append(system_prompt)
        resp = llm_responses[call_idx[0]]
        call_idx[0] += 1
        return resp

    mock_client, _, _ = _mock_http_client()

    async def run():
        with patch("alt_agi.pipeline.runner.settings") as mock_s, \
             patch("alt_agi.adapters.llm_provider.resolve_llm_config",
                   return_value=("http://hermes", "key", "hermes")), \
             patch("alt_agi.pipeline.runner.httpx.AsyncClient",
                   return_value=mock_client), \
             patch("alt_agi.pipeline.runner.call_llm", side_effect=_fake_call_llm):
            mock_s.LLM_PROVIDER = "hermes"
            mock_s.LLM_API_URL = "http://hermes"
            mock_s.LLM_API_KEY = "key"
            mock_s.LLM_MODEL = "hermes"
            mock_s.PIPELINE_HERMES_URL = ""
            mock_s.PIPELINE_HERMES_API_KEY = ""
            mock_s.PIPELINE_INSTALLATION_ID = "pipeline-test"
            mock_s.ENVIRONMENT = "test"
            mock_s.API_URL = "http://alt-agi:8090"
            mock_s.API_TOKEN = "tok"
            await _trigger_llm_enhancement(
                "snap123", "2024-01-02", "ALT-ORB-01",
                candidates=[{"symbol": "AAPL"}],
                base_url="http://alt-agi:8090",
            )

    asyncio.run(run())
    # All three calls must have received a non-empty system prompt
    assert len(received_system_prompts) == 3
    assert all(sp for sp in received_system_prompts), "Every LLM call must have a system prompt"


def test_llm_enhancement_supersedes_id_fetched():
    """The enhancement fetches the deterministic record ID and passes it as supersedes_id."""
    from alt_agi.pipeline.runner import _trigger_llm_enhancement

    mock_client, get_resp, post_resp = _mock_http_client()
    get_resp.json.return_value = {
        "items": [{
            "intelligence_id": "intel-det-regime-2024-01-02",
            "model_id": "deterministic",
        }]
    }

    llm_responses = [
        _make_llm_response(_VALID_REGIME_JSON),
        _make_llm_response(_VALID_CATALYST_JSON),
        _make_llm_response(_VALID_RANKING_JSON),
    ]
    call_idx = [0]

    async def _fake_call_llm(base_url, api_key, model, prompt, timeout=120, system_prompt=None):
        resp = llm_responses[call_idx[0]]
        call_idx[0] += 1
        return resp

    async def run():
        with patch("alt_agi.pipeline.runner.settings") as mock_s, \
             patch("alt_agi.adapters.llm_provider.resolve_llm_config",
                   return_value=("http://hermes", "key", "hermes")), \
             patch("alt_agi.pipeline.runner.httpx.AsyncClient",
                   return_value=mock_client), \
             patch("alt_agi.pipeline.runner.call_llm", side_effect=_fake_call_llm):
            mock_s.LLM_PROVIDER = "hermes"
            mock_s.LLM_API_URL = "http://hermes"
            mock_s.LLM_API_KEY = "key"
            mock_s.LLM_MODEL = "hermes"
            mock_s.PIPELINE_HERMES_URL = ""
            mock_s.PIPELINE_HERMES_API_KEY = ""
            mock_s.PIPELINE_INSTALLATION_ID = "pipeline-test"
            mock_s.ENVIRONMENT = "test"
            mock_s.API_URL = "http://alt-agi:8090"
            mock_s.API_TOKEN = "tok"
            await _trigger_llm_enhancement(
                "snap123", "2024-01-02", "ALT-ORB-01",
                candidates=[{"symbol": "AAPL"}],
                base_url="http://alt-agi:8090",
            )

    asyncio.run(run())
    # Verify the first POST includes supersedes_id = the fetched deterministic record
    first_post = mock_client.post.call_args_list[0]
    body = first_post.kwargs.get("json") or (first_post.args[1] if len(first_post.args) > 1 else {})
    assert body.get("supersedes_id") == "intel-det-regime-2024-01-02"


def test_llm_enhancement_strips_markdown_json():
    """_extract_llm_json handles LLM responses wrapped in ```json ... ``` fences."""
    from alt_agi.pipeline.runner import _extract_llm_json

    wrapped = f"```json\n{_VALID_REGIME_JSON}\n```"
    result = _extract_llm_json(wrapped)
    assert result["direction"] == "BULLISH"

    plain = _VALID_REGIME_JSON
    result2 = _extract_llm_json(plain)
    assert result2["volatility"] == "NORMAL"


# ── _auto_import_if_needed ────────────────────────────────────────────────────

def test_auto_import_skips_if_already_done_today():
    """Guard flag prevents duplicate imports for the same session date."""
    runner_mod._last_auto_import_date = "2024-01-02"

    async def run():
        with patch("alt_agi.pipeline.runner.settings") as mock_s:
            mock_s.BACKEND_BASE_URL = "http://backend"
            with patch("alt_agi.adapters.backend.BackendAdapter") as mock_cls:
                await runner_mod._auto_import_if_needed("2024-01-02")
                mock_cls.assert_not_called()

    asyncio.run(run())
    runner_mod._last_auto_import_date = None  # restore


def test_auto_import_skips_if_no_backend_url():
    """No-op when BACKEND_BASE_URL is empty."""
    runner_mod._last_auto_import_date = None

    async def run():
        with patch("alt_agi.pipeline.runner.settings") as mock_s:
            mock_s.BACKEND_BASE_URL = ""
            with patch("alt_agi.adapters.backend.BackendAdapter") as mock_cls:
                await runner_mod._auto_import_if_needed("2024-01-02")
                mock_cls.assert_not_called()

    asyncio.run(run())


def test_auto_import_skips_outside_window():
    """No-op when current ET time is outside 09:35–09:40 window."""
    runner_mod._last_auto_import_date = None

    async def run():
        with patch("alt_agi.pipeline.runner.settings") as mock_s:
            mock_s.BACKEND_BASE_URL = "http://backend"
            from zoneinfo import ZoneInfo
            ET = ZoneInfo("America/New_York")
            fake_et = datetime(2024, 1, 2, 8, 0, 0, tzinfo=ET)  # 08:00 ET — outside window
            with patch("alt_agi.pipeline.runner.datetime") as mock_dt:
                mock_dt.now.return_value = fake_et
                with patch("alt_agi.adapters.backend.BackendAdapter") as mock_cls:
                    await runner_mod._auto_import_if_needed("2024-01-02")
                    mock_cls.assert_not_called()

    asyncio.run(run())
