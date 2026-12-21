"""Justified no-ops of the profile skills: a clean deterministic ProfileCheck (profile-review), and a
month with no activity (profile-feedback).

The cited read must be this run's ``get_profile`` for this run's strategy whose ``check`` is the
deterministic profile check (``skill_name=profile-check``, ``model_id=deterministic``) with
``clean`` true. The flag is computed by the check, never by agent text or a posted snapshot.

The office skills' ``nothing_to_report`` (spec 0009): this run's own ``get_briefing`` read of the
whole office (``role`` omitted or ``chief``) for the run's session, payload kept, showing no
decision, every deliverable ``on_time`` / ``late`` / ``pending`` (``missed``, ``late_in_progress``,
``not_visible`` or anything else is not quiet), ``info.sre.alerts_firing == 0`` and
``info.sre.kill_switch.trading_allowed`` true — every field computed by alt-agi's briefing.

Spec 0007: pot-preopen's ``clean_pre_open`` — the cited get_profile read shows the session's
deterministic pre-open (or event re-check) check clean, never the post-close one or another session's;
product-discovery's ``no_new_signals`` — the cited full get_product_signals read (window ≥ 30 days) holds
no record id that no proposal of the cited list_product_proposals read cites (both payloads kept).
"""

from __future__ import annotations

from typing import Any

from alt_agi.agent_tier.evidence import ledger, load_run_scope
from alt_agi.agent_tier.evidence.office import signal_record_ids
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.repos.intelligence import IntelligenceRepo


def deterministic_check_is_clean(check: Any) -> bool:
    if not isinstance(check, dict):
        return False
    if check.get("skill_name") != "profile-check" or check.get("model_id") != "deterministic":
        return False
    typed = check.get("typed_output")
    return isinstance(typed, dict) and typed.get("clean") is True


async def clean_record_no_op_problems(run_id: str, evidence_ids: list[str]) -> list[str]:
    scope = await load_run_scope(run_id)
    if scope is None:
        return [f"unknown run {run_id!r}"]
    entries = await ledger().get_many(list(dict.fromkeys(evidence_ids)))
    for entry in entries.values():
        if not isinstance(entry, dict):
            continue
        payload = entry.get("payload")
        if entry["run_id"] != run_id or entry.get("tool") != "get_profile" or not isinstance(payload, dict):
            continue
        raw = payload.get("profile")
        profile: dict[str, Any] = raw if isinstance(raw, dict) else {}
        if profile.get("strategy_id") == scope.strategy_id and deterministic_check_is_clean(payload.get("check")):
            return []
    return [
        "no-op not justified: cite this run's get_profile read showing the day's deterministic ProfileCheck "
        f"clean for strategy_id {scope.strategy_id!r}"
    ]


# The producer_run_id prefixes of a session's pre-open and event re-check ProfileChecks
# (services/profile_checks.py::_body) — never the post-close ``profile-check-<date>``.
_PRE_OPEN_RUNS = ("profile-check-pre-open-", "profile-check-event-")


def pre_open_check_of(check: Any, session_date: str | None) -> bool:
    """``check`` is the deterministic pre-open (or event re-check) ProfileCheck of ``session_date``."""
    if not session_date or not isinstance(check, dict):
        return False
    return check.get("producer_run_id") in {f"{prefix}{session_date}" for prefix in _PRE_OPEN_RUNS}


async def _stored_check(check: Any) -> dict[str, Any] | None:
    """The stored record of the check a get_profile read showed (its view carries no producer_run_id)."""
    check_id = check.get("intelligence_id") if isinstance(check, dict) else None
    if not isinstance(check_id, str):
        return None
    return await IntelligenceRepo(get_duck()).get_by_id(check_id)


async def _shows_clean_pre_open(entry: Any, run_id: str, strategy_id: str, session_date: str | None) -> bool:
    payload = entry.get("payload") if isinstance(entry, dict) else None
    if not isinstance(payload, dict) or entry["run_id"] != run_id or entry.get("tool") != "get_profile":
        return False
    raw = payload.get("profile")
    profile: dict[str, Any] = raw if isinstance(raw, dict) else {}
    check = payload.get("check")
    if profile.get("strategy_id") != strategy_id or not deterministic_check_is_clean(check):
        return False
    stored = await _stored_check(check)
    context = stored.get("context") if stored is not None else None
    return (
        stored is not None
        and isinstance(context, dict)
        and context.get("strategy_id") == strategy_id
        and pre_open_check_of(stored, session_date)
        and deterministic_check_is_clean(stored)
    )


async def clean_pre_open_no_op_problems(run_id: str, evidence_ids: list[str]) -> list[str]:
    """pot-preopen with nothing to say (spec 0007): this run's get_profile read of the run's pot shows the
    session's deterministic pre-open (or event) check, and it is clean (the record it showed is looked up:
    its producer_run_id names the phase and the session)."""
    scope = await load_run_scope(run_id)
    if scope is None:
        return [f"unknown run {run_id!r}"]
    entries = await ledger().get_many(list(dict.fromkeys(evidence_ids)))
    for entry in entries.values():
        if await _shows_clean_pre_open(entry, run_id, scope.strategy_id, scope.session_date):
            return []
    return [
        "no-op not justified: cite this run's get_profile read showing the deterministic pre-open (or event "
        f"re-check) ProfileCheck of session {scope.session_date!r} clean for strategy_id {scope.strategy_id!r}"
    ]


# A no-op read of the signals must be full and cover at least the default window (spec 0007).
MIN_SIGNALS_WINDOW_DAYS = 30


def _full_signals_read(entry: dict[str, Any]) -> bool:
    args = entry.get("args")
    if not isinstance(args, dict):
        return False
    window = args.get("window_days")
    return (
        args.get("include_full") is True
        and isinstance(window, int)
        and window >= MIN_SIGNALS_WINDOW_DAYS
        and isinstance(entry.get("payload"), dict)
    )


def _kept_reads(entries: dict[str, Any], run_id: str, tool: str) -> list[dict[str, Any]]:
    return [
        e
        for e in entries.values()
        if isinstance(e, dict) and e.get("run_id") == run_id and e.get("tool") == tool and e.get("payload_kept")
    ]


async def no_new_signals_no_op_problems(run_id: str, evidence_ids: list[str]) -> list[str]:
    """product-discovery with nothing new (spec 0007): this run's full get_product_signals read (window ≥ 30
    days) holds no signal record id absent from every proposal of this run's list_product_proposals read."""
    entries = await ledger().get_many(list(dict.fromkeys(evidence_ids)))
    signal_reads = [e for e in _kept_reads(entries, run_id, "get_product_signals") if _full_signals_read(e)]
    proposal_reads = _kept_reads(entries, run_id, "list_product_proposals")
    required = (
        "no-op not justified: cite this run's get_product_signals read (include_full=true, window_days >= "
        f"{MIN_SIGNALS_WINDOW_DAYS}) and its list_product_proposals read"
    )
    if not signal_reads or not proposal_reads:
        return [required]
    cited: set[str] = set()
    for entry in proposal_reads:
        for proposal in entry["payload"].get("proposals") or []:
            if isinstance(proposal, dict):
                cited |= {str(i) for i in proposal.get("signal_record_ids") or []}
    uncited = sorted(set().union(*(signal_record_ids(e["payload"]) for e in signal_reads)) - cited)
    if uncited:
        return [f"no-op not justified: signal records {uncited[:20]} are cited by no proposal — propose from them"]
    return []


async def no_activity_no_op_problems(run_id: str, evidence_ids: list[str]) -> list[str]:
    """A feedback run with nothing to say: this run's get_habits read for this run's pot shows no fills
    and no closed trips (computed by alt-agi from the stored book, never agent text)."""
    scope = await load_run_scope(run_id)
    if scope is None:
        return [f"unknown run {run_id!r}"]
    entries = await ledger().get_many(list(dict.fromkeys(evidence_ids)))
    for entry in entries.values():
        payload = entry.get("payload") if isinstance(entry, dict) else None
        if not isinstance(payload, dict) or entry["run_id"] != run_id or entry.get("tool") != "get_habits":
            continue
        quiet = (payload.get("holding") or {}).get("trips") == 0 and (payload.get("turnover") or {}).get("fills") == 0
        if payload.get("strategy_id") == scope.strategy_id and quiet:
            return []
    return [
        "no-op not justified: cite this run's get_habits read showing no fills and no closed trips for "
        f"strategy_id {scope.strategy_id!r}"
    ]


_OFFICE_ROLES = (None, "chief")  # the whole office
# Fail closed: only these deliverable statuses are quiet — missed, late_in_progress, not_visible (the
# reader's token cannot see the job's environment: it may hide a missed one) or anything unknown is not.
_QUIET_STATUSES = frozenset({"on_time", "late", "pending"})


def briefing_is_quiet(payload: dict[str, Any]) -> bool:
    """No decision, every deliverable on time / late / pending, no firing alert, trading allowed."""
    decisions, rows = payload.get("decisions"), payload.get("deliverables")
    if not isinstance(decisions, list) or decisions or not isinstance(rows, list):
        return False
    if any(not isinstance(r, dict) or r.get("status") not in _QUIET_STATUSES for r in rows):
        return False
    info = payload.get("info")
    sre = info.get("sre") if isinstance(info, dict) else None
    if not isinstance(sre, dict):
        return False
    kill_switch = sre.get("kill_switch")
    allowed = isinstance(kill_switch, dict) and kill_switch.get("trading_allowed") is True
    return sre.get("alerts_firing") == 0 and allowed


def _whole_office_read(entry: Any, run_id: str, session_date: str | None) -> dict[str, Any] | None:
    """The kept payload of this run's whole-office get_briefing read for the run's session, else None."""
    if not isinstance(entry, dict) or entry.get("run_id") != run_id or entry.get("tool") != "get_briefing":
        return None
    payload, args = entry.get("payload"), entry.get("args")
    if not entry.get("payload_kept") or not isinstance(payload, dict) or not isinstance(args, dict):
        return None
    if args.get("role") not in _OFFICE_ROLES or payload.get("role") not in _OFFICE_ROLES:
        return None
    return payload if session_date and payload.get("session_date") == session_date else None


async def nothing_to_report_no_op_problems(run_id: str, evidence_ids: list[str]) -> list[str]:
    """An office run with nothing to say: its cited whole-office briefing read is quiet."""
    scope = await load_run_scope(run_id)
    if scope is None:
        return [f"unknown run {run_id!r}"]
    entries = await ledger().get_many(list(dict.fromkeys(evidence_ids)))
    for entry in entries.values():
        payload = _whole_office_read(entry, run_id, scope.session_date)
        if payload is not None and briefing_is_quiet(payload):
            return []
    return [
        "no-op not justified: cite this run's get_briefing read of the whole office (role omitted or chief) "
        f"for session {scope.session_date!r} showing no decision, every deliverable on time, late or pending, "
        "no firing alert and the kill switch allowing trading"
    ]
