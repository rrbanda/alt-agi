"""Grouped settings: partition, validators and secret handling (refactoring plan step 24)."""

from __future__ import annotations

import logging

import pytest
from pydantic import SecretStr, ValidationError

from alt_agi.config import GROUPS, SECRET_FIELDS, Settings

SECRETS = {
    "API_TOKEN": "legacy-secret-value-0001",
    "API_TOKENS": '[{"name":"x","token":"tokens-secret-value-0002","scopes":["read"]}]',
    "PIPELINE_API_TOKEN": "pipeline-secret-value-0003",
    "BACKEND_READ_TOKEN": "reader-secret-value-0004",
    "MARKETAUX_API_TOKEN": "marketaux-secret-value-0005",
    "AGENT_API_KEY": "gateway-secret-value-0006",
    "AGENT_WEBHOOK_SECRET": "webhook-secret-value-0008",
    "ALPACA_API_KEY": "alpaca-secret-value-0009",
    "ALPACA_API_SECRET": "alpaca-secret-value-0010",
}


def _settings(**kw) -> Settings:
    return Settings(_env_file=None, **kw)


def test_every_field_belongs_to_exactly_one_group():
    seen: dict[str, str] = {}
    for name, model in GROUPS.items():
        for field in model.model_fields:
            assert field not in seen, f"{field} in {seen.get(field)} and {name}"
            seen[field] = name
    assert set(seen) == set(Settings.model_fields)


def test_secret_fields_are_exactly_the_credentials():
    assert set(SECRET_FIELDS) == set(SECRETS)


def test_secrets_never_appear_in_repr_dump_or_logs(monkeypatch, caplog):
    for k, v in SECRETS.items():
        monkeypatch.setenv(f"ALT_AGI_{k}", v)
    s = _settings()
    rendered = [repr(s), str(s), str(s.model_dump()), s.model_dump_json(), str(s.group("auth"))]
    with caplog.at_level(logging.INFO):
        logging.getLogger("test.settings").info("settings: %s %r", s, s)
    rendered.append(caplog.text)
    for text in rendered:
        for v in SECRETS.values():
            assert v not in text
            assert "secret-value" not in text
    for k, v in SECRETS.items():
        assert isinstance(getattr(s, k), SecretStr)
        assert getattr(s, k).get_secret_value() == v
    assert s.pipeline_token == SECRETS["PIPELINE_API_TOKEN"]


def test_runtime_assignment_of_a_plain_string_stays_secret():
    s = _settings()
    s.AGENT_API_KEY = "assigned-secret-value"
    assert isinstance(s.AGENT_API_KEY, SecretStr)
    assert "assigned-secret-value" not in repr(s)
    assert s.AGENT_API_KEY.get_secret_value() == "assigned-secret-value"


@pytest.mark.parametrize("field", ["BACKUP_SCHEDULE_TIME_ET", "PURGE_SCHEDULE_TIME_ET"])
def test_time_of_day_settings_are_validated(field):
    assert getattr(_settings(**{field: "9:5"}), field) == "09:05"
    for bad in ("25:00", "12:60", "noon", "", "12"):
        with pytest.raises(ValidationError, match="HH:MM"):
            _settings(**{field: bad})


@pytest.mark.parametrize("field", ["AGENT_URL", "BACKEND_BASE_URL", "API_URL"])
def test_urls_are_empty_or_absolute_http(field):
    assert getattr(_settings(**{field: "http://hermes:8642"}), field) == "http://hermes:8642"
    assert getattr(_settings(**{field: "https://x.example/v1"}), field) == "https://x.example/v1"
    if field != "API_URL":
        assert getattr(_settings(**{field: ""}), field) == ""
    for bad in ("hermes:8642", "ftp://x", "/v1", "http://"):
        with pytest.raises(ValidationError, match="URL"):
            _settings(**{field: bad})


def test_comma_lists_keep_their_raw_value_and_reject_misquoted_items():
    s = _settings(WORKER_ALERT_PRINCIPALS="orb-worker, db-maintenance,", AGENT_PRINCIPALS="")
    assert s.WORKER_ALERT_PRINCIPALS == "orb-worker, db-maintenance,"
    assert s.worker_alert_principals == frozenset({"orb-worker", "db-maintenance"})
    assert s.AGENT_PRINCIPALS == ""
    for bad in ('["hermes"]', "hermes bot", "a=b"):
        with pytest.raises(ValidationError, match="comma-separated"):
            _settings(AGENT_PRINCIPALS=bad)


def test_cors_origins_validated():
    assert _settings(CORS_ORIGINS="*").CORS_ORIGINS == "*"
    ok = "http://localhost:3000,http://127.0.0.1:3000"
    assert _settings(CORS_ORIGINS=ok).CORS_ORIGINS == ok
    with pytest.raises(ValidationError, match="origins"):
        _settings(CORS_ORIGINS="localhost:3000")


def test_dates_and_positive_ints_validated():
    assert _settings(AGENT_VALUE_START_DATE="2026-12-01").AGENT_VALUE_START_DATE == "2026-12-01"
    with pytest.raises(ValidationError, match="YYYY-MM-DD"):
        _settings(AGENT_VALUE_START_DATE="12/01/2026")
    for field in ("PORT", "PIPELINE_POLL_INTERVAL_SECONDS", "PIPELINE_EXECUTOR_WORKERS", "AGENT_POLL_INTERVAL_SECONDS"):
        with pytest.raises(ValidationError):
            _settings(**{field: 0})
    with pytest.raises(ValidationError):
        _settings(INTEL_RETENTION_DAYS=-1)
    assert _settings(INTEL_RETENTION_DAYS=0).INTEL_RETENTION_DAYS == 0
