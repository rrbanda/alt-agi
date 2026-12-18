"""Record freshness vs. premarket deadlines for one ET trading session.

Expected records (ET deadlines, trading days only):

| check                  | typed_output_type        | deadline |
|------------------------|--------------------------|----------|
| premarket_regime       | MarketRegimeAssessment   | 08:55    |
| event_calendar         | EventCalendar            | 09:00    |
| premarket_scan         | PremktScanResult         | 09:28    |
| premarket_rescan_late  | PremktScanResult (late)  | 09:28    |
| eligibility            | EligibilityAssessment    | 09:28    |
| ranking_session        | CandidateRanking (deterministic) | 09:45 |
| ranking                | CandidateRanking         | CANDIDATES snapshot recorded_at + 5 min |

``ranking_session`` catches the case the per-snapshot ``ranking`` check cannot: the
09:35–10:00 CANDIDATES pull never succeeded, so there is no snapshot (``ranking`` stays
``NOT_EXPECTED``) and no ranking for the session at all.

Status per check:
- ``OK``        a COMPLETE record was recorded at or before the deadline
- ``LATE``      the first COMPLETE record arrived after the deadline
- ``DEGRADED``  only INSUFFICIENT_DATA records exist (provider outage)
- ``MISSING``   no record and the deadline has passed
- ``PENDING``   no record yet, deadline still ahead
- ``NOT_EXPECTED`` ranking only: no CANDIDATES snapshot for the session yet
- ``NOT_A_SESSION`` weekend / NYSE holiday (every check)

Reads are scoped to operational source types (PUBLIC_OBSERVATION, PAPER_ACTUAL,
LIVE_ACTUAL); fixtures and research records never satisfy a check.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import date, datetime, time as dtime, UTC
from typing import Any
from collections.abc import Callable

from alt_agi import observability
from alt_agi.contracts.core import OPERATIONAL_SOURCE_TYPES
from alt_agi.market_calendar import ET, is_trading_day, session_date_et

logger = logging.getLogger(__name__)

RANKING_SLA_SECONDS = 300
_OPERATIONAL = tuple(sorted(OPERATIONAL_SOURCE_TYPES))  # SQL IN-list parameters
_SEVERITY = {"NOT_A_SESSION": 0, "NOT_EXPECTED": 0, "OK": 0, "PENDING": 1, "DEGRADED": 2, "LATE": 2, "MISSING": 3}


@dataclass(frozen=True)
class Expectation:
    check: str
    typed_output_type: str
    deadline_et: tuple[int, int]
    scan_slot: str | None = None
    deterministic_only: bool = False  # only model_id='deterministic' records satisfy it


EXPECTATIONS: tuple[Expectation, ...] = (
    Expectation("premarket_regime", "MarketRegimeAssessment", (8, 55)),
    Expectation("event_calendar", "EventCalendar", (9, 0)),
    Expectation("premarket_scan", "PremktScanResult", (9, 28)),
    Expectation("premarket_rescan_late", "PremktScanResult", (9, 28), scan_slot="late"),
    Expectation("eligibility", "EligibilityAssessment", (9, 28)),
    # Session-level ranking deadline, independent of whether a CANDIDATES snapshot arrived.
    Expectation("ranking_session", "CandidateRanking", (9, 45), deterministic_only=True),
)


def _iso(ts: float | None) -> str | None:
    return datetime.fromtimestamp(ts, UTC).isoformat() if ts is not None else None


async def _load_rows(db, session_date: str) -> tuple[list[dict], list[dict]]:
    types = sorted({e.typed_output_type for e in EXPECTATIONS} | {"CandidateRanking"})
    ph_t = ",".join("?" * len(types))
    ph_s = ",".join("?" * len(_OPERATIONAL))

    def _do():
        intel = db._db.execute(
            f"""SELECT intelligence_id, typed_output_type, status, epoch(recorded_at),
                       json_extract_string(metrics, '$.scan_slot'),
                       json_extract_string(typed_output, '$.candidate_snapshot_id'),
                       json_extract_string(typed_output, '$.candidate_content_digest'),
                       environment, strategy_id, model_id
                FROM intelligence
                WHERE session_date = ? AND typed_output_type IN ({ph_t}) AND source_type IN ({ph_s})
                ORDER BY recorded_at""",
            [session_date, *types, *_OPERATIONAL],
        ).fetchall()
        snaps = db._db.execute(
            f"""SELECT snapshot_id, content_digest, epoch(recorded_at), environment, strategy_id
                FROM snapshots
                WHERE session_date = ? AND snapshot_type = 'CANDIDATES' AND source_type IN ({ph_s})
                ORDER BY recorded_at""",
            [session_date, *_OPERATIONAL],
        ).fetchall()
        return intel, snaps

    intel, snaps = await db.run_async(_do)
    intel_rows = [
        dict(
            zip(
                (
                    "intelligence_id",
                    "typed_output_type",
                    "status",
                    "recorded_ts",
                    "scan_slot",
                    "candidate_snapshot_id",
                    "candidate_content_digest",
                    "environment",
                    "strategy_id",
                    "model_id",
                ),
                r,
            )
        )
        for r in intel
    ]
    snap_rows = [
        dict(zip(("snapshot_id", "content_digest", "recorded_ts", "environment", "strategy_id"), r)) for r in snaps
    ]
    return intel_rows, snap_rows


def _status(records: list[dict], deadline_ts: float, now_ts: float) -> tuple[str, dict | None]:
    complete = [r for r in records if r["status"] == "COMPLETE"]
    if complete:
        first = complete[0]
        return ("OK" if first["recorded_ts"] <= deadline_ts else "LATE"), first
    if records:
        return "DEGRADED", None
    return ("MISSING" if now_ts > deadline_ts else "PENDING"), None


def evaluate(session_date: str, now: datetime, intel_rows: list[dict], snap_rows: list[dict]) -> dict[str, Any]:
    """Pure evaluation — separated from DB access for tests."""
    day = date.fromisoformat(session_date)
    trading = is_trading_day(day)
    now_ts = now.timestamp()
    checks: list[dict[str, Any]] = []

    for exp in EXPECTATIONS:
        deadline = datetime.combine(day, dtime(*exp.deadline_et), tzinfo=ET)
        recs = [
            r
            for r in intel_rows
            if r["typed_output_type"] == exp.typed_output_type
            and (exp.scan_slot is None or r.get("scan_slot") == exp.scan_slot)
            and (not exp.deterministic_only or r.get("model_id") == "deterministic")
        ]
        latest = recs[-1] if recs else None
        if not trading:
            status, first = "NOT_A_SESSION", None
        else:
            status, first = _status(recs, deadline.timestamp(), now_ts)
        checks.append(
            {
                "check": exp.check,
                "typed_output_type": exp.typed_output_type,
                "deadline_et": f"{exp.deadline_et[0]:02d}:{exp.deadline_et[1]:02d}",
                "deadline_utc": deadline.astimezone(UTC).isoformat(),
                "status": status,
                "record_count": len(recs),
                "first_complete_recorded_at": _iso(first["recorded_ts"]) if first else None,
                "latest_recorded_at": _iso(latest["recorded_ts"]) if latest else None,
                "latest_intelligence_id": latest["intelligence_id"] if latest else None,
                "latest_record_status": latest["status"] if latest else None,
                "age_seconds": round(now_ts - latest["recorded_ts"], 1) if latest else None,
            }
        )

    rankings = [r for r in intel_rows if r["typed_output_type"] == "CandidateRanking"]
    per_snapshot: list[dict[str, Any]] = []
    for snap in snap_rows:
        deadline_ts = snap["recorded_ts"] + RANKING_SLA_SECONDS
        matches = [
            r
            for r in rankings
            if r.get("candidate_snapshot_id") == snap["snapshot_id"]
            or (snap.get("content_digest") and r.get("candidate_content_digest") == snap["content_digest"])
        ]
        status, first = ("NOT_A_SESSION", None) if not trading else _status(matches, deadline_ts, now_ts)
        per_snapshot.append(
            {
                "snapshot_id": snap["snapshot_id"],
                "environment": snap["environment"],
                "strategy_id": snap["strategy_id"],
                "snapshot_recorded_at": _iso(snap["recorded_ts"]),
                "deadline_utc": _iso(deadline_ts),
                "status": status,
                "ranking_intelligence_id": first["intelligence_id"] if first else None,
                "ranking_recorded_at": _iso(first["recorded_ts"]) if first else None,
                "lag_seconds": round(first["recorded_ts"] - snap["recorded_ts"], 1) if first else None,
            }
        )
    if not trading:
        rank_status = "NOT_A_SESSION"
    elif not per_snapshot:
        rank_status = "NOT_EXPECTED"
    else:
        rank_status = max((p["status"] for p in per_snapshot), key=lambda s: _SEVERITY.get(s, 0))
    latest_rank = rankings[-1] if rankings else None
    checks.append(
        {
            "check": "ranking",
            "typed_output_type": "CandidateRanking",
            "deadline_et": f"CANDIDATES snapshot + {RANKING_SLA_SECONDS // 60} min",
            "deadline_utc": None,
            "status": rank_status,
            "record_count": len(rankings),
            "first_complete_recorded_at": None,
            "latest_recorded_at": _iso(latest_rank["recorded_ts"]) if latest_rank else None,
            "latest_intelligence_id": latest_rank["intelligence_id"] if latest_rank else None,
            "latest_record_status": latest_rank["status"] if latest_rank else None,
            "age_seconds": round(now_ts - latest_rank["recorded_ts"], 1) if latest_rank else None,
        }
    )

    overall = "NOT_A_SESSION" if not trading else max((c["status"] for c in checks), key=lambda s: _SEVERITY.get(s, 0))
    return {
        "session_date": session_date,
        "is_trading_day": trading,
        "evaluated_at": now.astimezone(UTC).isoformat(),
        "overall": overall,
        "checks": checks,
        "rankings": per_snapshot,
    }


async def compute_freshness(db, session_date: str | None = None, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    sd = session_date or session_date_et(now)
    intel_rows, snap_rows = await _load_rows(db, sd)
    result = evaluate(sd, now, intel_rows, snap_rows)
    if sd == session_date_et(now):
        update_gauges(result)
    return result


def update_gauges(result: dict[str, Any]) -> None:
    observability.TRADING_SESSION_TODAY.set(1 if result["is_trading_day"] else 0)
    observability.FRESHNESS_LAST_EVAL.set(datetime.now(UTC).timestamp())
    for c in result["checks"]:
        observability.RECORD_AGE.labels(type=c["check"]).set(c["age_seconds"] if c["age_seconds"] is not None else -1)
        observability.RECORD_MISSING.labels(type=c["check"]).set(1 if c["status"] == "MISSING" else 0)
        observability.RECORD_LATE.labels(type=c["check"]).set(1 if c["status"] in ("LATE", "DEGRADED") else 0)


async def refresh_db_gauges(db) -> None:
    from alt_agi.config import settings  # noqa: PLC0415

    stats = await db.table_stats()
    for table, n in (stats.get("tables") or {}).items():
        if n >= 0:
            observability.DB_TABLE_ROWS.labels(table=table).set(n)
    observability.DB_ROW_THRESHOLD.set(settings.DB_ALERT_ROW_THRESHOLD)
    disk = db_disk_usage(settings.db_url, settings.DB_VOLUME_SIZE_BYTES)
    if disk is not None:
        observability.DB_FILE_SIZE.set(disk["file_bytes"])
        observability.DB_VOLUME_SIZE.set(disk["volume_bytes"])
        observability.DB_VOLUME_FREE.set(disk["free_bytes"])


def db_disk_usage(db_path: str, configured_volume_bytes: int = 0) -> dict[str, int] | None:
    """DuckDB file (+ WAL) size and the volume's size / free bytes; None for :memory:."""
    import os  # noqa: PLC0415
    import shutil  # noqa: PLC0415

    if not db_path or db_path == ":memory:":
        return None
    file_bytes = 0
    for path in (db_path, db_path + ".wal"):
        try:
            file_bytes += os.path.getsize(path)
        except OSError:
            pass
    try:
        usage = shutil.disk_usage(os.path.dirname(db_path) or ".")
    except OSError:
        return None
    return {
        "file_bytes": file_bytes,
        "volume_bytes": configured_volume_bytes if configured_volume_bytes > 0 else usage.total,
        "free_bytes": usage.free,
    }


async def run_monitor(get_db: Callable[[], Any], interval_seconds: float = 60.0) -> None:
    """Background loop keeping freshness and DB gauges current for Prometheus."""
    while True:
        try:
            db = get_db()
            await compute_freshness(db)
            await refresh_db_gauges(db)
            from alt_agi.ops.alerts import refresh as refresh_alerts  # noqa: PLC0415

            await refresh_alerts(db)  # worker-alert TTL expiry + alert/heartbeat gauges
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("ops: freshness monitor iteration failed: %s", exc)
        await asyncio.sleep(interval_seconds)


__all__ = ["EXPECTATIONS", "compute_freshness", "evaluate", "run_monitor", "update_gauges"]
