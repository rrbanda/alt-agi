"""Settings back-compat: every deployed env var name keeps its exact effective value.

The scenarios use exactly the env names production sets (alt-backend
kube/agi-configmap.yaml + the altoguarda-agi-runtime-env secret in
ansible/templates/kube-secrets.yml.j2; secret values are dummies), the documented legacy
aliases (unprefixed MARKETAUX_API_TOKEN / SEC_EDGAR_USER_AGENT, ALT_AGI_AGENT_DEBRIEF_*)
and the defaults. ``tests/fixtures/settings_backcompat_expected.json`` was produced by
the pre-refactor flat ``Settings`` (one 465-line config.py) for the same environments:
every field and derived property must match it value for value.

One intended difference (refactoring plan step 24): the CANDIDATE_SNAPSHOT_PRODUCERS
default is ``pipeline`` (was ``pipeline,legacy-api-token,anonymous-test``); the test and
legacy principals are now gated exactly as for TRADE_SNAPSHOT_PRODUCERS.

Removed since (``REMOVED_FIELDS``): the agent token budget settings and the LLM extractor /
Nemotron settings (no direct LLM calls). Their env vars are
still accepted and ignored (alt_agi.config.retired.RETIRED_ENV_VARS).

Added since (``ADDED_FIELDS``, with their defaults): news fallback, Hermes event bridge and
memory settings. ``CHANGED_DEFAULTS``: defaults changed on purpose. New settings never change an existing one.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from alt_agi.config import Settings

REMOVED_FIELDS = {
    "AGENT_DAILY_TOKEN_BUDGET",  # no token budget
    "AGENT_MAX_TOKENS_PER_RUN",
    # no direct LLM calls from alt-agi (extractors + Nemotron removed)
    "EXTRACTOR_ENABLED",
    "EXTRACTOR_PROVIDER",
    "EXTRACTOR_URL",
    "EXTRACTOR_API_KEY",
    "EXTRACTOR_MODEL",
    "EXTRACTOR_TIMEOUT",
    "EXTRACTOR_RESPONSE_FORMAT",
    "EXTRACTOR_SEED",
    "EXTRACTOR_MAX_TOKENS",
    "EXTRACTOR_BUDGET_SECONDS",
    "EXTRACTOR_MAX_CONCURRENCY",
    "EXTRACTOR_PIPELINE_TASKS",
    "EXTRACTOR_CACHE_TTL_SECONDS",
    "PIPELINE_NEMOTRON_URL",
    "PIPELINE_NEMOTRON_CONFIDENCE_THRESHOLD",
}
ADDED_FIELDS = {
    "NEWS_FALLBACK_ENABLED": True,
    "AGENT_WEBHOOK_URL": "",
    "AGENT_WEBHOOK_SECRET": "",
    "AGENT_ALERT_INVESTIGATION_SEVERITIES": "critical",
    "AGENT_ALERT_INVESTIGATIONS_PER_DAY": 3,
    "INFRA_WORKER_ALERT_PRINCIPALS": "db-maintenance",
    "AGENT_MEMORY_ENABLED": True,
    "AGENT_PUBLIC_PRINCIPALS": "hermes-public",
    "AGENT_CHAT_PRINCIPALS": "hermes-chat",
    "RUN_READER_PRINCIPALS": "altinfra-bridge",
    "CHIEF_PRINCIPALS": "chief",
    "CHAT_READER_PRINCIPALS": "chief-chat,product-chat",
    "HOLMESGPT_PRINCIPALS": "holmesgpt",
    "EXPERIMENT_TRIAL_CORRECTION": "bonferroni",
    "OWNER_PERSON_ID": "",
    "OWNER_DISPLAY_NAME": "",
    "OWNER_PRINCIPALS": "alt-ui,hermes-chat",
    "OWNER_STRATEGIES": "",
    "OWNER_MATTERMOST_USER_IDS": "",
}
# Defaults changed on purpose since the snapshot (with the reason).
CHANGED_DEFAULTS = {
    "AGENT_PRINCIPALS": "hermes,hermes-public,hermes-chat",  # + public-only and chat Hermes principals
}
EXPECTED = json.loads((Path(__file__).parents[1] / "fixtures" / "settings_backcompat_expected.json").read_text())

SCENARIOS = {
    "defaults": {},
    "production": {
        # kube/agi-configmap.yaml (alt-backend origin/main)
        "ALT_AGI_ENVIRONMENT": "production",
        "ALT_AGI_LOG_LEVEL": "INFO",
        "ALT_AGI_CORS_ORIGINS": "http://localhost:3000,http://127.0.0.1:3000",
        "ALT_AGI_PIPELINE_ENABLED": "true",
        "ALT_AGI_PIPELINE_POLL_INTERVAL_SECONDS": "30",
        "ALT_AGI_PIPELINE_MAX_RUNTIME_SECONDS": "90",
        "ALT_AGI_PIPELINE_INSTALLATION_ID": "pipeline-runner-01",
        "ALT_AGI_BACKUP_DIR": "/data/backups",
        "ALT_AGI_BACKEND_BASE_URL": "http://alt-backend-reader:8000",
        "ALT_AGI_INTEL_RETENTION_DAYS": "90",
        "ALT_AGI_SNAPSHOT_RETENTION_DAYS": "90",
        "ALT_AGI_FIXTURE_RETENTION_DAYS": "7",
        "ALT_AGI_DB_ALERT_ROW_THRESHOLD": "100000",
        "ALT_AGI_AGENT_URL": "http://hermes:8642",
        "ALT_AGI_MCP_ENABLED": "true",
        "ALT_AGI_AGENT_PRINCIPALS": "hermes",
        "ALT_AGI_AGENT_REQUIRED": "true",
        "ALT_AGI_PIPELINE_ENVIRONMENTS": "paper",
        "ALT_AGI_ISSUE_FILER_PRINCIPALS": "issue-filer",
        "ALT_AGI_AGENT_AUTO_ESCALATE_SEVERITIES": "blocker,high",
        "ALT_AGI_AGENT_AUTO_ESCALATE_ENVIRONMENTS": "public",
        "ALT_AGI_AGENT_MAX_ESCALATIONS_PER_DAY": "3",
        "ALT_AGI_EXPERIMENT_RUNNER_PRINCIPALS": "experiment-runner",
        "ALT_AGI_EXPERIMENT_PROMOTER_PRINCIPALS": "experiment-promoter",
        "ALT_AGI_WORKER_ALERT_PRINCIPALS": "orb-worker,db-maintenance",
        "ALT_AGI_DOCS_ENABLED": "false",
        # ansible/templates/kube-secrets.yml.j2 altoguarda-agi-runtime-env (dummy secret values)
        "ALT_AGI_API_TOKENS": json.dumps(
            [
                {"name": "pipeline", "token_sha256": "a" * 64, "scopes": ["write"], "environments": ["paper"]},
                {"name": "operator", "token_sha256": "b" * 64, "scopes": ["admin"]},
            ]
        ),
        "ALT_AGI_PIPELINE_API_TOKEN": "dummy-pipeline-token-0123456789",
        "ALT_AGI_DETERMINISTIC_PRODUCERS": "pipeline",
        "ALT_AGI_BACKEND_READ_TOKEN": "dummy-reader-key-0123456789",
        "ALT_AGI_MARKETAUX_API_TOKEN": "",
        "ALT_AGI_SEC_EDGAR_USER_AGENT": "altagi/1.0 contact@altoguarda.com",
        "ALT_AGI_AGENT_API_KEY": "dummy-gateway-key-0123456789",
    },
    "legacy_aliases": {
        "MARKETAUX_API_TOKEN": "dummy-marketaux",
        "SEC_EDGAR_USER_AGENT": "ua contact@example.com",
        "ALT_AGI_AGENT_DEBRIEF_STRATEGY_ID": "ALT-ORB-02",
        "ALT_AGI_AGENT_DEBRIEF_ENVIRONMENT": "live",
        "ALT_AGI_API_TOKEN": "dummy-legacy-token-0123456789",
        "ALT_AGI_MCP_ENABLED": "",
        "ALT_AGI_AGENT_REQUIRED": "",
        "ALT_AGI_PURGE_SCHEDULE_TIME_ET": "9:5",
        "ALT_AGI_COPILOT_BLACKOUT_ET": "9:05-10:00",
        "ALT_AGI_PIPELINE_TRANSPORT": "both",
        "ALT_AGI_DB_PATH": "rel/x.duckdb",
    },
}
PROPS = [
    "require_auth",
    "is_test",
    "pipeline_token",
    "db_url",
    "mcp_enabled",
    "agent_required",
    "pipeline_environments",
    "auto_escalate_severities",
    "auto_escalate_environments",
    "issue_filer_principals",
    "monitoring_principals",
    "worker_alert_principals",
    "copilot_principals",
]


def _plain(v):
    if hasattr(v, "get_secret_value"):
        return v.get_secret_value()
    if isinstance(v, (set, frozenset)):
        return sorted(v)
    if isinstance(v, tuple):
        return list(v)
    return v


def _load(monkeypatch, env: dict[str, str]) -> Settings:
    for k in list(os.environ):
        if k.startswith("ALT_AGI_") or k in ("MARKETAUX_API_TOKEN", "SEC_EDGAR_USER_AGENT"):
            monkeypatch.delenv(k)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    return Settings(_env_file=None)


@pytest.mark.parametrize("scenario", sorted(SCENARIOS))
def test_effective_values_match_pre_refactor_settings(monkeypatch, scenario):
    s = _load(monkeypatch, SCENARIOS[scenario])
    got = {f: _plain(getattr(s, f)) for f in sorted(type(s).model_fields)}
    for p in PROPS:
        try:
            got["@" + p] = _plain(getattr(s, p))
        except Exception as e:  # noqa: BLE001 — a property that raised must still raise
            got["@" + p] = f"raises {type(e).__name__}"
    # db_url resolves a relative DB_PATH against the working directory.
    expected = {
        k: v.replace("<cwd>", os.getcwd()) if isinstance(v, str) else v
        for k, v in EXPECTED[scenario].items()
        if k not in REMOVED_FIELDS
    }
    added = {k: got.pop(k) for k in ADDED_FIELDS}
    if scenario == "defaults":
        assert added == ADDED_FIELDS, "an added setting's default changed"
    for k, v in CHANGED_DEFAULTS.items():  # a scenario that does not set it sees the new default
        if got.get(k) == v:
            got.pop(k)
            expected.pop(k, None)
    assert set(got) == set(expected), "field set changed"
    mismatches = {
        k: (expected[k], got[k]) for k in expected if json.loads(json.dumps(got[k], default=str)) != expected[k]
    }
    assert not mismatches, mismatches
