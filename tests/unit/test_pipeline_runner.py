"""Unit tests for pipeline runner: auto-import window guard and agent tier enhancement."""
import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import alt_agi.pipeline.runner as runner_mod


# ── _trigger_agent_enhancement ───────────────────────────────────────────────

def _mock_invoke_skill_ok():
    """Return an AsyncMock that simulates a successful agent skill invocation."""
    mock = AsyncMock(return_value={"choices": [{"message": {"content": "ok"}}]})
    return mock


def test_agent_enhancement_invokes_three_skills():
    """Agent enhancement sends market-regime, catalyst-research, opportunity-ranking in order."""
    from alt_agi.pipeline.runner import _trigger_agent_enhancement

    invocations: list[str] = []

    async def _fake_invoke(agent_url, api_key, skill_name, args, model, timeout, **kwargs):
        invocations.append(skill_name)
        return {"choices": [{"message": {"content": "ok"}}]}

    async def run():
        with patch("alt_agi.pipeline.runner.settings") as mock_s, \
             patch("alt_agi.pipeline.runner.invoke_skill", side_effect=_fake_invoke):
            mock_s.AGENT_URL = "http://agent:8642"
            mock_s.AGENT_API_KEY = "test-key"
            mock_s.AGENT_MODEL = "hermes-agent"
            await _trigger_agent_enhancement(
                "snap123", "2024-01-02", "ALT-ORB-01",
                candidates=[{"symbol": "AAPL", "static_eligible": True}],
            )

    asyncio.run(run())
    assert invocations == ["market-regime", "catalyst-research", "opportunity-ranking"], (
        f"Expected ordered skill invocations, got {invocations}"
    )


def test_agent_enhancement_passes_session_and_strategy_in_args():
    """Args passed to invoke_skill include session date and strategy ID."""
    from alt_agi.pipeline.runner import _trigger_agent_enhancement

    captured: list[dict] = []

    async def _fake_invoke(agent_url, api_key, skill_name, args, model, timeout, **kwargs):
        captured.append({"skill": skill_name, "args": args})
        return {}

    async def run():
        with patch("alt_agi.pipeline.runner.settings") as mock_s, \
             patch("alt_agi.pipeline.runner.invoke_skill", side_effect=_fake_invoke):
            mock_s.AGENT_URL = "http://agent:8642"
            mock_s.AGENT_API_KEY = "tok"
            mock_s.AGENT_MODEL = "hermes-agent"
            await _trigger_agent_enhancement(
                "snap456", "2024-03-15", "ALT-ORB-01",
                candidates=[],
            )

    asyncio.run(run())
    assert len(captured) == 3
    for entry in captured:
        assert "2024-03-15" in entry["args"]
        assert "ALT-ORB-01" in entry["args"]


def test_agent_enhancement_includes_symbols_for_catalyst_skill():
    """Catalyst-research args include eligible symbol list."""
    from alt_agi.pipeline.runner import _trigger_agent_enhancement

    captured_args: dict[str, str] = {}

    async def _fake_invoke(agent_url, api_key, skill_name, args, model, timeout, **kwargs):
        captured_args[skill_name] = args
        return {}

    async def run():
        with patch("alt_agi.pipeline.runner.settings") as mock_s, \
             patch("alt_agi.pipeline.runner.invoke_skill", side_effect=_fake_invoke):
            mock_s.AGENT_URL = "http://agent:8642"
            mock_s.AGENT_API_KEY = "tok"
            mock_s.AGENT_MODEL = "hermes-agent"
            await _trigger_agent_enhancement(
                "snap789", "2024-01-02", "ALT-ORB-01",
                candidates=[
                    {"symbol": "AAPL", "static_eligible": True},
                    {"symbol": "TSLA", "static_eligible": True},
                    {"symbol": "NVDA", "static_eligible": False},  # excluded
                ],
            )

    asyncio.run(run())
    catalyst_args = captured_args.get("catalyst-research", "")
    assert "AAPL" in catalyst_args
    assert "TSLA" in catalyst_args
    assert "NVDA" not in catalyst_args  # static_eligible=False must be excluded


def test_agent_enhancement_continues_after_skill_failure():
    """A failed skill does not prevent subsequent skills from running."""
    from alt_agi.pipeline.runner import _trigger_agent_enhancement

    invocations: list[str] = []

    async def _fake_invoke(agent_url, api_key, skill_name, args, model, timeout, **kwargs):
        invocations.append(skill_name)
        if skill_name == "market-regime":
            raise ConnectionError("agent unreachable")
        return {}

    async def run():
        with patch("alt_agi.pipeline.runner.settings") as mock_s, \
             patch("alt_agi.pipeline.runner.invoke_skill", side_effect=_fake_invoke):
            mock_s.AGENT_URL = "http://agent:8642"
            mock_s.AGENT_API_KEY = "tok"
            mock_s.AGENT_MODEL = "hermes-agent"
            await _trigger_agent_enhancement("snap", "2024-01-02", "ALT-ORB-01")

    asyncio.run(run())  # must not raise
    # All three skills must have been attempted despite market-regime failure
    assert "market-regime" in invocations
    assert "catalyst-research" in invocations
    assert "opportunity-ranking" in invocations


def test_agent_enhancement_uses_configured_model():
    """invoke_skill receives the AGENT_MODEL from settings."""
    from alt_agi.pipeline.runner import _trigger_agent_enhancement

    received_models: list[str] = []

    async def _fake_invoke(agent_url, api_key, skill_name, args, model, timeout, **kwargs):
        received_models.append(model)
        return {}

    async def run():
        with patch("alt_agi.pipeline.runner.settings") as mock_s, \
             patch("alt_agi.pipeline.runner.invoke_skill", side_effect=_fake_invoke):
            mock_s.AGENT_URL = "http://agent:8642"
            mock_s.AGENT_API_KEY = "tok"
            mock_s.AGENT_MODEL = "custom-agent-v2"
            await _trigger_agent_enhancement("snap", "2024-01-02", "ALT-ORB-01")

    asyncio.run(run())
    assert all(m == "custom-agent-v2" for m in received_models), (
        f"All skills must use AGENT_MODEL, got {received_models}"
    )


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
    """No-op when current ET time is outside 09:35–10:00 window."""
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
