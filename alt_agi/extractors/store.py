"""Compatibility shim — the extractor_runs repository lives in
``alt_agi.storage.repos.extractor_runs`` (all SQL is under ``alt_agi.storage``)."""

from alt_agi.storage.migrations.m0006_extractor_runs import EXTRACTOR_RUNS_DDL
from alt_agi.storage.migrations.m0006_extractor_runs import apply as migration_6_extractor_runs
from alt_agi.storage.repos.extractor_runs import (
    ExtractorRunConflict,
    ExtractorRunRepo,
    get_run_sync,
    insert_run_sync,
    list_runs_sync,
)

__all__ = [
    "EXTRACTOR_RUNS_DDL",
    "ExtractorRunConflict",
    "ExtractorRunRepo",
    "get_run_sync",
    "insert_run_sync",
    "list_runs_sync",
    "migration_6_extractor_runs",
]
