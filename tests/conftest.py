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
