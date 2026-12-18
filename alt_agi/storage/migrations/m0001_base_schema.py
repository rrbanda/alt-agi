# ruff: noqa: E501 — frozen verbatim copy; a lint fix would edit released migration code.
"""Schema version 1 — the base DDL every database is brought up from (fresh files run it,
then every migration). Frozen: never edit; schema changes are new migrations."""

from __future__ import annotations

VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS metadata (
    key    VARCHAR PRIMARY KEY,
    value  VARCHAR NOT NULL
);

CREATE TABLE IF NOT EXISTS snapshots (
    snapshot_id      VARCHAR PRIMARY KEY,
    snapshot_type    VARCHAR NOT NULL,
    installation_id  VARCHAR NOT NULL,
    environment      VARCHAR NOT NULL,
    account_ref      VARCHAR NOT NULL,
    strategy_id      VARCHAR NOT NULL,
    strategy_version VARCHAR NOT NULL,
    config_digest    VARCHAR NOT NULL,
    session_id       VARCHAR,
    session_date     VARCHAR,
    data_feed        VARCHAR NOT NULL,
    source_type      VARCHAR NOT NULL,
    quality          VARCHAR NOT NULL,
    content_digest   VARCHAR NOT NULL,
    observed_at      TIMESTAMPTZ NOT NULL,
    available_at     TIMESTAMPTZ NOT NULL,
    recorded_at      TIMESTAMPTZ NOT NULL,
    payload          JSON NOT NULL,
    limitations      JSON NOT NULL DEFAULT '[]',
    source_ref       VARCHAR NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_snap_context  ON snapshots (installation_id, environment, account_ref, strategy_id, strategy_version, config_digest, session_date, source_type);
CREATE INDEX IF NOT EXISTS idx_snap_type     ON snapshots (snapshot_type);
CREATE INDEX IF NOT EXISTS idx_snap_digest   ON snapshots (content_digest);
CREATE INDEX IF NOT EXISTS idx_snap_recorded ON snapshots (recorded_at);
CREATE INDEX IF NOT EXISTS idx_snap_session  ON snapshots (session_date, snapshot_type);

CREATE TABLE IF NOT EXISTS intelligence (
    intelligence_id    VARCHAR PRIMARY KEY,
    producer_run_id    VARCHAR NOT NULL,
    skill_name         VARCHAR NOT NULL,
    skill_version      VARCHAR NOT NULL,
    model_id           VARCHAR NOT NULL,
    installation_id    VARCHAR NOT NULL,
    environment        VARCHAR NOT NULL,
    account_ref        VARCHAR NOT NULL,
    strategy_id        VARCHAR NOT NULL,
    strategy_version   VARCHAR NOT NULL,
    config_digest      VARCHAR NOT NULL,
    session_id         VARCHAR,
    session_date       VARCHAR,
    data_feed          VARCHAR NOT NULL,
    source_type        VARCHAR NOT NULL,
    input_snapshot_ids JSON NOT NULL DEFAULT '[]',
    as_of              TIMESTAMPTZ NOT NULL,
    valid_until        TIMESTAMPTZ NOT NULL,
    status             VARCHAR NOT NULL,
    evidence           JSON NOT NULL DEFAULT '[]',
    findings           JSON NOT NULL DEFAULT '[]',
    metrics            JSON NOT NULL DEFAULT '{}',
    typed_output       JSON,
    typed_output_type  VARCHAR NOT NULL DEFAULT '',
    summary            VARCHAR NOT NULL DEFAULT '',
    limitations        JSON NOT NULL DEFAULT '[]',
    supersedes_id      VARCHAR,
    recorded_at        TIMESTAMPTZ NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_intel_context  ON intelligence (installation_id, environment, account_ref, strategy_id, config_digest, session_date, source_type);
CREATE INDEX IF NOT EXISTS idx_intel_skill    ON intelligence (skill_name, skill_version);
CREATE INDEX IF NOT EXISTS idx_intel_as_of    ON intelligence (as_of);
CREATE INDEX IF NOT EXISTS idx_intel_valid    ON intelligence (valid_until);
CREATE INDEX IF NOT EXISTS idx_intel_recorded ON intelligence (recorded_at);
CREATE INDEX IF NOT EXISTS idx_intel_status   ON intelligence (status);
CREATE INDEX IF NOT EXISTS idx_intel_type     ON intelligence (typed_output_type);
CREATE INDEX IF NOT EXISTS idx_intel_session  ON intelligence (session_date, skill_name);

CREATE TABLE IF NOT EXISTS experiments (
    experiment_id VARCHAR PRIMARY KEY,
    hypothesis    VARCHAR NOT NULL,
    spec          JSON NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL,
    recorded_at   TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS experiment_results (
    result_id     VARCHAR PRIMARY KEY,
    experiment_id VARCHAR NOT NULL REFERENCES experiments(experiment_id),
    source_type   VARCHAR NOT NULL,
    result        JSON NOT NULL,
    recorded_at   TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_expr_id ON experiment_results (experiment_id);

CREATE TABLE IF NOT EXISTS quarantine_log (
    record_id             VARCHAR NOT NULL,
    record_type           VARCHAR NOT NULL,
    quarantine_reason     VARCHAR NOT NULL,
    quarantined_at        TIMESTAMPTZ NOT NULL,
    original_source_type  VARCHAR,
    quarantine_note       VARCHAR
);
CREATE INDEX IF NOT EXISTS idx_quarantine_id  ON quarantine_log (record_id);
CREATE INDEX IF NOT EXISTS idx_quarantine_at  ON quarantine_log (quarantined_at);
"""
