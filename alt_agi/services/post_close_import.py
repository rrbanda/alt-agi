"""Post-close backend import — the session-debrief's inputs (H1b).

A backend data import, not agent work: it lives in services/ (moved from agent_tier/,
which keeps a re-export shim) and runs as the scheduler job ``agent.post_close_import``
(:func:`run_job`); the agent tier only reads :func:`inputs_status` / :func:`settled`.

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
* stores through the canonical snapshot path (services/backend_import.store_backend_snapshots);
* additionally, **best effort**, imports the session's DECISION snapshot (alt-backend
  ``/decisions?session_id=``: per-decision tier, baseline / shadow / actual quantity) for
  the intelligence-gate value check (analytics/intel_gate_value.py). It never affects the
  import status, ``inputs_status`` or the debrief: any error is a WARNING plus
  ``altagi_backend_decision_imports{outcome}``. The stored id is deterministic
  (``decision-<session>-<digest of the decisions>``), so retries and restarts never
  duplicate it; it is retried (bounded, ``DECISION_MAX_ATTEMPTS``) until the cutoff,
  including after the EXECUTIONS / PERFORMANCE import completed.

``inputs_status(session_date)`` is what the scheduler passes to the debrief as
``args.inputs`` — ``complete`` | ``incomplete`` | ``pending`` | ``not_configured`` with
the reason and snapshot ids, so the debrief can tell "no trades" (inputs complete,
zero orders) from "inputs missing".

State is in memory (per process) plus the snapshot store itself (the dedupe check);
after a restart the import re-checks the store and does not duplicate snapshots.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from alt_agi.config import settings
from alt_agi.market_calendar import is_trading_day, session_close_et
from alt_agi.runtime import get_runtime
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.repos.account_evidence import AccountEvidenceQueries


def _as_dict(value: Any) -> dict[str, Any]:
    """``value`` if it is a dict, else a new empty dict."""
    return value if isinstance(value, dict) else {}


logger = logging.getLogger(__name__)

_ET = ZoneInfo("America/New_York")
IMPORT_DELAY = timedelta(minutes=10)
MAX_ATTEMPTS = 8  # failed attempts (waits for SESSION_COMPLETE do not count)
RETRY_SECONDS = 90.0
GIVE_UP_AFTER = timedelta(minutes=45)  # wall-clock cutoff after the (early-close aware) close
IMPORT_TYPES = ("EXECUTIONS", "PERFORMANCE")
DECISION_MAX_ATTEMPTS = 3  # best-effort DECISION import tries per session (never gates completeness)


@dataclass
class PostCloseImportState:
    # session_date -> {"status", "attempts", "last_attempt_mono", "detail", "snapshot_ids", "session_id", ...}
    sessions: dict[str, dict[str, Any]] = field(default_factory=dict)


def state() -> PostCloseImportState:
    """This process's post-close import progress (per session date; in memory)."""
    return get_runtime().slot(PostCloseImportState)


def reset() -> None:
    state().sessions.clear()


def due_at(session_date: str) -> datetime | None:
    close = session_close_et(session_date)
    return close + IMPORT_DELAY if close is not None else None


def give_up_at(session_date: str) -> datetime | None:
    """Wall-clock cutoff: after it the import stops and reports ``incomplete``."""
    close = session_close_et(session_date)
    return close + GIVE_UP_AFTER if close is not None else None


def _initial(session_date: str) -> dict[str, Any]:
    return state().sessions.setdefault(
        session_date,
        {
            "status": "pending",
            "attempts": 0,
            "waits": 0,
            "last_attempt_mono": None,
            "detail": "post-close import not attempted yet",
            "snapshot_ids": {},
            "session_id": None,
            "decision": {"status": "pending", "attempts": 0, "snapshot_id": None, "detail": None},
        },
    )


def _past_cutoff(session_date: str, now_et: datetime | None) -> bool:
    cutoff = give_up_at(session_date)
    now_et = (now_et or datetime.now(_ET)).astimezone(_ET)
    return cutoff is not None and now_et >= cutoff


def inputs_status(session_date: str, now_et: datetime | None = None) -> dict[str, Any]:
    """Debrief input status for ``args.inputs``."""
    if not settings.BACKEND_BASE_URL:
        return {
            "status": "not_configured",
            "detail": "ALT_AGI_BACKEND_BASE_URL is not set — EXECUTIONS/PERFORMANCE are not imported "
            "post-close; only snapshots pushed by the backend are available",
        }
    st = _initial(session_date)
    status, detail = st["status"], st["detail"]
    if status != "complete":
        if st["attempts"] >= MAX_ATTEMPTS:
            status = "incomplete"
        elif _past_cutoff(session_date, now_et):
            status = "incomplete"
            cutoff = give_up_at(session_date)
            assert cutoff is not None  # _past_cutoff is only true when there is a cutoff
            detail = f"gave up at the {cutoff.strftime('%H:%M')} ET cutoff — last: {detail}"
    return {
        "status": status,
        "detail": detail,
        "attempts": st["attempts"],
        "waits": st.get("waits", 0),
        "snapshot_ids": dict(st["snapshot_ids"]),
        "backend_session_id": st["session_id"],
    }


def settled(session_date: str, now_et: datetime | None = None) -> bool:
    """True when the import will not change any more (complete, exhausted, past the
    cutoff or not configured)."""
    s = inputs_status(session_date, now_et)["status"]
    return s in ("complete", "incomplete", "not_configured")


async def _existing(snapshot_type: str, session_id: str) -> str | None:
    """The stored snapshot of this type for the backend session — account-sourced and from a
    trusted producer only, so a row planted by another write token cannot block the import."""
    from alt_agi.services.provenance import trusted_evidence_sql  # noqa: PLC0415

    return await AccountEvidenceQueries(get_duck()).latest_session_snapshot_id(
        snapshot_type, session_id, trusted_evidence_sql(snapshot_type)
    )


async def _trade_outcome_for(session_date: str) -> str | None:
    """The latest operational TRADE_OUTCOME (pushed by the worker) for the session date —
    account-sourced rows only (never a fixture / replay row)."""
    from alt_agi.services.provenance import trusted_evidence_sql  # noqa: PLC0415

    return await AccountEvidenceQueries(get_duck()).latest_trade_outcome_id(
        session_date, trusted_evidence_sql("TRADE_OUTCOME")
    )


async def _executions_had_fills(snapshot_id: str | None) -> bool:
    """True when the session's EXECUTIONS snapshot shows a filled order (or is unknown —
    fail toward waiting for TRADE_OUTCOME)."""
    if not snapshot_id:
        return True
    from alt_agi.storage.duckdb_repositories import SnapshotRepo  # noqa: PLC0415

    snap = await SnapshotRepo(get_duck()).get_by_id(snapshot_id)
    payload = (snap or {}).get("payload")
    orders = payload.get("orders") if isinstance(payload, dict) else None
    if not isinstance(orders, list):
        return True
    for o in orders:
        try:
            if isinstance(o, dict) and float(o.get("filled_qty") or 0) > 0:
                return True
        except (TypeError, ValueError):
            return True
    return False


def _import_session(now_et: datetime) -> str | None:
    """Today's session date when the post-close import is configured, a trading day and due."""
    session_date = now_et.date().isoformat()
    if not settings.BACKEND_BASE_URL or not is_trading_day(now_et):
        return None
    due = due_at(session_date)
    if due is None or now_et < due:
        return None
    return session_date


def _import_finished(st: dict[str, Any], session_date: str, now_et: datetime) -> bool:
    return st["status"] == "complete" or st["attempts"] >= MAX_ATTEMPTS or _past_cutoff(session_date, now_et)


def _retry_too_soon(st: dict[str, Any]) -> bool:
    last = st["last_attempt_mono"]
    return last is not None and time.monotonic() - last < RETRY_SECONDS


async def run_job() -> None:
    """Scheduler job body: one :func:`maybe_import` poll; errors are logged, never raised."""
    try:
        await maybe_import()
    except Exception:
        logger.error("agent_tier: post-close import error", exc_info=True)


async def maybe_import(now_et: datetime | None = None, *, adapter=None) -> dict[str, Any] | None:
    """Run one import attempt for today's session when due (called every scheduler poll)."""
    now_et = (now_et or datetime.now(_ET)).astimezone(_ET)
    session_date = _import_session(now_et)
    if session_date is None:
        return None
    st = _initial(session_date)
    if _import_finished(st, session_date, now_et):
        if st["status"] == "complete" and not _past_cutoff(session_date, now_et):
            await _retry_decisions(st, adapter)
        return inputs_status(session_date, now_et)
    if _retry_too_soon(st):
        return inputs_status(session_date, now_et)
    st["last_attempt_mono"] = time.monotonic()
    st.pop("_waiting", None)
    try:
        await _attempt(session_date, st, adapter)
    except Exception as exc:  # never let the import break the agent loop
        st["status"], st["detail"] = "pending", f"import attempt failed: {type(exc).__name__}: {str(exc)[:300]}"
    _count_attempt(session_date, st)
    return inputs_status(session_date, now_et)


def _count_attempt(session_date: str, st: dict[str, Any]) -> None:
    """Book the attempt just made: a wait for the backend, or a (bounded) attempt."""
    if st.pop("_waiting", False):
        # The backend has not finished the session yet: a wait, not a failed attempt.
        st["waits"] = st.get("waits", 0) + 1
        logger.info("agent_tier: post-close import %s waiting (%d): %s", session_date, st["waits"], st["detail"])
        return
    if st["status"] != "complete" and st["attempts"] < MAX_ATTEMPTS:
        st["attempts"] += 1
    level = logging.INFO if st["status"] == "complete" else logging.WARNING
    logger.log(
        level,
        "agent_tier: post-close import %s attempt %d: %s — %s",
        session_date,
        st["attempts"],
        st["status"],
        st["detail"],
    )


def _pending(st: dict[str, Any], detail: str, *, waiting: bool = False) -> None:
    st["status"], st["detail"] = "pending", detail
    if waiting:
        st["_waiting"] = True


async def _completed_session_id(session_date: str, st: dict[str, Any], adapter) -> str | None:
    """The backend session id once provenance is verified and the session is complete for
    ``session_date``; otherwise records why in ``st`` and returns None."""
    cap = await adapter.capabilities()
    if not cap.get("is_production_deployment", False):
        _pending(st, "backend exporter is not a production deployment (PROVENANCE_REJECTED) — refusing to import")
        st["attempts"] = MAX_ATTEMPTS  # retrying cannot fix provenance
        return None
    current = await adapter.current_session()
    payload = _as_dict(current.get("payload") if isinstance(current, dict) else None)
    if payload.get("session_date") != session_date:
        _pending(st, f"backend current session is {payload.get('session_date')!r}, not {session_date}", waiting=True)
        return None
    if payload.get("phase") != "SESSION_COMPLETE":
        _pending(st, f"backend session phase is {payload.get('phase')!r}; waiting for SESSION_COMPLETE", waiting=True)
        return None
    session_id = str(payload.get("session_id") or "")
    if not session_id:
        _pending(st, "backend current session has no session_id")
        return None
    return session_id


async def _import_types(session_id: str, st: dict[str, Any], adapter) -> list[str]:
    """Fetch and store every IMPORT_TYPES snapshot not stored yet; the problems found."""
    from alt_agi.services.backend_import import store_backend_snapshots  # noqa: PLC0415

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
    return problems


async def _settle(session_date: str, session_id: str, st: dict[str, Any], problems: list[str]) -> None:
    """Import status from the stored snapshots and the worker's TRADE_OUTCOME."""
    if problems:
        _pending(st, "; ".join(str(p)[:300] for p in problems))
        return
    trade_outcome = await _trade_outcome_for(session_date)
    if trade_outcome is None and not await _executions_had_fills(st["snapshot_ids"].get("EXECUTIONS")):
        # The worker publishes TRADE_OUTCOME only when positions closed; nothing filled today
        # means nothing to wait for.
        st["status"], st["detail"] = (
            "complete",
            f"imported/found {sorted(st['snapshot_ids'])} for backend session {session_id} "
            "(no fills — no TRADE_OUTCOME expected)",
        )
    elif trade_outcome is None:
        # The worker pushes TRADE_OUTCOME itself (orb_eod, ~close+5 min), independently of
        # this import; the debrief's per-trade explanations need it. Wait for it (not a
        # failed attempt) until the give-up cutoff, then the debrief runs without it.
        _pending(
            st,
            f"EXECUTIONS/PERFORMANCE stored; waiting for the worker's TRADE_OUTCOME for {session_date}",
            waiting=True,
        )
    else:
        st["trade_outcome_id"] = trade_outcome  # snapshot_ids stays the imported types
        st["status"], st["detail"] = (
            "complete",
            f"imported/found {sorted(st['snapshot_ids'])} for backend session {session_id}",
        )


async def _attempt(session_date: str, st: dict[str, Any], adapter) -> None:
    from alt_agi.adapters.backend import BackendAdapter  # noqa: PLC0415

    adapter = adapter or BackendAdapter()
    session_id = await _completed_session_id(session_date, st, adapter)
    if session_id is None:
        return
    st["session_id"] = session_id
    problems = await _import_types(session_id, st, adapter)
    await _settle(session_date, session_id, st, problems)
    try:  # best effort: never changes the EXECUTIONS / PERFORMANCE result above
        await import_decisions(st, adapter)
    except Exception as exc:
        logger.warning("agent_tier: DECISION import failed: %s: %s", type(exc).__name__, str(exc)[:300])
    try:  # best effort, same rules: refusal reasons + blocked-entry lever effects
        await import_signals(st, adapter)
    except Exception as exc:
        logger.warning("agent_tier: SIGNALS import failed: %s: %s", type(exc).__name__, str(exc)[:300])


def signals_snapshot_id(session_id: str, signals: list[Any]) -> str:
    """Deterministic SIGNALS snapshot id (same session + same signals → same id)."""
    digest = hashlib.sha256(json.dumps(signals, sort_keys=True, default=str).encode()).hexdigest()
    return f"signals-{session_id[:32]}-{digest[:16]}"


def _best_effort_slot(st: dict[str, Any], key: str) -> dict[str, Any] | None:
    """The best-effort import state ``st[key]`` with this attempt counted, or None when it
    is already stored / exhausted."""
    x = st.setdefault(key, {"status": "pending", "attempts": 0, "snapshot_id": None, "detail": None})
    # "empty" is NOT terminal: rows may still be written, so it is retried (bounded by
    # DECISION_MAX_ATTEMPTS / the cutoff) like an unavailable export
    if x.get("status") in ("stored", "exists") or x.get("attempts", 0) >= DECISION_MAX_ATTEMPTS:
        return None
    x["attempts"] = x.get("attempts", 0) + 1
    x["last_mono"] = time.monotonic()
    return x


def _deterministic_body(snap: dict[str, Any], snap_id: str, session_id: str) -> dict[str, Any]:
    """The export snapshot re-keyed to its deterministic id (content digest = id suffix)."""
    ctx = _as_dict(snap.get("context"))
    return {
        **snap,
        "snapshot_id": snap_id,
        "content_digest": snap_id.rsplit("-", 1)[-1],
        "context": {**ctx, "session_id": ctx.get("session_id") or session_id},
    }


def _rejection_errors(result: dict[str, Any]) -> list[str]:
    return [str(e) for r in result["rejected"] for e in r.get("errors", [])]


def _only_conflicts(errors: list[str]) -> bool:
    """Same deterministic id + "Conflicting content" = the same rows are already stored."""
    return bool(errors) and all("Conflicting content" in e for e in errors)


async def _best_effort_import(st: dict[str, Any], key: str, snapshot_type: str, fetch_and_store) -> tuple[str, str]:
    """(outcome, detail) of one best-effort import of ``snapshot_type``; never raises."""
    session_id = str(st.get("session_id") or "")
    slot = st[key]
    try:
        existing = await _existing(snapshot_type, session_id) if session_id else None
        if not session_id:
            return "error", "no backend session_id"
        if existing:
            slot["snapshot_id"] = existing
            return "exists", f"already stored: {existing}"
        return await fetch_and_store(session_id, slot)
    except Exception as exc:
        return "error", f"{type(exc).__name__}: {str(exc)[:300]}"


async def import_signals(st: dict[str, Any], adapter) -> str:
    """Best-effort SIGNALS import for ``st["session_id"]`` (the refusal reasons the
    Operator Copilot and the lever registry read). Never raises; never changes the import
    status. Bounded by DECISION_MAX_ATTEMPTS; retried with the DECISION retry."""
    s = _best_effort_slot(st, "signals")
    if s is None:
        return st["signals"]["status"]
    session_id = str(st.get("session_id") or "")

    async def _fetch_and_store(sid: str, slot: dict[str, Any]) -> tuple[str, str]:
        return await _fetch_and_store_signals(sid, adapter, slot)

    outcome, detail = await _best_effort_import(st, "signals", "SIGNALS", _fetch_and_store)
    s["status"], s["detail"] = outcome, detail
    log = logger.warning if outcome in ("error", "unavailable") else logger.info
    log("agent_tier: SIGNALS import for session %s: %s (%s)", session_id, outcome, detail)
    return outcome


async def _fetch_and_store_signals(session_id: str, adapter, s: dict[str, Any]) -> tuple[str, str]:
    from alt_agi.services.backend_import import store_backend_snapshots  # noqa: PLC0415
    from alt_agi.storage.duckdb_repositories import SnapshotRepo  # noqa: PLC0415

    snap = await adapter.get_signals(session_id)
    payload = _as_dict(snap.get("payload")) if isinstance(snap, dict) else {}
    signals = payload.get("signals")
    if not isinstance(snap, dict) or snap.get("snapshot_type") != "SIGNALS":
        return "unavailable", "backend SIGNALS export unavailable"
    if not isinstance(signals, list) or not signals:
        return "empty", "backend session has no breakout signals"
    snap_id = signals_snapshot_id(session_id, signals)
    if await SnapshotRepo(get_duck()).get_by_id(snap_id):
        s["snapshot_id"] = snap_id
        return "exists", f"already stored: {snap_id}"
    result = await store_backend_snapshots([_deterministic_body(snap, snap_id, session_id)])
    errors = _rejection_errors(result)
    if result["snapshot_ids"] or _only_conflicts(errors):
        s["snapshot_id"] = snap_id
        return ("stored" if result.get("imported") else "exists"), f"{snap_id} ({len(signals)} signals)"
    return "error", f"rejected: {errors or result}"


def decision_snapshot_id(session_id: str, decisions: list[Any]) -> str:
    """Deterministic DECISION snapshot id: same session + same decisions → same id. (The
    backend's export id embeds observed_at, so every export call would be a new snapshot.)"""
    digest = hashlib.sha256(json.dumps(decisions, sort_keys=True, default=str).encode()).hexdigest()
    return f"decision-{session_id[:32]}-{digest[:16]}"


async def _retry_decisions(st: dict[str, Any], adapter) -> None:
    if not st.get("session_id"):
        return

    def _retryable(x: dict[str, Any]) -> bool:
        return (
            x.get("status", "pending") in ("pending", "error", "unavailable", "empty")
            and x.get("attempts", 0) < DECISION_MAX_ATTEMPTS
        )

    d = st.get("decision") or {}
    if not (_retryable(d) or _retryable(st.get("signals") or {})):
        return
    last = max(d.get("last_mono") or 0.0, (st.get("signals") or {}).get("last_mono") or 0.0) or None
    if last is not None and time.monotonic() - last < RETRY_SECONDS:
        return
    try:
        from alt_agi.adapters.backend import BackendAdapter  # noqa: PLC0415

        adapter = adapter or BackendAdapter()
        await import_decisions(st, adapter)
        await import_signals(st, adapter)
    except Exception as exc:  # never let the best-effort import break the agent loop
        logger.warning("agent_tier: DECISION/SIGNALS import retry failed: %s: %s", type(exc).__name__, str(exc)[:300])


async def import_decisions(st: dict[str, Any], adapter) -> str:
    """Best-effort DECISION import for ``st["session_id"]``. Never raises; never changes
    ``st["status"]`` / ``st["snapshot_ids"]``. Returns the outcome label."""
    from alt_agi.observability import BACKEND_DECISION_IMPORTS, inc_metric  # noqa: PLC0415

    d = _best_effort_slot(st, "decision")
    if d is None:
        return st["decision"]["status"]
    session_id = str(st.get("session_id") or "")

    async def _fetch_and_store(sid: str, slot: dict[str, Any]) -> tuple[str, str]:
        return await _fetch_and_store_decisions(sid, adapter, slot)

    outcome, detail = await _best_effort_import(st, "decision", "DECISION", _fetch_and_store)
    d["status"], d["detail"] = outcome, detail
    inc_metric(BACKEND_DECISION_IMPORTS, outcome=outcome)
    if outcome in ("error", "unavailable"):
        logger.warning(
            "agent_tier: best-effort DECISION import for session %s (attempt %d) %s: %s — "
            "EXECUTIONS/PERFORMANCE import unaffected",
            session_id,
            d["attempts"],
            outcome,
            detail,
        )
    else:
        logger.info("agent_tier: DECISION import for session %s: %s (%s)", session_id, outcome, detail)
    return outcome


async def _fetch_and_store_decisions(session_id: str, adapter, d: dict[str, Any]) -> tuple[str, str]:
    from alt_agi.services.backend_import import store_backend_snapshots  # noqa: PLC0415
    from alt_agi.storage.duckdb_repositories import SnapshotRepo  # noqa: PLC0415

    snap = await adapter.get_decisions(session_id)
    if not isinstance(snap, dict) or snap.get("snapshot_type") != "DECISION" or not snap.get("snapshot_id"):
        quality = snap.get("quality") if isinstance(snap, dict) else None
        return "unavailable", f"backend DECISION export unavailable (quality={quality!r})"
    decisions = _as_dict(snap.get("payload")).get("decisions")
    if not isinstance(decisions, list) or not decisions:
        # Nothing attributed (no accepted entries): store nothing, so a later run can still import.
        return "empty", "backend session has no decision attribution rows"
    snap_id = decision_snapshot_id(session_id, decisions)
    if await SnapshotRepo(get_duck()).get_by_id(snap_id):
        d["snapshot_id"] = snap_id
        return "exists", f"already stored: {snap_id}"
    result = await store_backend_snapshots([_deterministic_body(snap, snap_id, session_id)])
    if result["snapshot_ids"]:
        d["snapshot_id"] = snap_id
        return ("stored" if result["imported"] else "exists"), f"{snap_id} ({len(decisions)} decisions)"
    errors = _rejection_errors(result)
    if _only_conflicts(errors):
        d["snapshot_id"] = snap_id  # same id = same decisions (the id hashes them)
        return "exists", f"already stored: {snap_id}"
    return "error", f"rejected: {errors or result}"
