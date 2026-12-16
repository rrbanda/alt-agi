"""Unit tests for pipeline runner: auto-import window guard; no agent on the order path."""
import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import alt_agi.pipeline.runner as runner_mod


# ── agent tier is off the order path ─────────────────────────────────────────

def test_runner_has_no_agent_chain():
    """The 09:35 market-regime → catalyst-research → opportunity-ranking agent chain is
    retired: the deterministic pipeline never invokes the agent harness."""
    import inspect
    src = inspect.getsource(runner_mod)
    assert not hasattr(runner_mod, "_trigger_agent_enhancement")
    assert "agent_harness" not in src and "invoke_skill" not in src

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
