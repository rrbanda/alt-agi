"""deploy/alerts/alt-agi.rules.yml parses and only references metrics alt-agi exports."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

RULES = Path(__file__).resolve().parents[2] / "deploy" / "alerts" / "alt-agi.rules.yml"

EXPORTED = {
    "altagi_pipeline_consecutive_errors", "altagi_pipeline_job_consecutive_failures",
    "altagi_freshness_last_evaluation_timestamp_seconds", "altagi_expected_record_missing",
    "altagi_expected_record_late", "altagi_trading_session_today", "altagi_pipeline_enabled",
    "altagi_provider_requests_total", "altagi_db_table_rows", "altagi_db_row_threshold",
    "altagi_kill_switch_halted", "altagi_backup_last_success_timestamp_seconds",
    "altagi_backup_last_scheduled_timestamp_seconds", "altagi_backup_configured",
    "altagi_agent_scheduled_run_missing", "altagi_agent_scheduled_run_failed", "altagi_agent_gateway_up",
    "altagi_agent_budget_exhausted", "altagi_agent_budget_remaining_tokens",
    "altagi_agent_findings_oldest_open_age_seconds", "altagi_agent_escalations_oldest_pending_age_seconds",
    "altagi_agent_value_verdict",
    "altagi_db_file_size_bytes", "altagi_db_volume_size_bytes", "altagi_db_volume_free_bytes",
    "altagi_purge_runs_total",
}


def test_rules_file_shape_and_metric_names():
    doc = yaml.safe_load(RULES.read_text())
    rules = [r for g in doc["groups"] for r in g["rules"]]
    names = {r["alert"] for r in rules}
    assert {"AltAgiPipelineErrorStreak", "AltAgiPremarketScanMissing", "AltAgiPremarketRegimeMissing",
            "AltAgiRankingMissingAfterSnapshot", "AltAgiDbRowThreshold", "AltAgiKillSwitchHalted",
            "AltAgiBackupStale", "AltAgiAgentScheduledRunMissing", "AltAgiAgentScheduledRunFailed",
            "AltAgiAgentGatewayDown", "AltAgiAgentBudgetExhausted", "AltAgiAgentFindingsUnreviewed",
            "AltAgiAgentEscalationsNotFiled", "AltAgiAgentNoValueYet"} <= names
    for r in rules:
        assert r["labels"]["severity"] in {"critical", "warning", "info"}
        used = set(re.findall(r"\baltagi_[a-z_]+", r["expr"]))
        assert used and used <= EXPORTED, (r["alert"], used - EXPORTED)
        assert r["expr"].count("(") == r["expr"].count(")")


def test_agent_alert_metrics_are_registered():
    """Every agent metric the rules use is actually exported by alt-agi."""
    from prometheus_client import REGISTRY, generate_latest

    import alt_agi.observability  # noqa: F401 — registers the metrics
    text = generate_latest(REGISTRY).decode()
    doc = yaml.safe_load(RULES.read_text())
    used = {m for g in doc["groups"] for r in g["rules"] for m in re.findall(r"\baltagi_agent_[a-z_]+", r["expr"])}
    assert used
    for name in used:
        assert f"# TYPE {name} " in text, name
