"""Unit tests for the agent harness adapter — async SSE runs and sync completions."""
import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


# ── Helpers ───────────────────────────────────────────────────────────────────

def _sse_lines(*events: dict) -> list[str]:
    """Build SSE data lines from event dicts."""
    return [f"data: {json.dumps(e)}" for e in events]


def _make_stream_mock(lines: list[str]):
    """Mock httpx stream context manager that yields SSE lines."""
    async def _aiter_lines():
        for line in lines:
            yield line

    mock_stream = MagicMock()
    mock_stream.aiter_lines = _aiter_lines
    mock_stream.__aenter__ = AsyncMock(return_value=mock_stream)
    mock_stream.__aexit__ = AsyncMock(return_value=False)
    return mock_stream


# ── _invoke_async (POST /v1/runs + SSE) ──────────────────────────────────────

def test_invoke_async_submits_to_runs_endpoint():
    """Async invocation POSTs to /v1/runs and streams events."""
    from alt_agi.adapters.agent_harness import invoke_skill

    post_resp = MagicMock()
    post_resp.status_code = 202
    post_resp.raise_for_status = MagicMock()
    post_resp.json.return_value = {"run_id": "run_abc123", "status": "started"}

    sse_lines = _sse_lines(
        {"type": "tool.started", "tool": "terminal"},
        {"type": "tool.completed", "tool": "terminal"},
        {"type": "run.completed", "output": "market-regime published"},
    )
    stream_mock = _make_stream_mock(sse_lines)

    submitted_urls = []
    submitted_payloads = []

    async def run():
        with patch("alt_agi.adapters.agent_harness.httpx.AsyncClient") as mock_client_cls:
            # First client context = POST /v1/runs
            post_client = MagicMock()
            post_client.post = AsyncMock(return_value=post_resp)
            post_client.__aenter__ = AsyncMock(return_value=post_client)
            post_client.__aexit__ = AsyncMock(return_value=False)

            # Second client context = GET /v1/runs/{id}/events SSE stream
            get_client = MagicMock()
            get_client.stream = MagicMock(return_value=stream_mock)
            get_client.__aenter__ = AsyncMock(return_value=get_client)
            get_client.__aexit__ = AsyncMock(return_value=False)

            mock_client_cls.side_effect = [post_client, get_client]

            result = await invoke_skill(
                agent_url="http://agent:8642",
                api_key="tok",
                skill_name="market-regime",
                args="session=2026-12-15 strategy=ALT-ORB-01",
                mode="async",
            )

            # Capture the POST call
            submitted_urls.append(post_client.post.call_args[0][0])
            submitted_payloads.append(post_client.post.call_args[1]["json"])
            return result

    result = asyncio.run(run())
    assert result["type"] == "run.completed"
    assert submitted_urls[0] == "http://agent:8642/v1/runs"
    assert submitted_payloads[0]["input"].startswith("/market-regime")
    assert "session=2026-12-15" in submitted_payloads[0]["input"]


def test_invoke_async_raises_on_run_failed():
    """run.failed event raises RuntimeError."""
    from alt_agi.adapters.agent_harness import invoke_skill

    post_resp = MagicMock()
    post_resp.raise_for_status = MagicMock()
    post_resp.json.return_value = {"run_id": "run_fail", "status": "started"}

    sse_lines = _sse_lines(
        {"type": "run.failed", "error": "agent ran out of turns"},
    )
    stream_mock = _make_stream_mock(sse_lines)

    async def run():
        with patch("alt_agi.adapters.agent_harness.httpx.AsyncClient") as mock_client_cls:
            post_client = MagicMock()
            post_client.post = AsyncMock(return_value=post_resp)
            post_client.__aenter__ = AsyncMock(return_value=post_client)
            post_client.__aexit__ = AsyncMock(return_value=False)

            get_client = MagicMock()
            get_client.stream = MagicMock(return_value=stream_mock)
            get_client.__aenter__ = AsyncMock(return_value=get_client)
            get_client.__aexit__ = AsyncMock(return_value=False)

            mock_client_cls.side_effect = [post_client, get_client]

            await invoke_skill(
                agent_url="http://agent:8642",
                api_key="tok",
                skill_name="market-regime",
                args="",
                mode="async",
            )

    with pytest.raises(RuntimeError, match="Agent run failed"):
        asyncio.run(run())


def test_invoke_async_ignores_non_terminal_events():
    """Intermediate events (tool.started, message.delta) are logged but not returned."""
    from alt_agi.adapters.agent_harness import invoke_skill

    post_resp = MagicMock()
    post_resp.raise_for_status = MagicMock()
    post_resp.json.return_value = {"run_id": "run_123", "status": "started"}

    sse_lines = _sse_lines(
        {"type": "tool.started", "tool": "terminal"},
        {"type": "message.delta", "content": "Fetching regime data..."},
        {"type": "tool.completed", "tool": "terminal"},
        {"type": "message.delta", "content": "Publishing record..."},
        {"type": "run.completed", "output": "done"},
    )
    stream_mock = _make_stream_mock(sse_lines)

    async def run():
        with patch("alt_agi.adapters.agent_harness.httpx.AsyncClient") as mock_client_cls:
            post_client = MagicMock()
            post_client.post = AsyncMock(return_value=post_resp)
            post_client.__aenter__ = AsyncMock(return_value=post_client)
            post_client.__aexit__ = AsyncMock(return_value=False)

            get_client = MagicMock()
            get_client.stream = MagicMock(return_value=stream_mock)
            get_client.__aenter__ = AsyncMock(return_value=get_client)
            get_client.__aexit__ = AsyncMock(return_value=False)

            mock_client_cls.side_effect = [post_client, get_client]
            return await invoke_skill(
                agent_url="http://agent:8642",
                api_key="tok",
                skill_name="catalyst-research",
                args="",
                mode="async",
            )

    result = asyncio.run(run())
    assert result["type"] == "run.completed"


# ── _invoke_sync (POST /v1/chat/completions) ─────────────────────────────────

def test_invoke_sync_posts_to_completions_endpoint():
    """Sync invocation POSTs to /v1/chat/completions with OpenAI message format."""
    from alt_agi.adapters.agent_harness import invoke_skill

    post_resp = MagicMock()
    post_resp.status_code = 200
    post_resp.raise_for_status = MagicMock()
    post_resp.json.return_value = {
        "choices": [{"message": {"role": "assistant", "content": "ok"}}]
    }

    captured = {}

    async def run():
        with patch("alt_agi.adapters.agent_harness.httpx.AsyncClient") as mock_client_cls:
            client = MagicMock()
            client.post = AsyncMock(return_value=post_resp)
            client.__aenter__ = AsyncMock(return_value=client)
            client.__aexit__ = AsyncMock(return_value=False)
            mock_client_cls.return_value = client

            result = await invoke_skill(
                agent_url="http://agent:8642",
                api_key="tok",
                skill_name="opportunity-ranking",
                args="session=2026-12-15",
                mode="sync",
            )
            captured["url"] = client.post.call_args[0][0]
            captured["body"] = client.post.call_args[1]["json"]
            return result

    result = asyncio.run(run())
    assert captured["url"] == "http://agent:8642/v1/chat/completions"
    assert captured["body"]["messages"][0]["content"].startswith("/opportunity-ranking")
    assert result["choices"][0]["message"]["content"] == "ok"


def test_invoke_skill_uses_configurable_paths():
    """Custom completions and runs paths are forwarded to the HTTP calls."""
    from alt_agi.adapters.agent_harness import invoke_skill

    post_resp = MagicMock()
    post_resp.raise_for_status = MagicMock()
    post_resp.json.return_value = {"choices": [{"message": {"content": "ok"}}]}

    captured_url = []

    async def run():
        with patch("alt_agi.adapters.agent_harness.httpx.AsyncClient") as mock_client_cls:
            client = MagicMock()
            client.post = AsyncMock(return_value=post_resp)
            client.__aenter__ = AsyncMock(return_value=client)
            client.__aexit__ = AsyncMock(return_value=False)
            mock_client_cls.return_value = client

            await invoke_skill(
                agent_url="http://custom-agent:9000",
                api_key="",
                skill_name="market-regime",
                args="",
                mode="sync",
                completions_path="/api/chat",  # custom path
            )
            captured_url.append(client.post.call_args[0][0])

    asyncio.run(run())
    assert captured_url[0] == "http://custom-agent:9000/api/chat"
