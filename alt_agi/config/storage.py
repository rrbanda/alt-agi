"""Storage group: the DuckDB file, backups, scheduled purge and retention windows."""

from __future__ import annotations

import os

from pydantic import BaseModel, Field

from alt_agi.config._types import HHMM


class StorageSettings(BaseModel):
    DB_PATH: str = "/data/intelligence.duckdb"

    # Backups — DuckDB EXPORT DATABASE into timestamped dirs on the data volume.
    BACKUP_DIR: str = "/data/backups"
    BACKUP_RETENTION_COUNT: int = Field(default=7, ge=0)
    BACKUP_SCHEDULE_ENABLED: bool = True
    BACKUP_SCHEDULE_TIME_ET: HHMM = "16:30"  # daily, after the 16:00 ET close (trading days)
    # Automatic retention purge (POST /v1/db/purge dry_run=false with the configured
    # *_RETENTION_DAYS) once per NYSE trading day, after the scheduled backup.
    PURGE_SCHEDULE_ENABLED: bool = True
    PURGE_SCHEDULE_TIME_ET: HHMM = "16:45"
    # Size of the volume holding DB_PATH (bytes) for the altagi_db_volume_size_bytes gauge
    # and the "DB file > 80% of volume" alert. 0 = the filesystem's total size.
    DB_VOLUME_SIZE_BYTES: int = Field(default=0, ge=0)

    # Data retention windows (days). Set to 0 to disable category from automatic purge.
    INTEL_RETENTION_DAYS: int = Field(default=90, ge=0)  # operational intelligence eligible for purge after this
    SNAPSHOT_RETENTION_DAYS: int = Field(default=90, ge=0)  # operational snapshots eligible for purge after this
    FIXTURE_RETENTION_DAYS: int = Field(default=7, ge=0)  # SYNTHETIC_FIXTURE / QUARANTINED_FIXTURE purge window
    # finished agent_runs (+ their agent_evidence) and extractor_runs
    AGENT_AUDIT_RETENTION_DAYS: int = Field(default=90, ge=0)
    DB_ALERT_ROW_THRESHOLD: int = Field(default=100000, ge=0)  # log WARNING when any single table exceeds this

    @property
    def db_url(self) -> str:
        path = self.DB_PATH
        if path == ":memory:" or path.startswith("/"):
            return path
        return os.path.abspath(path)
