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
    # No live Yahoo RSS in tests: tests of the news fallback enable it and fake the feed.
    "ALT_AGI_NEWS_FALLBACK_ENABLED": "false",
    # Exposure from reads only (tests of the Hermes-memory exposure rule switch it on).
    "ALT_AGI_AGENT_MEMORY_ENABLED": "false",
    "ALT_AGI_CORS_ORIGINS": "",
}
for _k, _v in _TEST_ENV.items():
    os.environ[_k] = _v


# ---------------------------------------------------------------------------
# Runtime state reset (test isolation under random order)
# ---------------------------------------------------------------------------
# Per-process runtime state (de-dup dates, monotonic retry stamps, caches, the
# active agent run, ...) lives on alt_agi.runtime.AppRuntime. A test that leaves any
# of it behind would change the outcome of a later test, so this autouse fixture
# swaps in a fresh runtime before and after each test.
import pytest as _pytest


def reset_module_runtime_state() -> None:
    from alt_agi import runtime

    # Every piece of mutable runtime state lives on alt_agi.runtime.AppRuntime
    # (pipeline runner state + executors, agent-tier active run / lock / tasks /
    # deferrals, gateway probe cache, post-close import progress, halt-lift debounce,
    # catalyst-veto cache + budget, kill-switch cache, rate-limit counters, SSE bus,
    # job-failure counters, SEC EDGAR throttle + CIK cache): a fresh runtime resets all.
    runtime.reset_runtime()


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


def _starlette_testclient_on_httpx() -> None:
    """Keep Starlette's TestClient on ``httpx`` (the HTTP client alt-agi's pipeline transport and
    providers use), as before MCP SDK 2.x pulled in ``httpx2``: TestClient prefers ``httpx2`` when
    it is importable, and tests hand a TestClient to the pipeline in place of its httpx client, so
    its errors must be ``httpx.HTTPStatusError``. Only the TestClient import is affected; the MCP
    client/server keep using ``httpx2``."""
    import sys
    import warnings

    real = sys.modules.get("httpx2")
    sys.modules["httpx2"] = None  # type: ignore[assignment] — makes ``import httpx2`` fail here only
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            import starlette.testclient  # noqa: F401
    finally:
        if real is None:
            del sys.modules["httpx2"]
        else:
            sys.modules["httpx2"] = real


_starlette_testclient_on_httpx()
