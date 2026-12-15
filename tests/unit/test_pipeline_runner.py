"""Unit tests for pipeline runner: auto-import window guard and Hermes prompt enrichment."""
import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

import pytest

import alt_agi.pipeline.runner as runner_mod


# ── _trigger_hermes_enhancement ──────────────────────────────────────────────

def test_hermes_prompt_includes_candidates():
    """All three skill prompts are sent; symbol list appears in the catalyst-research prompt."""
    from alt_agi.pipeline.runner import _trigger_hermes_enhancement

    candidates = [
        {"symbol": "AAPL", "relative_volume": "3.5", "rvol_rank": 1},
        {"symbol": "TSLA", "relative_volume": "2.1", "rvol_rank": 2},
    ]
    all_prompts: list[str] = []

    async def run():
        with patch("alt_agi.pipeline.runner.settings") as mock_s:
            mock_s.PIPELINE_HERMES_URL = "http://hermes"
            mock_s.PIPELINE_HERMES_API_KEY = "key"
            mock_resp = AsyncMock()
            mock_resp.status_code = 200
            mock_client = AsyncMock()
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock(return_value=None)
            mock_client.post = AsyncMock(return_value=mock_resp)
            with patch("httpx.AsyncClient", return_value=mock_client):
                await _trigger_hermes_enhancement(
                    "snap123", "2024-01-02", "ALT-ORB-01",
                    candidates=candidates, base_url="http://alt-agi:8090",
                )
                for call in mock_client.post.call_args_list:
                    all_prompts.append(call[1]["json"]["messages"][0]["content"])

    asyncio.run(run())
    # Three sequential skill prompts must be sent
    assert len(all_prompts) == 3, f"Expected 3 Hermes calls, got {len(all_prompts)}"
    combined = " ".join(all_prompts)
    # Symbols appear in the catalyst-research prompt (prompt 2)
    assert "AAPL" in combined
    assert "TSLA" in combined
    # Each prompt targets the right skill domain
    assert any("market regime" in p.lower() for p in all_prompts), "No market-regime prompt"
    assert any("catalyst" in p.lower() for p in all_prompts), "No catalyst-research prompt"
    assert any("rank" in p.lower() for p in all_prompts), "No opportunity-ranking prompt"


def test_hermes_prompt_no_candidates_does_not_crash():
    """_trigger_hermes_enhancement works with empty candidate list."""
    from alt_agi.pipeline.runner import _trigger_hermes_enhancement

    async def run():
        with patch("alt_agi.pipeline.runner.settings") as mock_s:
            mock_s.PIPELINE_HERMES_URL = "http://hermes"
            mock_s.PIPELINE_HERMES_API_KEY = "key"
            mock_client = AsyncMock()
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock(return_value=None)
            mock_client.post = AsyncMock()
            with patch("httpx.AsyncClient", return_value=mock_client):
                await _trigger_hermes_enhancement("snap123", "2024-01-02", "ALT-ORB-01")

    asyncio.run(run())  # must not raise


def test_hermes_skips_when_no_url():
    """_trigger_hermes_enhancement is a no-op when PIPELINE_HERMES_URL is empty."""
    from alt_agi.pipeline.runner import _trigger_hermes_enhancement

    async def run():
        with patch("alt_agi.pipeline.runner.settings") as mock_s:
            mock_s.PIPELINE_HERMES_URL = ""
            with patch("httpx.AsyncClient") as mock_cls:
                await _trigger_hermes_enhancement("snap", "2024-01-02", "ALT-ORB-01")
                mock_cls.assert_not_called()

    asyncio.run(run())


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
