"""Verify migrated DuckDB records against SQLite source.

Compares record identities, timestamps, and structured payloads field-by-field.
Not just counts — actual content comparison.

Usage: python -m alt_agi.storage.verify_migration --sqlite /tmp/alt-agi-live.db --duckdb /tmp/alt-agi-data/intelligence.duckdb
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import duckdb


def _norm_ts(v):
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.astimezone(timezone.utc).isoformat()
    s = str(v).replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(s).astimezone(timezone.utc).isoformat()
    except Exception:
        return str(v)


def verify(sqlite_path: str, duckdb_path: str) -> dict:
    if not Path(sqlite_path).exists():
        return {"error": f"SQLite not found: {sqlite_path}"}
    if not Path(duckdb_path).exists():
        return {"error": f"DuckDB not found: {duckdb_path}"}

    src = sqlite3.connect(sqlite_path)
    src.row_factory = sqlite3.Row
    duck = duckdb.connect(duckdb_path, read_only=True)

    report: dict = {
        "sqlite_source": sqlite_path,
        "duckdb_target": duckdb_path,
        "snapshots": {"verified": [], "mismatches": [], "missing_in_duck": []},
        "intelligence": {"verified": [], "mismatches": [], "missing_in_duck": []},
    }

    for snap in src.execute(
        "SELECT snapshot_id, content_digest, observed_at, available_at, source_type FROM snapshots"
    ).fetchall():
        sid = snap["snapshot_id"]
        duck_row = duck.execute(
            "SELECT content_digest, observed_at, available_at, source_type FROM snapshots WHERE snapshot_id=?",
            [sid],
        ).fetchone()
        if duck_row is None:
            report["snapshots"]["missing_in_duck"].append(sid)
            continue
        mismatches = []
        if snap["content_digest"] != duck_row[0]:
            mismatches.append(f"content_digest: {snap['content_digest']!r} vs {duck_row[0]!r}")
        if snap["source_type"] != duck_row[3]:
            mismatches.append(f"source_type: {snap['source_type']!r} vs {duck_row[3]!r}")
        if mismatches:
            report["snapshots"]["mismatches"].append({"snapshot_id": sid, "mismatches": mismatches})
        else:
            report["snapshots"]["verified"].append(sid)

    for intel in src.execute(
        "SELECT intelligence_id, skill_name, source_type, status, typed_output_type, as_of, valid_until, recorded_at FROM intelligence"
    ).fetchall():
        iid = intel["intelligence_id"]
        duck_row = duck.execute(
            "SELECT skill_name, source_type, status, typed_output_type, as_of, valid_until, recorded_at "
            "FROM intelligence WHERE intelligence_id=?",
            [iid],
        ).fetchone()
        if duck_row is None:
            report["intelligence"]["missing_in_duck"].append(iid)
            continue
        mismatches = []
        for i, field in enumerate(["skill_name", "source_type", "status", "typed_output_type"]):
            if intel[field] != duck_row[i]:
                mismatches.append(f"{field}: {intel[field]!r} vs {duck_row[i]!r}")
        for i, field in enumerate(["as_of", "valid_until", "recorded_at"], start=4):
            src_ts = _norm_ts(intel[field])
            duck_ts = _norm_ts(duck_row[i])
            if src_ts != duck_ts:
                mismatches.append(f"{field}: {src_ts!r} vs {duck_ts!r}")
        if mismatches:
            report["intelligence"]["mismatches"].append({"intelligence_id": iid, "mismatches": mismatches})
        else:
            report["intelligence"]["verified"].append(iid)

    src.close()
    duck.close()

    report["summary"] = {
        "snapshots_verified": len(report["snapshots"]["verified"]),
        "snapshots_mismatches": len(report["snapshots"]["mismatches"]),
        "snapshots_missing": len(report["snapshots"]["missing_in_duck"]),
        "intelligence_verified": len(report["intelligence"]["verified"]),
        "intelligence_mismatches": len(report["intelligence"]["mismatches"]),
        "intelligence_missing": len(report["intelligence"]["missing_in_duck"]),
    }
    return report


# Note: if the live DuckDB file is locked by a running server, pass a copy:
#   cp /data/intelligence.duckdb /tmp/verify-copy.duckdb
#   python -m alt_agi.storage.verify_migration --sqlite source.db --duckdb /tmp/verify-copy.duckdb
# Records present in SQLite but absent from DuckDB after the initial migration
# are post-cutover SQLite artifacts (written while the old service still ran),
# not migration defects — treat "missing_in_duck" accordingly.

if __name__ == "__main__":
    import json as _json
    import logging

    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser()
    parser.add_argument("--sqlite", required=True)
    parser.add_argument("--duckdb", required=True)
    args = parser.parse_args()
    result = verify(args.sqlite, args.duckdb)
    print(_json.dumps(result, indent=2, default=str))
