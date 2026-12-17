"""Post-close backend import — the session-debrief's inputs (H1b).

The debrief compares the day's decisions with what happened, so EXECUTIONS and
PERFORMANCE snapshots must be in alt-agi before it runs. alt-backend exposes them on
its read-only export API (``/executions`` / ``/performance?session_id=``); nothing
pushed them automatically, so the debrief routinely found no trades.

Timing (alt-backend): the ORB worker liquidates at close−15m, waits to close+5m,
reconciles, then writes ``session_stats`` and publishes TRADE_OUTCOME at ~close+5–6m.
``GET /sessions/current`` reports ``phase=SESSION_COMPLETE`` only after session_stats is
written. So the import:

* is due at session close + ``IMPORT_DELAY`` (16:10 ET; 13:10 on early-close days),
  on NYSE trading days, only when ``ALT_AGI_BACKEND_BASE_URL`` is configured;
* verifies backend provenance (``is_production_deployment``; fail closed, like
  POST /v1/import/backend) and requires the backend's current session to be this
  session date with ``phase == SESSION_COMPLETE`` — otherwise it polls again every
  ``RETRY_SECONDS``. Waiting for the backend (session not current yet / phase not
  complete) is not a failure and does not consume an attempt; real failures (errors,
  rejected snapshots) are bounded by ``MAX_ATTEMPTS``. Either way the import gives up at
  the wall-clock cutoff ``give_up_at`` = close + ``GIVE_UP_AFTER`` (16:45 ET; 13:45 on
  early-close days) and reports ``incomplete``. The scheduled debrief waits for the
  import until exactly that cutoff (service._defer_for_inputs), so the two stay consistent;
* is once per session and type: export snapshot ids embed ``observed_at`` (every
  export call is a new snapshot), so a type already stored for the backend
  ``session_id`` is not fetched again;
* stores through the canonical snapshot path (api/imports.store_backend_snapshots).

``inputs_status(session_date)`` is what the scheduler passes to the debrief as
``args.inputs`` — ``complete`` | ``incomplete`` | ``pending`` | ``not_configured`` with
the reason and snapshot ids, so the debrief can tell "no trades" (inputs complete,
zero orders) from "inputs missing".

State is in memory (per process) plus the snapshot store itself (the dedupe check);
after a restart the import re-checks the store and does not duplicate snapshots.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from alt_agi.config import settings
from alt_agi.market_calendar import is_trading_day, session_close_et
from alt_agi.storage.duckdb_database import get_duck

logger = logging.getLogger(__name__)

_ET = ZoneInfo("America/New_York")
IMPORT_DELAY = timedelta(minutes=10)
MAX_ATTEMPTS = 8            # failed attempts (waits for SESSION_COMPLETE do not count)
RETRY_SECONDS = 90.0
GIVE_UP_AFTER = timedelta(minutes=45)   # wall-clock cutoff after the (early-close aware) close
IMPORT_TYPES = ("EXECUTIONS", "PERFORMANCE")

# session_date -> {"status", "attempts", "last_attempt_mono", "detail", "snapshot_ids", "session_id"}
_state: dict[str, dict[str, Any]] = {}


def reset() -> None:
    _state.clear()


def due_at(session_date: str) -> datetime | None:
    close = session_close_et(session_date)
    return close + IMPORT_DELAY if close is not None else None


def give_up_at(session_date: str) -> datetime | None:
    """Wall-clock cutoff: after it the import stops and reports ``incomplete``."""
    close = session_close_et(session_date)
    return close + GIVE_UP_AFTER if close is not None else None


def _initial(session_date: str) -> dict[str, Any]:
    return _state.setdefault(session_date, {"status": "pending", "attempts": 0, "waits": 0,
                                            "last_attempt_mono": None,
                                            "detail": "post-close import not attempted yet",
                                            "snapshot_ids": {}, "session_id": None})


def _past_cutoff(session_date: str, now_et: datetime | None) -> bool:
    cutoff = give_up_at(session_date)
    now_et = (now_et or datetime.now(_ET)).astimezone(_ET)
    return cutoff is not None and now_et >= cutoff


def inputs_status(session_date: str, now_et: datetime | None = None) -> dict[str, Any]:
    """Debrief input status for ``args.inputs``."""
    if not settings.BACKEND_BASE_URL:
        return {"status": "not_configured",
                "detail": "ALT_AGI_BACKEND_BASE_URL is not set — EXECUTIONS/PERFORMANCE are not imported "
                          "post-close; only snapshots pushed by the backend are available"}
    st = _initial(session_date)
    status, detail = st["status"], st["detail"]
    if status != "complete":
        if st["attempts"] >= MAX_ATTEMPTS:
            status = "incomplete"
        elif _past_cutoff(session_date, now_et):
            status = "incomplete"
            cutoff = give_up_at(session_date)
            detail = f"gave up at the {cutoff.strftime('%H:%M')} ET cutoff — last: {detail}"
    return {"status": status, "detail": detail, "attempts": st["attempts"], "waits": st.get("waits", 0),
            "snapshot_ids": dict(st["snapshot_ids"]), "backend_session_id": st["session_id"]}


def settled(session_date: str, now_et: datetime | None = None) -> bool:
    """True when the import will not change any more (complete, exhausted, past the
    cutoff or not configured)."""
    s = inputs_status(session_date, now_et)["status"]
    return s in ("complete", "incomplete", "not_configured")


async def _existing(snapshot_type: str, session_id: str) -> str | None:
    db = get_duck()

    def _do():
        return db._db.execute(
            "SELECT snapshot_id FROM snapshots WHERE snapshot_type=? AND session_id=? "
            "ORDER BY recorded_at DESC LIMIT 1", [snapshot_type, session_id]).fetchone()
    row = await db.run_async(_do)
    return row[0] if row else None


async def maybe_import(now_et: datetime | None = None, *, adapter=None) -> dict[str, Any] | None:
    """Run one import attempt for today's session when due (called every scheduler poll)."""
    now_et = (now_et or datetime.now(_ET)).astimezone(_ET)
    session_date = now_et.date().isoformat()
    if not settings.BACKEND_BASE_URL or not is_trading_day(now_et):
        return None
    due = due_at(session_date)
    if due is None or now_et < due:
        return None
    st = _initial(session_date)
    if st["status"] == "complete" or st["attempts"] >= MAX_ATTEMPTS or _past_cutoff(session_date, now_et):
        return inputs_status(session_date, now_et)
    last = st["last_attempt_mono"]
    if last is not None and time.monotonic() - last < RETRY_SECONDS:
        return inputs_status(session_date, now_et)
    st["last_attempt_mono"] = time.monotonic()
    st.pop("_waiting", None)
    try:
        await _attempt(session_date, st, adapter)
    except Exception as exc:   # never let the import break the agent loop
        st["status"], st["detail"] = "pending", f"import attempt failed: {type(exc).__name__}: {str(exc)[:300]}"
    if st.pop("_waiting", False):
        # The backend has not finished the session yet: a wait, not a failed attempt.
        st["waits"] = st.get("waits", 0) + 1
        logger.info("agent_tier: post-close import %s waiting (%d): %s", session_date, st["waits"], st["detail"])
        return inputs_status(session_date, now_et)
    if st["status"] != "complete" and st["attempts"] < MAX_ATTEMPTS:
        st["attempts"] += 1
    level = logging.INFO if st["status"] == "complete" else logging.WARNING
    logger.log(level, "agent_tier: post-close import %s attempt %d: %s — %s", session_date,
               st["attempts"], st["status"], st["detail"])
    return inputs_status(session_date, now_et)


async def _attempt(session_date: str, st: dict[str, Any], adapter) -> None:
    from alt_agi.adapters.backend import BackendAdapter  # noqa: PLC0415
    from alt_agi.api.imports import store_backend_snapshots  # noqa: PLC0415
    adapter = adapter or BackendAdapter()
    cap = await adapter.capabilities()
    if not cap.get("is_production_deployment", False):
        st["status"], st["detail"] = "pending", (
            "backend exporter is not a production deployment (PROVENANCE_REJECTED) — refusing to import")
        st["attempts"] = MAX_ATTEMPTS   # retrying cannot fix provenance
        return
    current = await adapter.current_session()
    payload = current.get("payload") if isinstance(current, dict) else None
    payload = payload if isinstance(payload, dict) else {}
    if payload.get("session_date") != session_date:
        st["status"], st["detail"] = "pending", (
            f"backend current session is {payload.get('session_date')!r}, not {session_date}")
        st["_waiting"] = True
        return
    if payload.get("phase") != "SESSION_COMPLETE":
        st["status"], st["detail"] = "pending", (
            f"backend session phase is {payload.get('phase')!r}; waiting for SESSION_COMPLETE")
        st["_waiting"] = True
        return
    session_id = str(payload.get("session_id") or "")
    if not session_id:
        st["status"], st["detail"] = "pending", "backend current session has no session_id"
        return
    st["session_id"] = session_id
    problems: list[str] = []
    fetch = {"EXECUTIONS": adapter.get_executions, "PERFORMANCE": adapter.get_performance}
    for snapshot_type in IMPORT_TYPES:
        existing = await _existing(snapshot_type, session_id)
        if existing:
            st["snapshot_ids"][snapshot_type] = existing
            continue
        snap = await fetch[snapshot_type](session_id)
        result = await store_backend_snapshots([snap] if isinstance(snap, dict) else [])
        if result["snapshot_ids"]:
            st["snapshot_ids"][snapshot_type] = result["snapshot_ids"][0]
        else:
            problems.append(f"{snapshot_type}: {result['rejected'] or 'backend returned nothing'}")
    if problems:
        st["status"], st["detail"] = "pending", "; ".join(str(p)[:300] for p in problems)
    else:
        st["status"], st["detail"] = "complete", (
            f"imported/found {sorted(st['snapshot_ids'])} for backend session {session_id}")
