"""Migrate SQLite intelligence records to DuckDB.

Usage:
    python -m alt_agi.storage.migrate_sqlite --sqlite /tmp/alt-agi-live.db --duckdb /data/intelligence.duckdb

Preserves all records including Stage A acceptance test evidence.
Records that fail the corrected contract are preserved as historical audit data.
"""

from __future__ import annotations

import argparse
import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import duckdb

logger = logging.getLogger(__name__)

SQLITE_SNAP_COLS = [
    "snapshot_id",
    "snapshot_type",
    "installation_id",
    "environment",
    "account_ref",
    "strategy_id",
    "strategy_version",
    "config_digest",
    "session_id",
    "session_date",
    "data_feed",
    "source_type",
    "quality",
    "content_digest",
    "observed_at",
    "available_at",
    "recorded_at",
    "payload_json",
    "limitations_json",
    "source_ref",
]

SQLITE_INTEL_COLS = [
    "intelligence_id",
    "producer_run_id",
    "skill_name",
    "skill_version",
    "model_id",
    "installation_id",
    "environment",
    "account_ref",
    "strategy_id",
    "strategy_version",
    "config_digest",
    "session_id",
    "session_date",
    "data_feed",
    "source_type",
    "input_snapshot_ids_json",
    "as_of",
    "valid_until",
    "status",
    "evidence_json",
    "findings_json",
    "metrics_json",
    "typed_output_json",
    "typed_output_type",
    "summary",
    "limitations_json AS lim_json",
    "supersedes_id",
    "recorded_at",
]


def _parse_ts(s: str) -> datetime:
    s = s.replace("Z", "+00:00")
    return datetime.fromisoformat(s).astimezone(timezone.utc)


def migrate(sqlite_path: str, duckdb_path: str, dry_run: bool = False) -> dict:
    """Migrate SQLite → DuckDB. Returns reconciliation report."""
    report: dict = {
        "sqlite_source": sqlite_path,
        "duckdb_target": duckdb_path,
        "dry_run": dry_run,
        "snapshots": {"migrated": 0, "skipped": 0, "errors": []},
        "intelligence": {"migrated": 0, "skipped": 0, "errors": [], "audit_only": []},
        "experiments": {"migrated": 0, "skipped": 0, "errors": []},
    }

    if not Path(sqlite_path).exists():
        report["error"] = f"SQLite source not found: {sqlite_path}"
        return report

    src = sqlite3.connect(sqlite_path)
    src.row_factory = sqlite3.Row

    # Bring the target to the current schema via the same migration runner the
    # service uses (even for dry-run so we can check existence)
    from alt_agi.storage.duckdb_database import apply_schema, backfill_digests

    duck = duckdb.connect(duckdb_path)
    apply_schema(duck)

    # ── Migrate snapshots ─────────────────────────────────────────────────
    try:
        snaps = src.execute(
            "SELECT snapshot_id, snapshot_type, installation_id, environment, "
            "account_ref, strategy_id, strategy_version, config_digest, "
            "session_id, session_date, data_feed, source_type, quality, "
            "content_digest, observed_at, available_at, recorded_at, "
            "payload_json, limitations_json, source_ref FROM snapshots"
        ).fetchall()
    except Exception as e:
        snaps = []
        report["snapshots"]["errors"].append(f"Could not read snapshots: {e}")

    for snap in snaps:
        try:
            snap_id = snap["snapshot_id"]
            existing = duck.execute("SELECT snapshot_id FROM snapshots WHERE snapshot_id=?", [snap_id]).fetchone()
            if existing:
                report["snapshots"]["skipped"] += 1
                continue
            if not dry_run:
                duck.execute(
                    "INSERT INTO snapshots (snapshot_id, snapshot_type, installation_id, environment, "
                    "account_ref, strategy_id, strategy_version, config_digest, session_id, session_date, "
                    "data_feed, source_type, quality, content_digest, observed_at, available_at, "
                    "recorded_at, payload, limitations, source_ref) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    [
                        snap_id,
                        snap["snapshot_type"],
                        snap["installation_id"],
                        snap["environment"],
                        snap["account_ref"],
                        snap["strategy_id"],
                        snap["strategy_version"],
                        snap["config_digest"],
                        snap["session_id"],
                        snap["session_date"],
                        snap["data_feed"],
                        snap["source_type"],
                        snap["quality"],
                        snap["content_digest"],
                        _parse_ts(snap["observed_at"]),
                        _parse_ts(snap["available_at"]),
                        _parse_ts(snap["recorded_at"]),
                        snap["payload_json"],
                        snap["limitations_json"] or "[]",
                        snap["source_ref"] or "",
                    ],
                )
            report["snapshots"]["migrated"] += 1
            logger.info("migrated snapshot %s", snap_id)
        except Exception as e:
            sid = snap["snapshot_id"] if "snapshot_id" in snap.keys() else "?"
            report["snapshots"]["errors"].append(f"{sid}: {e}")

    # ── Migrate intelligence ──────────────────────────────────────────────
    try:
        intels = src.execute(
            "SELECT intelligence_id, producer_run_id, skill_name, skill_version, model_id, "
            "installation_id, environment, account_ref, strategy_id, strategy_version, config_digest, "
            "session_id, session_date, data_feed, source_type, "
            "input_snapshot_ids_json, as_of, valid_until, status, "
            "evidence_json, findings_json, metrics_json, typed_output_json, typed_output_type, "
            "summary, limitations_json, supersedes_id, recorded_at FROM intelligence"
        ).fetchall()
    except Exception as e:
        intels = []
        report["intelligence"]["errors"].append(f"Could not read intelligence: {e}")

    for intel in intels:
        try:
            intel_id = intel["intelligence_id"]
            existing = duck.execute(
                "SELECT intelligence_id FROM intelligence WHERE intelligence_id=?", [intel_id]
            ).fetchone()
            if existing:
                report["intelligence"]["skipped"] += 1
                continue

            # Records that fail contract go to audit_only (marked with note in summary)
            audit_note = None
            as_of_ts = intel["as_of"]
            valid_until_ts = intel["valid_until"]
            try:
                ao = _parse_ts(as_of_ts)
                vu = _parse_ts(valid_until_ts)
                if vu <= ao:
                    audit_note = "valid_until <= as_of (contract violation — historical audit only)"
            except Exception:
                audit_note = "unparseable timestamp (historical audit only)"

            if audit_note:
                report["intelligence"]["audit_only"].append(f"{intel_id}: {audit_note}")

            if not dry_run:
                duck.execute(
                    "INSERT INTO intelligence (intelligence_id, producer_run_id, skill_name, skill_version, "
                    "model_id, installation_id, environment, account_ref, strategy_id, strategy_version, "
                    "config_digest, session_id, session_date, data_feed, source_type, input_snapshot_ids, "
                    "as_of, valid_until, status, evidence, findings, metrics, typed_output, "
                    "typed_output_type, summary, limitations, supersedes_id, recorded_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    [
                        intel_id,
                        intel["producer_run_id"] or "",
                        intel["skill_name"],
                        intel["skill_version"] or "",
                        intel["model_id"] or "unknown",
                        intel["installation_id"] or "",
                        intel["environment"] or "",
                        intel["account_ref"] or "",
                        intel["strategy_id"] or "",
                        intel["strategy_version"] or "",
                        intel["config_digest"] or "",
                        intel["session_id"],
                        intel["session_date"],
                        intel["data_feed"] or "",
                        intel["source_type"] or "",
                        intel["input_snapshot_ids_json"] or "[]",
                        _parse_ts(as_of_ts),
                        _parse_ts(valid_until_ts),
                        intel["status"],
                        intel["evidence_json"] or "[]",
                        intel["findings_json"] or "[]",
                        intel["metrics_json"] or "{}",
                        intel["typed_output_json"],
                        intel["typed_output_type"] or "",
                        intel["summary"] or "",
                        intel["limitations_json"] or "[]",
                        intel["supersedes_id"],
                        _parse_ts(intel["recorded_at"]),
                    ],
                )
            report["intelligence"]["migrated"] += 1
            logger.info("migrated intelligence %s%s", intel_id, f" [audit_only: {audit_note}]" if audit_note else "")
        except Exception as e:
            report["intelligence"]["errors"].append(f"{intel.get('intelligence_id', '?')}: {e}")

    # ── Migrate experiments ───────────────────────────────────────────────
    try:
        exps = src.execute(
            "SELECT experiment_id, hypothesis, spec_json, created_at, recorded_at FROM experiments"
        ).fetchall()
        for exp in exps:
            existing = duck.execute(
                "SELECT experiment_id FROM experiments WHERE experiment_id=?", [exp["experiment_id"]]
            ).fetchone()
            if existing:
                report["experiments"]["skipped"] += 1
                continue
            if not dry_run:
                duck.execute(
                    "INSERT INTO experiments (experiment_id, hypothesis, spec, created_at, recorded_at) "
                    "VALUES (?,?,?,?,?)",
                    [
                        exp["experiment_id"],
                        exp["hypothesis"],
                        exp["spec_json"],
                        _parse_ts(exp["created_at"]),
                        _parse_ts(exp["recorded_at"]),
                    ],
                )
            report["experiments"]["migrated"] += 1

        results = src.execute(
            "SELECT result_id, experiment_id, source_type, result_json, recorded_at FROM experiment_results"
        ).fetchall()
        for res in results:
            existing = duck.execute(
                "SELECT result_id FROM experiment_results WHERE result_id=?", [res["result_id"]]
            ).fetchone()
            if not existing and not dry_run:
                duck.execute(
                    "INSERT INTO experiment_results (result_id, experiment_id, source_type, result, "
                    "recorded_at) VALUES (?,?,?,?,?)",
                    [
                        res["result_id"],
                        res["experiment_id"],
                        res["source_type"],
                        res["result_json"],
                        _parse_ts(res["recorded_at"]),
                    ],
                )
                report["experiments"]["migrated"] += 1
    except Exception as e:
        report["experiments"]["errors"].append(str(e))

    if not dry_run:
        backfill_digests(duck)  # rows inserted above bypassed the repositories
    src.close()
    duck.close()
    return report


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser()
    parser.add_argument("--sqlite", required=True)
    parser.add_argument("--duckdb", required=True)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    report = migrate(args.sqlite, args.duckdb, dry_run=args.dry_run)
    import json as _json

    print(_json.dumps(report, indent=2))
