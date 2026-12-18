"""TRADE_SNAPSHOT_PRODUCERS: the auth-skipped test principal and the legacy single-token
principal are trusted only when they can actually exist (mirrors skip_replay_producers)."""
from __future__ import annotations

import json

import pytest

from alt_agi.api.provenance import skip_replay_producers, trade_snapshot_producers
from alt_agi.config import Settings, settings

TOKENS = json.dumps([
    {"name": "orb-worker", "token": "orb-worker-token-0123456789abcdef", "scopes": ["write"]},
    {"name": "pipeline", "token": "pipeline-token-0123456789abcdef", "scopes": ["write"]},
])


@pytest.fixture
def prod_like(monkeypatch):
    monkeypatch.setattr(settings, "ENVIRONMENT", "development")
    monkeypatch.setattr(settings, "API_TOKENS", TOKENS)
    monkeypatch.setattr(settings, "API_TOKEN", "")
    monkeypatch.setattr(settings, "PIPELINE_API_TOKEN", "pipeline-token-0123456789abcdef")


def test_default_setting_is_orb_worker_only():
    assert Settings.model_fields["TRADE_SNAPSHOT_PRODUCERS"].default == "orb-worker"


def test_auth_on_without_legacy_token_trusts_neither(prod_like, monkeypatch):
    # even when an operator still lists them explicitly
    monkeypatch.setattr(settings, "TRADE_SNAPSHOT_PRODUCERS", "orb-worker,legacy-api-token,anonymous-test")
    names = trade_snapshot_producers()
    assert "anonymous-test" not in names and "legacy-api-token" not in names
    assert {"orb-worker", "pipeline"} <= names
    assert "anonymous-test" not in skip_replay_producers()       # same rule as SKIP_REPLAY


def test_legacy_token_trusted_only_when_configured(prod_like, monkeypatch):
    monkeypatch.setattr(settings, "API_TOKEN", "legacy-token-0123456789abcdef-xyz")
    names = trade_snapshot_producers()
    assert "legacy-api-token" in names and "anonymous-test" not in names


def test_auth_off_trusts_anonymous_test(monkeypatch):
    monkeypatch.setattr(settings, "ENVIRONMENT", "test")
    monkeypatch.setattr(settings, "API_TOKEN", "")
    monkeypatch.setattr(settings, "API_TOKENS", "")
    names = trade_snapshot_producers()
    assert "anonymous-test" in names and "orb-worker" in names
    assert "legacy-api-token" not in names
