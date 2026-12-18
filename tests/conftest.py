"""Root test configuration — runs before any test module imports alt_agi.

alt_agi.config.Settings reads a local `.env` (env_file=".env"). A developer's real
`.env` (production mode, tokens, CORS, pipeline on) must never leak into tests, or
results depend on which test file happens to import settings first. Environment
variables take precedence over `.env` in pydantic-settings, so pin the test-mode
values here. Individual tests still override settings explicitly (monkeypatch).
"""
import os

_TEST_ENV = {
    "ALT_AGI_ENVIRONMENT": "test",
    "ALT_AGI_DB_PATH": ":memory:",
    "ALT_AGI_API_TOKEN": "",
    "ALT_AGI_API_TOKENS": "",
    "ALT_AGI_PIPELINE_API_TOKEN": "",
    "ALT_AGI_PIPELINE_ENABLED": "false",
    "ALT_AGI_AGENT_URL": "",
    "ALT_AGI_AGENT_API_KEY": "",
    "ALT_AGI_AGENT_REQUIRED": "",
    "ALT_AGI_MCP_ENABLED": "",
    "ALT_AGI_PIPELINE_ENVIRONMENTS": "paper",
    "ALT_AGI_EXTRACTOR_ENABLED": "false",
    "ALT_AGI_CORS_ORIGINS": "",
}
for _k, _v in _TEST_ENV.items():
    os.environ[_k] = _v


# ---------------------------------------------------------------------------
# Module-level runtime state reset (test isolation under random order)
# ---------------------------------------------------------------------------
# Several production modules keep per-process runtime state in module globals
# (de-dup dates, monotonic retry stamps, caches, the active agent run, ...). A test
# that leaves any of it behind changes the outcome of a later test — e.g. a fresh
# ``_last_premarket_regime_attempt`` makes ``_run_premarket_regime_if_needed`` skip
# for PREMARKET_REGIME_RETRY_SECONDS. This autouse fixture restores every one of
# them to its import-time value before and after each test. Keep the list in sync
# with the globals (Phase 5 of the refactoring plan moves them onto app.state).
import asyncio as _asyncio
import itertools as _itertools

import pytest as _pytest


def reset_module_runtime_state() -> None:
    from alt_agi import events, observability
    from alt_agi.adapters import sec_edgar
    from alt_agi.agent_tier import gateway, post_close_import, service
    from alt_agi.api import event_risk, ratelimit
    from alt_agi.services import risk
    from alt_agi.pipeline import catalyst_veto, deterministic, runner

    # pipeline/runner.py
    runner.shutdown_executor()          # _executor / _halt_executor
    runner._last_auto_import_date = None
    runner._last_premarket_scan_date = None
    runner._last_premarket_regime_date = None
    runner._last_premarket_regime_attempt = None
    runner._last_event_calendar_key = None
    runner._last_eligibility_halt_slot = None
    runner._halt_refresh_task = None
    runner._counters_session = None
    runner._poll_failures.clear()
    runner._run_log.clear()
    runner._pipeline_status.clear()
    runner._pipeline_status.update({
        "enabled": False, "running": False, "last_check": None, "last_run_session": None,
        "last_run_result": None, "last_error": None, "total_runs": 0, "total_errors": 0,
    })
    # pipeline/deterministic.py, pipeline/catalyst_veto.py
    deterministic._PENDING_HALT_LIFTS.clear()
    catalyst_veto._cache.clear()
    # agent_tier/service.py
    service._active = None
    service._lock = _asyncio.Lock()
    service._tasks.clear()
    service._ledger_owner = None
    service._confirmed_idle.clear()
    service._deferrals.clear()
    service._schedule_error_logged = None
    # agent_tier/gateway.py (harness status cache)
    gateway._cache = None
    gateway._cache_mono = 0.0
    gateway._lock = _asyncio.Lock()
    # agent_tier/post_close_import.py
    post_close_import.reset()
    # services/risk.py (kill-switch read-through cache), api/ratelimit.py
    risk._cache.update(db=None, state=None)
    risk._cache_lock = _asyncio.Lock()
    ratelimit.reset()
    # events.py (SSE bus)
    events._EVENT_HISTORY.clear()
    events._event_counter = _itertools.count(1)
    events._subscribers.clear()
    events._background_tasks.clear()
    # observability.py
    with observability._job_lock:
        observability._job_failures.clear()
    observability._monitoring_heartbeat_unix[0] = None
    # api/event_risk.py (catalyst-veto per-principal symbol budget)
    with event_risk._veto_usage_lock:
        event_risk._veto_usage.clear()
    # adapters/sec_edgar.py (request throttle stamps, class-level CIK cache)
    sec_edgar._last_request_time = 0.0
    sec_edgar._next_request_slot = 0.0
    sec_edgar.SecEdgarAdapter._cik_cache.clear()


@_pytest.fixture(autouse=True)
def _reset_module_runtime_state():
    reset_module_runtime_state()
    yield
    reset_module_runtime_state()


def pytest_addoption(parser):
    parser.addoption("--update-goldens", action="store_true", default=False,
                     help="Rewrite tests/golden/data/*.json instead of comparing (same as "
                          "ALT_AGI_UPDATE_GOLDENS=1). Review the diff before committing.")


def pytest_configure(config):
    if config.getoption("--update-goldens", default=False):
        os.environ["ALT_AGI_UPDATE_GOLDENS"] = "1"
