"""Autonomous agent value verdict (no human reviews needed) — see agent_tier/value.py
for the window semantics and signals counted."""

from __future__ import annotations

import json
import statistics
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, UTC
from typing import Any, NamedTuple

from alt_agi.storage.agent_findings import SEVERITIES
from alt_agi.storage.agent_runs import run_tokens
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.repos.agent_value import AgentValueQueries

# metadata key holding the persisted value-window start (first verified scheduled run).
VALUE_START_META_KEY = "agent_value_start_date"

COPILOT_SKILL = "strategy-copilot"
CHAT_SKILL = "chat-action"  # human-requested in chat (services.agent_runs.CHAT_SKILL)


def _rate(num: int, den: int) -> float | None:
    return round(num / den, 4) if den else None


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x * 100:.0f}%"


def _json(val: Any) -> Any:
    if isinstance(val, str):
        try:
            return json.loads(val)
        except ValueError:
            return {}
    return val or {}


# ── autonomous value verdict ─────────────────────────────────────────────────

VERDICTS = ("COLLECTING", "VALUE_SHOWN", "NO_VALUE_YET")
VERDICT_MIN_VERIFIED_RATE = 0.80
_FAILED_STATUSES = ("failed", "cancelled", "interrupted", "timeout", "approval_denied", "error")


def _trading_days_between(start, end) -> int:
    """NYSE trading days in [start, end] (dates, inclusive)."""
    from alt_agi.market_calendar import is_trading_day  # noqa: PLC0415

    n, d = 0, start
    while d <= end:
        n += 1 if is_trading_day(d) else 0
        d += timedelta(days=1)
    return n


async def experiment_outcomes(
    db: Any = None, *, since: datetime | None = None, agent_only: bool = False, run_ids: set[str] | None = None
) -> dict[str, Any]:
    """Experiment-evaluation outcomes for the value verdict.

    Verdicts live in ``experiment_lifecycle`` and are counted by
    ``await alt_agi.storage.experiments_eval.experiment_outcome_counts(db)`` (async, runs on
    the single-writer executor). ``experiments_improved`` = NON-provisional IMPROVED primary
    verdicts (a PROMOTABLE / PROMOTED experiment is one of them); provisional verdicts
    (partial engine fidelity, or no per-ambiguity-mode results) never count as value, and an
    IMPROVED verdict is only ever robust (IMPROVED under both intra-bar ambiguity modes, v1.5). The import stays tolerant so the report
    degrades to null instead of failing if the module is unavailable. Verdicts are never
    inferred from a proposal status, an agent-reported ``acceptance_met`` or a spec field.
    """
    experiment_outcome_counts: Callable[..., Awaitable[dict[str, int]]] | None
    try:
        from alt_agi.storage.experiments_eval import experiment_outcome_counts as _counts  # noqa: PLC0415

        experiment_outcome_counts = _counts
    except ImportError:
        experiment_outcome_counts = None
    if experiment_outcome_counts is None or db is None:
        return {
            "experiments_evaluated": None,
            "experiments_improved": None,
            "note": "experiment evaluation lifecycle not deployed; experiments do not count "
            "toward the verdict until it is",
        }
    scope: dict[str, Any] = {}
    if since is not None:
        scope["since"] = since
    if agent_only:
        scope["agent_only"] = True
    if run_ids is not None:
        scope["run_ids"] = run_ids
    counts = await experiment_outcome_counts(db, **scope) or {}
    evaluated = counts.get("evaluated")
    improved = counts.get("improved")
    return {
        "experiments_evaluated": evaluated,
        "experiments_improved": improved,
        "experiments_forward_confirmed": counts.get("forward_confirmed"),
        "experiments_reverted": counts.get("reverted"),
        "counts": counts,
        "note": "counted from experiment evaluation verdicts (experiment_lifecycle); "
        "forward-confirmed promoted changes add a point, reverted ones subtract one",
    }


def _blank_skill() -> dict[str, Any]:
    return {"runs": 0, "attempted": 0, "verified": 0, "verified_no_op": 0, "failed": 0, "tokens": 0}


def _value_start_meta_key(environments: frozenset[str] | set[str] | None, environment: str | None) -> str:
    """The derived start is persisted in ``metadata`` the first time it is found: the 90-day
    agent-run purge would otherwise silently move MIN(started_at) forward. One key per
    environment filter (each view has its own first run)."""
    env_key = ""
    if environments is not None or environment:
        env_key = ":" + ",".join(sorted(environments or ())) + "|" + (environment or "")
    return VALUE_START_META_KEY + env_key


async def _value_window_start(
    queries: AgentValueQueries,
    configured: str,
    *,
    environments: frozenset[str] | set[str] | None,
    environment: str | None,
) -> tuple[date | None, str | None]:
    """(start date, where it came from) of the assessment window."""
    if configured:
        try:
            start = datetime.fromisoformat(configured).date()
        except ValueError:
            raise ValueError(f"ALT_AGI_AGENT_VALUE_START_DATE {configured!r} is not YYYY-MM-DD") from None
        return start, "ALT_AGI_AGENT_VALUE_START_DATE"
    meta_key = _value_start_meta_key(environments, environment)
    first = await queries.value_start_date(meta_key, environments=environments, environment=environment, tz=_et())
    start_d = date.fromisoformat(first) if first else None
    return start_d, ("first verified scheduled run" if start_d is not None else None)


def _count_run(agg: dict[str, Any], status: str, ver: Any, outcome: Any, tok: int) -> None:
    agg["runs"] += 1
    agg["tokens"] += tok
    if status not in ("skipped", "queued", "running"):
        agg["attempted"] += 1
    agg["verified"] += 1 if ver else 0
    agg["verified_no_op"] += 1 if ver and outcome == "no_op" else 0
    agg["failed"] += 1 if (status in _FAILED_STATUSES or (status == "completed" and not ver)) else 0


def _aggregate_runs(runs: list) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    per_skill: dict[str, dict[str, Any]] = {}
    overall = _blank_skill()
    for skill, status, ver, outcome, usage, _rid in runs:
        row = per_skill.setdefault(skill or "", _blank_skill())
        tok = run_tokens(_json(usage))
        for agg in (row, overall):
            _count_run(agg, status, ver, outcome, tok)
    return per_skill, overall


def _blank_findings() -> dict[str, Any]:
    return {
        "by_kind": {},
        "defects_by_severity": dict.fromkeys(SEVERITIES, 0),
        "defects": {"open": 0, "escalated": 0, "confirmed": 0, "rejected": 0},
        "informational": 0,
        "from_unverified_runs": 0,
        # human review verdicts by status (informational; the value count is the deduplicated
        # owner-confirmed root causes below, spec 0021)
        "admin_reviewed": dict.fromkeys(("confirmed", "actioned", "rejected", "duplicate"), 0),
        "confirmed_findings": 0,  # owner-confirmed defect findings before root-cause dedupe
        "recurred_after_fix": 0,  # confirmed root causes that came back in a later finding (not counted)
    }


class _FindingRow(NamedTuple):
    skill: str | None
    kind: str
    status: str
    severity: str
    created_at: datetime | None
    reviewed_at: datetime | None
    run_verified: Any
    grounded: Any
    has_issue: Any
    issue_state: str | None
    issue_reason: str | None
    issue_updated_at: datetime | None
    run_id: str | None = None  # the producing run (scorecards map a finding to its run's role; #147)
    reviewer: str | None = None
    statement_hash: str | None = None  # date-insensitive: the root-cause key with the skill (spec 0021)
    last_seen_at: datetime | None = None  # a repeat of the same finding bumps it
    review_note: str | None = None


def _count_finding(agg: dict[str, Any], f: _FindingRow, auto: str | None) -> None:
    if not f.run_verified:
        agg["from_unverified_runs"] += 1
        return
    agg["by_kind"][f.kind] = agg["by_kind"].get(f.kind, 0) + 1
    if f.status in agg["admin_reviewed"] and auto is not None:
        agg["admin_reviewed"][f.status] += 1
    if f.kind != "defect":
        agg["informational"] += 1  # opinions / hypotheses / questions: never "value"
        return
    if f.severity in agg["defects_by_severity"]:
        agg["defects_by_severity"][f.severity] += 1
    bucket = auto or ("escalated" if f.has_issue else "open")
    agg["defects"][bucket] += 1


_HUMAN_VERDICT = {"confirmed": "confirmed", "actioned": "confirmed", "rejected": "rejected", "duplicate": "rejected"}


def human_verdict(f: _FindingRow) -> str | None:
    """The owner's (or an operator's) review of a finding (spec 0021). A GitHub close synced by the issue
    filer, an agent, or the merge of the agents' own fix never counts: only a person's review does."""
    from alt_agi.config import settings  # noqa: PLC0415
    from alt_agi.services.provenance import is_agent_principal  # noqa: PLC0415

    who = f.reviewer
    if not who or who in settings.issue_filer_principals or is_agent_principal(who):
        return None
    if (f.review_note or "").startswith("GitHub issue "):  # a synced close, even if an admin ran the sync
        return None
    return _HUMAN_VERDICT.get(f.status)


def _root(f: _FindingRow) -> tuple[str, str]:
    return (f.skill or "", f.statement_hash or f"{f.kind}:{f.created_at}")


def _latest_review(confirmed: list[_FindingRow]) -> dict[tuple[str, str], datetime | None]:
    """Per root cause, the latest time a person confirmed it."""
    roots: dict[tuple[str, str], datetime | None] = {}
    for f in confirmed:
        prev = roots.get(_root(f))
        roots[_root(f)] = f.reviewed_at if prev is None else max(prev, f.reviewed_at or prev)
    return roots


def _seen_after(g: _FindingRow, at: datetime) -> bool:
    return any(x is not None and x > at for x in (g.created_at, g.last_seen_at))


def _confirmed_roots(rows: list[_FindingRow]) -> tuple[set[tuple[str, str]], set[tuple[str, str]], int]:
    """(counted root causes, roots that recurred after their review, confirmed findings). A root counts once,
    and only if no defect with the same root was seen after it was confirmed (the fix changed the record)."""
    confirmed = [f for f in rows if f.kind == "defect" and f.run_verified and human_verdict(f) == "confirmed"]
    roots = _latest_review(confirmed)
    defects = [g for g in rows if g.kind == "defect"]
    recurred = {
        key
        for key, at in roots.items()
        if at is not None and any(_root(g) == key and _seen_after(g, at) for g in defects)
    }
    return set(roots) - recurred, recurred, len(confirmed)


def _settle_dedupe(agg: dict[str, Any], rows: list[_FindingRow]) -> None:
    counted, recurred, n_confirmed = _confirmed_roots(rows)
    agg["defects"]["confirmed"] = len(counted)
    agg["confirmed_findings"] = n_confirmed
    agg["recurred_after_fix"] = len(recurred)


def _aggregate_findings(findings: list) -> tuple[dict[str, dict[str, Any]], dict[str, Any], list[float]]:
    f_overall = _blank_findings()
    f_skill: dict[str, dict[str, Any]] = {}
    by_skill: dict[str, list[_FindingRow]] = {}
    rows: list[_FindingRow] = []
    settle_hours: list[float] = []
    for raw in findings:
        f = _FindingRow(*raw)
        rows.append(f)
        by_skill.setdefault(f.skill or "", []).append(f)
        fs = f_skill.setdefault(f.skill or "", _blank_findings())
        verdict = human_verdict(f)
        for agg in (fs, f_overall):
            _count_finding(agg, f, verdict)
        if f.run_verified and f.kind == "defect" and verdict and f.created_at and f.reviewed_at:
            settle_hours.append((f.reviewed_at - f.created_at).total_seconds() / 3600)
    _settle_dedupe(f_overall, rows)
    for skill, skill_rows in by_skill.items():
        _settle_dedupe(f_skill[skill], skill_rows)
    return f_skill, f_overall, settle_hours


def _experiment_status_counts(exps: list) -> tuple[dict[str, int], dict[str, int]]:
    """Lifecycle status (the spec's status is the proposal-time value, never updated)."""
    exp_status: dict[str, int] = {}
    by_origin = {"copilot": 0, "chat": 0, "autonomous": 0}
    for _e, st, _rid, exp_skill in exps:
        st = str(st or "UNKNOWN")
        exp_status[st] = exp_status.get(st, 0) + 1
        origin = {COPILOT_SKILL: "copilot", CHAT_SKILL: "chat"}.get(exp_skill, "autonomous")
        by_origin[origin] += 1
    return exp_status, by_origin


@dataclass(frozen=True)
class _Window:
    start: date
    source: str | None
    trading_days: int
    min_days: int
    min_confirmed: int


def _decide_verdict(window: _Window, overall: dict[str, Any], outcome: tuple[int, int, int]) -> tuple:
    """(verdict, reason, recommendation); ``outcome`` = (improved, forward_confirmed, reverted)."""
    improved, forward_confirmed, reverted = outcome
    vr = overall["verified_rate"]
    confirmed = overall["confirmed_defects"]
    value_points = overall["value_points"]
    trading_days, min_days, min_confirmed = window.trading_days, window.min_days, window.min_confirmed
    if trading_days < min_days:
        return (
            "COLLECTING",
            f"{trading_days} of {min_days} trading days elapsed since {window.start.isoformat()} ({window.source})",
            None,
        )
    if value_points >= min_confirmed and vr is not None and vr >= VERDICT_MIN_VERIFIED_RATE:
        reason = (
            f"{confirmed} confirmed defect(s) + {improved} improved experiment(s)"
            f"{_forward_note(forward_confirmed, reverted)} = {value_points} "
            f">= {min_confirmed}; verified rate {_pct(vr)}"
        )
        return "VALUE_SHOWN", reason, None
    reason = (
        f"after {trading_days} trading days: {confirmed} confirmed defect(s) + {improved} improved "
        f"experiment(s){_forward_note(forward_confirmed, reverted)} = {value_points} (need "
        f"{min_confirmed}); verified rate {_pct(vr)} "
        f"(need {_pct(VERDICT_MIN_VERIFIED_RATE)})"
    )
    recommendation = (
        "No automatically confirmed value yet — consider ALT_AGI_AGENT_REQUIRED=false "
        "(owner decision; alt-agi never changes configuration itself)."
    )
    return "NO_VALUE_YET", reason, recommendation


async def _overall_with_experiments(
    db: Any,
    overall: dict[str, Any],
    findings: tuple[dict[str, Any], list[float]],
    exps: list,
    scope: tuple[datetime, set[str] | None],
) -> tuple[int, int, int]:
    """Fill ``overall`` with findings / experiment outcomes / value points; returns
    (improved, forward_confirmed, reverted) for the verdict wording."""
    f_overall, settle_hours = findings
    start_dt, visible = scope
    overall["verified_rate"] = _rate(overall["verified"], overall["attempted"])
    overall["findings"] = f_overall
    exp_status, by_origin = _experiment_status_counts(exps)
    # Only experiments proposed by agent runs within the window count toward agent value.
    outcomes = await experiment_outcomes(db, since=start_dt, agent_only=True, run_ids=visible)
    confirmed = f_overall["defects"]["confirmed"]
    improved = outcomes["experiments_improved"] or 0
    # v1.7: a promoted change confirmed on forward (post-deploy) data is the strongest evidence
    # (+1 on top of its improved verdict); a reverted one counts against (-1).
    forward_confirmed = outcomes.get("experiments_forward_confirmed") or 0
    reverted = outcomes.get("experiments_reverted") or 0
    value_points = max(0, confirmed + improved + forward_confirmed - reverted)
    overall["experiments"] = {"proposed": len(exps), "by_status": exp_status, "by_origin": by_origin, **outcomes}
    overall["confirmed_defects"] = confirmed
    overall["value_points"] = value_points
    overall["tokens_per_confirmed_defect"] = round(overall["tokens"] / confirmed) if confirmed else None
    overall["median_hours_to_settle"] = round(statistics.median(settle_hours), 2) if settle_hours else None
    return improved, forward_confirmed, reverted


async def value_verdict(
    now: datetime | None = None,
    *,
    environments: frozenset[str] | set[str] | None = None,
    environment: str | None = None,
) -> dict[str, Any]:
    from alt_agi.config import settings  # noqa: PLC0415

    now = now or datetime.now(UTC)
    today = now.astimezone(_et()).date()
    db = get_duck()
    queries = AgentValueQueries(db)
    configured = (settings.AGENT_VALUE_START_DATE or "").strip()
    min_days = max(1, int(settings.AGENT_VALUE_MIN_DAYS))
    min_confirmed = max(1, int(settings.AGENT_VALUE_MIN_CONFIRMED))
    start, source = await _value_window_start(queries, configured, environments=environments, environment=environment)
    base = {
        "start_date": start.isoformat() if start else None,
        "start_source": source,
        "until": now.isoformat(),
        "min_trading_days": min_days,
        "min_confirmed": min_confirmed,
        "min_verified_rate": VERDICT_MIN_VERIFIED_RATE,
        "signals": "automatic only: auto-filed issues closed completed (confirmed) / not planned or "
        "duplicate (rejected); experiment evaluation verdicts. No human reviews required.",
    }
    if start is None:
        return {
            **base,
            "trading_days": 0,
            "verdict": "COLLECTING",
            "reason": "no verified scheduled run yet — the assessment window has not started",
            "recommendation": None,
            "per_skill": {},
            "overall": None,
        }
    start_dt = datetime(start.year, start.month, start.day, tzinfo=_et())
    trading_days = _trading_days_between(start, today)

    runs, findings, exps = await queries.verdict_rows(
        start_dt=start_dt, environments=environments, environment=environment
    )
    visible: set[str] | None = None
    if environments is not None or environment:
        visible = {r[5] for r in runs}
        exps = [e for e in exps if e[2] in visible]

    per_skill, overall = _aggregate_runs(runs)
    f_skill, f_overall, settle_hours = _aggregate_findings(findings)
    for skill, agg in per_skill.items():
        agg["verified_rate"] = _rate(agg["verified"], agg["attempted"])
        agg["findings"] = f_skill.get(skill, _blank_findings())
    outcome = await _overall_with_experiments(db, overall, (f_overall, settle_hours), exps, (start_dt, visible))
    window = _Window(start, source, trading_days, min_days, min_confirmed)
    verdict, reason, recommendation = _decide_verdict(window, overall, outcome)
    return {
        **base,
        "trading_days": trading_days,
        "verdict": verdict,
        "reason": reason,
        "recommendation": recommendation,
        "per_skill": per_skill,
        "overall": overall,
    }


def _forward_note(forward_confirmed: int, reverted: int) -> str:
    if not forward_confirmed and not reverted:
        return ""
    return f" + {forward_confirmed} forward-confirmed - {reverted} reverted"


def _et():
    from zoneinfo import ZoneInfo  # noqa: PLC0415

    return ZoneInfo("America/New_York")
