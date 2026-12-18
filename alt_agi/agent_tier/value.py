"""Agent value measurement — does the (mandatory, advisory) agent tier earn its cost?

``agent_value(window_days)`` backs GET /v1/agent/value. It reports, for the window:

* runs — scheduled vs on-demand, status, completion and verified rates, outcomes
  (published vs legitimate no-op);
* tokens — total, per attempted run and per verified run (the honest unit cost);
* findings — HEADLINE numbers count only grounded findings (disagreements, hypotheses)
  from VERIFIED runs: by kind and status, the confirmed rate
  ((confirmed + actioned) / (reviewed − duplicate)), actioned count, median
  time-to-review and the review backlog. Findings from unverified runs and open
  questions (which cite no evidence) are reported separately under ``excluded``;
* experiments proposed by agent runs and the status of their results;
* ``assessment`` — plain wording, deliberately conservative: with fewer than
  ``MIN_REVIEWED`` reviewed findings it says value is not yet demonstrated.

``value_verdict()`` adds the autonomous verdict (no human reviews needed): over an
explicit assessment window (``AGENT_VALUE_START_DATE`` or the first verified scheduled
run's ET date, persisted in ``metadata`` key ``agent_value_start_date`` — one key per
environment filter, ``agent_value_start_date:<envs>|<env>`` — the first time, so the
agent-run purge cannot move it; to reset the derived start, delete that metadata row
(offline) or set ``AGENT_VALUE_START_DATE``, which always wins) it counts only AUTOMATIC signals — defects whose auto-filed GitHub issue was closed
as completed (confirmed) or as not planned / duplicate (rejected), and experiments
improved per their evaluation verdicts — only experiments proposed by agent runs
(``agr_…``) recorded within the window. Opinions and hypotheses are reported as informational, never as value.
COLLECTING → VALUE_SHOWN | NO_VALUE_YET; see docs/concepts/agent-value.md.

``refresh_metrics()`` updates the Prometheus gauges behind the agent alert rules.
"""

from __future__ import annotations

import json
import statistics
from datetime import date, datetime, timedelta, UTC
from collections.abc import Awaitable, Callable
from typing import Any

from alt_agi.storage.agent_findings import ISSUE_CLOSED_STATUS, KINDS, SEVERITIES, STATUSES
from alt_agi.storage.agent_runs import run_tokens
from alt_agi.storage.duckdb_database import get_duck

MIN_REVIEWED = 10
VALUE_CONFIRMED_RATE = 0.30
LOW_VALUE_CONFIRMED_RATE = 0.10
MIN_VERIFIED_RATE = 0.80
UNREVIEWED_STALE_DAYS = 7
# A scheduled entry with no run this long after its slot counts as missing.
SCHEDULE_GRACE_MINUTES = 30


# metadata key holding the persisted value-window start (first verified scheduled run).
VALUE_START_META_KEY = "agent_value_start_date"

# An experiment's producing run: the lifecycle copy, else the spec's (legacy rows).
_EXP_RUN_SQL = "COALESCE(l.producer_run_id, json_extract_string(e.spec, '$.producer_run_id'))"
# The producing run's skill (strategy-copilot = a human asked; anything else = autonomous).
_EXP_SKILL_SQL = f"(SELECT r.skill FROM agent_runs r WHERE r.run_id = {_EXP_RUN_SQL})"
COPILOT_SKILL = "strategy-copilot"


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


def run_environment_sql() -> tuple[str, list[Any]]:
    """SQL expression for a run's account environment (args.environment, default)."""
    from alt_agi.config import settings  # noqa: PLC0415

    return ("COALESCE(json_extract_string(args, '$.environment'), ?)", [settings.AGENT_SCHEDULE_ENVIRONMENT or "paper"])


def _env_filter(
    col_sql: str, col_params: list[Any], environments, environment: str | None, public_ok: bool
) -> tuple[str, list[Any]]:
    clauses, params = [], []
    if environments is not None:
        allowed = sorted(set(environments) | ({"public"} if public_ok else set()))
        clauses.append(f"{col_sql} IN ({', '.join('?' for _ in allowed)})")
        params += col_params + allowed
    if environment:
        clauses.append(f"{col_sql} = ?")
        params += col_params + [environment]
    return (" AND " + " AND ".join(clauses)) if clauses else "", params


async def agent_value(
    window_days: int = 30,
    now: datetime | None = None,
    *,
    environments: frozenset[str] | set[str] | None = None,
    environment: str | None = None,
) -> dict[str, Any]:
    """``environments`` — the caller token's allowed list (None = unrestricted);
    ``environment`` — restrict to one environment."""
    now = now or datetime.now(UTC)
    since = now - timedelta(days=window_days)
    db = get_duck()
    env_sql, env_params = run_environment_sql()
    run_where, run_params = _env_filter(env_sql, env_params, environments, environment, public_ok=False)
    f_where, f_params = _env_filter("f.environment", [], environments, environment, public_ok=True)

    def _do():
        c = db._db
        runs = c.execute(
            "SELECT run_id, trigger, status, verified, usage, runtime, outcome FROM agent_runs "
            f"WHERE started_at >= ?{run_where}",
            [since, *run_params],
        ).fetchall()
        findings = c.execute(
            "SELECT f.kind, f.status, f.created_at, f.reviewed_at, f.occurrences, "
            "COALESCE(r.verified, FALSE), f.grounded_in FROM agent_findings f "
            "LEFT JOIN agent_runs r ON r.run_id = f.run_id "
            f"WHERE f.created_at >= ?{f_where}",
            [since, *f_params],
        ).fetchall()
        backlog = c.execute(
            "SELECT COUNT(*) FROM agent_findings f LEFT JOIN agent_runs r ON r.run_id = f.run_id "
            "WHERE f.status='open' AND f.created_at < ? AND COALESCE(r.verified, FALSE) "
            f"AND f.kind <> 'open_question'{f_where}",
            [now - timedelta(days=UNREVIEWED_STALE_DAYS), *f_params],
        ).fetchone()[0]
        exps = c.execute(
            f"SELECT e.experiment_id, COALESCE(l.status, json_extract_string(e.spec, '$.status')), "
            f"{_EXP_RUN_SQL}, "
            "(SELECT COUNT(*) FROM experiment_results r WHERE r.experiment_id = e.experiment_id), "
            "(SELECT COUNT(*) FROM experiment_results r WHERE r.experiment_id = e.experiment_id "
            "   AND json_extract_string(r.result, '$.acceptance_met') = 'true') "
            "FROM experiments e LEFT JOIN experiment_lifecycle l ON l.experiment_id = e.experiment_id "
            f"WHERE e.recorded_at >= ? AND {_EXP_RUN_SQL} LIKE 'agr\\_%' ESCAPE '\\' "
            "ORDER BY e.recorded_at DESC",
            [since],
        ).fetchall()
        return runs, findings, backlog, exps

    runs, findings, backlog, exps = await db.run_async(_do)
    if environments is not None or environment:
        visible = {r[0] for r in runs}
        exps = [e for e in exps if e[2] in visible]

    # ── runs ──
    by_status: dict[str, int] = {}
    scheduled = on_demand = verified = completed = over_cap = no_op = 0
    tokens_total = 0
    for _rid, trigger, status, ver, usage, runtime, outcome in runs:
        by_status[status] = by_status.get(status, 0) + 1
        if trigger == "schedule":
            scheduled += 1
        else:
            on_demand += 1
        verified += 1 if ver else 0
        no_op += 1 if ver and outcome == "no_op" else 0
        completed += 1 if status == "completed" else 0
        over_cap += 1 if _json(runtime).get("over_token_cap") else 0
        tokens_total += run_tokens(_json(usage))
    skipped = by_status.get("skipped", 0)
    attempted = len(runs) - skipped - by_status.get("queued", 0) - by_status.get("running", 0)
    completion_rate = _rate(completed, attempted)
    verified_rate = _rate(verified, attempted)

    # ── findings (headline: grounded findings of verified runs) ──
    by_kind = {k: 0 for k in KINDS if k != "open_question"}
    f_status = dict.fromkeys(STATUSES, 0)
    review_hours: list[float] = []
    repeats = 0
    unverified = open_questions = 0
    headline = 0
    for kind, status, created_at, reviewed_at, occurrences, run_verified, grounded in findings:
        if kind == "open_question" or not _json(grounded):
            open_questions += 1
            continue
        if not run_verified:
            unverified += 1
            continue
        headline += 1
        by_kind[kind] = by_kind.get(kind, 0) + 1
        f_status[status] = f_status.get(status, 0) + 1
        repeats += max(0, int(occurrences or 1) - 1)
        if status != "open" and created_at is not None and reviewed_at is not None:
            review_hours.append((reviewed_at - created_at).total_seconds() / 3600)
    reviewed = sum(n for st, n in f_status.items() if st != "open")
    valuable = f_status["confirmed"] + f_status["actioned"]
    # A duplicate verdict says nothing about the finding's merit: not in the denominator.
    confirmed_rate = _rate(valuable, reviewed - f_status["duplicate"])

    # ── experiments ──
    exp_status: dict[str, int] = {}
    items: list[dict[str, Any]] = []
    with_results = accepted = 0
    for exp_id, status, run_id, n_results, n_accepted in exps:
        status = status or "UNKNOWN"
        exp_status[status] = exp_status.get(status, 0) + 1
        with_results += 1 if n_results else 0
        accepted += 1 if n_accepted else 0
        if len(items) < 20:
            items.append(
                {
                    "experiment_id": exp_id,
                    "status": status,
                    "producer_run_id": run_id,
                    "results": int(n_results),
                    "acceptance_met": int(n_accepted),
                }
            )

    assessment = _assessment(
        window_days,
        attempted,
        reviewed - f_status["duplicate"],
        confirmed_rate,
        f_status["actioned"],
        verified_rate,
        headline,
    )
    return {
        "window_days": window_days,
        "since": since.isoformat(),
        "until": now.isoformat(),
        "advisory_only": True,
        "environment_filter": (sorted(environments) if environments is not None else None),
        "environment": environment,
        "runs": {
            "total": len(runs),
            "scheduled": scheduled,
            "on_demand": on_demand,
            "attempted": attempted,
            "skipped": skipped,
            "by_status": by_status,
            "completed": completed,
            "verified": verified,
            "completion_rate": completion_rate,
            "verified_rate": verified_rate,
            "verified_published": verified - no_op,
            "verified_no_op": no_op,
            "over_token_cap": over_cap,
        },
        "tokens": {
            "total": tokens_total,
            "avg_per_run": round(tokens_total / attempted) if attempted else None,
            "per_verified_run": round(tokens_total / verified) if verified else None,
        },
        "findings": {
            "total": headline,
            "by_kind": by_kind,
            "by_status": f_status,
            "reviewed": reviewed,
            "reviewed_excluding_duplicates": reviewed - f_status["duplicate"],
            "confirmed_rate": confirmed_rate,
            "actioned": f_status["actioned"],
            "median_hours_to_review": round(statistics.median(review_hours), 2) if review_hours else None,
            "repeat_occurrences": repeats,
            f"open_older_than_{UNREVIEWED_STALE_DAYS}d": int(backlog),
            "counted": "grounded disagreements/hypotheses from verified runs",
            "excluded": {"from_unverified_runs": unverified, "ungrounded_open_questions": open_questions},
        },
        "experiments": {
            "proposed": len(exps),
            "by_status": exp_status,
            "with_results": with_results,
            "acceptance_met": accepted,
            "items": items,
        },
        "assessment": assessment,
    }


def _assessment(
    window_days: int,
    attempted: int,
    reviewed: int,
    confirmed_rate: float | None,
    actioned: int,
    verified_rate: float | None,
    n_findings: int,
) -> str:
    if attempted == 0:
        return (
            f"No agent runs in the last {window_days} days — the agent tier is not being exercised; "
            "value cannot be assessed."
        )
    if reviewed < MIN_REVIEWED:
        text = (
            f"{reviewed} reviewed finding(s) (<{MIN_REVIEWED}) out of {n_findings} — value not yet "
            "demonstrated. Review open findings (POST /v1/agent/findings/{id}/review)."
        )
    elif confirmed_rate is not None and confirmed_rate >= VALUE_CONFIRMED_RATE and actioned >= 1:
        text = (
            f"Value demonstrated: {_pct(confirmed_rate)} of {reviewed} reviewed findings were confirmed "
            f"or actioned; {actioned} led to a change (actioned_ref)."
        )
    elif confirmed_rate is not None and confirmed_rate < LOW_VALUE_CONFIRMED_RATE:
        text = (
            f"Low value: only {_pct(confirmed_rate)} of {reviewed} reviewed findings were confirmed or "
            "actioned — revise the skills or reduce the schedule."
        )
    else:
        text = (
            f"Mixed: {_pct(confirmed_rate)} of {reviewed} reviewed findings were confirmed or actioned; "
            f"{actioned} actioned. Not yet clear evidence of value."
        )
    if verified_rate is not None and verified_rate < MIN_VERIFIED_RATE:
        text += f" Only {_pct(verified_rate)} of attempted runs were verified."
    return text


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
    env_sql, env_params = run_environment_sql()
    run_where, run_params = _env_filter(env_sql, env_params, environments, environment, public_ok=False)
    f_where, f_params = _env_filter("f.environment", [], environments, environment, public_ok=True)
    configured = (settings.AGENT_VALUE_START_DATE or "").strip()
    min_days = max(1, int(settings.AGENT_VALUE_MIN_DAYS))
    min_confirmed = max(1, int(settings.AGENT_VALUE_MIN_CONFIRMED))

    # The derived start is persisted in ``metadata`` the first time it is found: the 90-day
    # agent-run purge would otherwise silently move MIN(started_at) forward. One key per
    # environment filter (each view has its own first run).
    env_key = ""
    if environments is not None or environment:
        env_key = ":" + ",".join(sorted(environments or ())) + "|" + (environment or "")
    meta_key = VALUE_START_META_KEY + env_key

    def _first():
        c = db._db
        row = c.execute("SELECT value FROM metadata WHERE key=?", [meta_key]).fetchone()
        if row and row[0]:
            return row[0]
        first = c.execute(
            f"SELECT MIN(started_at) FROM agent_runs WHERE trigger='schedule' AND verified{run_where}", run_params
        ).fetchone()[0]
        if first is None:
            return None
        c.execute(
            "INSERT OR IGNORE INTO metadata VALUES (?, ?)", [meta_key, first.astimezone(_et()).date().isoformat()]
        )
        return c.execute("SELECT value FROM metadata WHERE key=?", [meta_key]).fetchone()[0]

    start: date | None
    source: str | None
    if configured:
        try:
            start = datetime.fromisoformat(configured).date()
        except ValueError:
            raise ValueError(f"ALT_AGI_AGENT_VALUE_START_DATE {configured!r} is not YYYY-MM-DD") from None
        source = "ALT_AGI_AGENT_VALUE_START_DATE"
    else:
        first = await db.run_async(_first)
        start = date.fromisoformat(first) if first else None
        source = "first verified scheduled run" if start is not None else None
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

    def _do():
        c = db._db
        runs = c.execute(
            f"SELECT skill, status, verified, outcome, usage, run_id FROM agent_runs WHERE started_at >= ?{run_where}",
            [start_dt, *run_params],
        ).fetchall()
        findings = c.execute(
            "SELECT f.skill, f.kind, f.status, json_extract_string(f.details, '$.severity'), f.created_at, "
            "f.reviewed_at, (COALESCE(r1.verified, FALSE) OR COALESCE(r2.verified, FALSE)), f.grounded_in, "
            "i.finding_id IS NOT NULL, i.state, i.state_reason, i.state_updated_at "
            "FROM agent_findings f LEFT JOIN agent_runs r1 ON r1.run_id = f.run_id "
            "LEFT JOIN agent_finding_issues i ON i.finding_id = f.finding_id "
            "LEFT JOIN agent_runs r2 ON r2.run_id = f.last_run_id "
            f"WHERE f.created_at >= ?{f_where}",
            [start_dt, *f_params],
        ).fetchall()
        exps = c.execute(
            f"SELECT e.experiment_id, COALESCE(l.status, json_extract_string(e.spec, '$.status')), "
            f"{_EXP_RUN_SQL}, {_EXP_SKILL_SQL} FROM experiments e "
            "LEFT JOIN experiment_lifecycle l ON l.experiment_id = e.experiment_id "
            f"WHERE e.recorded_at >= ? AND {_EXP_RUN_SQL} LIKE 'agr\\_%' ESCAPE '\\'",
            [start_dt],
        ).fetchall()
        return runs, findings, exps

    runs, findings, exps = await db.run_async(_do)
    visible: set[str] | None = None
    if environments is not None or environment:
        visible = {r[5] for r in runs}
        exps = [e for e in exps if e[2] in visible]

    per_skill: dict[str, dict[str, Any]] = {}
    overall = _blank_skill()
    for skill, status, ver, outcome, usage, _rid in runs:
        row = per_skill.setdefault(skill or "", _blank_skill())
        tok = run_tokens(_json(usage))
        for agg in (row, overall):
            agg["runs"] += 1
            agg["tokens"] += tok
            if status not in ("skipped", "queued", "running"):
                agg["attempted"] += 1
            agg["verified"] += 1 if ver else 0
            agg["verified_no_op"] += 1 if ver and outcome == "no_op" else 0
            agg["failed"] += 1 if (status in _FAILED_STATUSES or (status == "completed" and not ver)) else 0

    def _fblank() -> dict[str, Any]:
        return {
            "by_kind": {},
            "defects_by_severity": dict.fromkeys(SEVERITIES, 0),
            "defects": {"open": 0, "escalated": 0, "confirmed": 0, "rejected": 0},
            "informational": 0,
            "from_unverified_runs": 0,
            # human review verdicts: reported for information, never counted as value
            "admin_reviewed": dict.fromkeys(("confirmed", "actioned", "rejected", "duplicate"), 0),
        }

    f_overall = _fblank()
    f_skill: dict[str, dict[str, Any]] = {}
    settle_hours: list[float] = []
    for (
        skill,
        kind,
        status,
        severity,
        created_at,
        _reviewed_at,
        run_verified,
        _grounded,
        has_issue,
        issue_state,
        issue_reason,
        issue_updated_at,
    ) in findings:
        fs = f_skill.setdefault(skill or "", _fblank())
        # Only AUTOMATIC signals count: the auto-filed issue closed as completed confirms,
        # not planned / duplicate rejects. An admin review verdict is reported separately.
        closed = has_issue and issue_state == "closed"
        auto = ISSUE_CLOSED_STATUS.get(issue_reason or "") if closed else None
        for agg in (fs, f_overall):
            if not run_verified:
                agg["from_unverified_runs"] += 1
                continue
            agg["by_kind"][kind] = agg["by_kind"].get(kind, 0) + 1
            if status in agg["admin_reviewed"] and auto is None:
                agg["admin_reviewed"][status] += 1
            if kind != "defect":
                agg["informational"] += 1  # opinions / hypotheses / questions: never "value"
                continue
            if severity in agg["defects_by_severity"]:
                agg["defects_by_severity"][severity] += 1
            bucket = auto or ("escalated" if has_issue else "open")
            agg["defects"][bucket] += 1
        if run_verified and kind == "defect" and auto and created_at is not None and issue_updated_at is not None:
            settle_hours.append((issue_updated_at - created_at).total_seconds() / 3600)
    for skill, agg in per_skill.items():
        agg["verified_rate"] = _rate(agg["verified"], agg["attempted"])
        agg["findings"] = f_skill.get(skill, _fblank())
    overall["verified_rate"] = _rate(overall["verified"], overall["attempted"])
    overall["findings"] = f_overall

    # Lifecycle status (the spec's status is the proposal-time value, never updated).
    exp_status: dict[str, int] = {}
    by_origin = {"copilot": 0, "autonomous": 0}
    for _e, st, _rid, exp_skill in exps:
        st = str(st or "UNKNOWN")
        exp_status[st] = exp_status.get(st, 0) + 1
        by_origin["copilot" if exp_skill == COPILOT_SKILL else "autonomous"] += 1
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

    vr = overall["verified_rate"]
    recommendation = None
    if trading_days < min_days:
        verdict = "COLLECTING"
        reason = f"{trading_days} of {min_days} trading days elapsed since {start.isoformat()} ({source})"
    elif value_points >= min_confirmed and vr is not None and vr >= VERDICT_MIN_VERIFIED_RATE:
        verdict = "VALUE_SHOWN"
        reason = (
            f"{confirmed} confirmed defect(s) + {improved} improved experiment(s)"
            f"{_forward_note(forward_confirmed, reverted)} = {value_points} "
            f">= {min_confirmed}; verified rate {_pct(vr)}"
        )
    else:
        verdict = "NO_VALUE_YET"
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


# ── Prometheus gauges for the alert rules ────────────────────────────────────


async def refresh_metrics(now_et: datetime | None = None) -> None:
    """Findings by status, review backlog age, scheduled-run missing/failed, budget."""
    from alt_agi import observability as obs  # noqa: PLC0415
    from alt_agi.agent_tier import service  # noqa: PLC0415
    from alt_agi.storage.agent_findings import AgentFindingsRepo  # noqa: PLC0415

    db = get_duck()
    repo = AgentFindingsRepo(db)
    for status, n in (await repo.status_counts()).items():
        obs.AGENT_FINDINGS.labels(status=status).set(n)
    oldest = await repo.oldest_open_created_at()
    obs.AGENT_FINDINGS_OLDEST_OPEN_AGE.set((datetime.now(UTC) - oldest).total_seconds() if oldest is not None else 0)

    try:
        verdict = await value_verdict()
        for v in VERDICTS:
            obs.AGENT_VALUE_VERDICT.labels(verdict=v).set(1 if verdict["verdict"] == v else 0)
        obs.AGENT_CONFIRMED_DEFECTS.set((verdict.get("overall") or {}).get("confirmed_defects") or 0)
    except ValueError:
        pass  # invalid AGENT_VALUE_START_DATE: reported by GET /v1/agent/value
    from alt_agi.config import settings  # noqa: PLC0415

    pending = await repo.escalation_candidates(
        settings.auto_escalate_severities, limit=1000, escalate_environments=settings.auto_escalate_environments
    )
    obs.AGENT_ESCALATIONS_PENDING.set(len(pending))
    oldest_pending = min((p["created_at"] for p in pending), default=None)
    obs.AGENT_ESCALATIONS_OLDEST_PENDING_AGE.set(
        (datetime.now(UTC) - datetime.fromisoformat(oldest_pending)).total_seconds() if oldest_pending else 0
    )

    budget = await service.budget_state(now_et)
    obs.AGENT_BUDGET_EXHAUSTED.set(0 if budget["can_start_run"] else 1)

    try:
        state = await service.schedule_state(now_et)
    except ValueError:
        return  # an invalid schedule is refused at startup / logged by the scheduler
    now_et = now_et or datetime.now(service._ET)
    for entry in state["entries"]:
        hh, mm = (int(x) for x in entry["at_et"].split(":"))
        deadline = now_et.replace(hour=hh, minute=mm, second=0, microsecond=0) + timedelta(
            minutes=SCHEDULE_GRACE_MINUTES
        )
        status = entry["status"]
        # A slot recorded skipped("missed: after cutoff") never ran: still missing for alerts.
        missed = status == "skipped" and entry.get("error") == service.MISSED_REASON
        missing = state["trading_day"] and now_et >= deadline and (entry["run_id"] is None or missed)
        # A verified no-op is a success; an attempt awaiting its bounded retry is not failed yet.
        failed = (
            entry["run_id"] is not None
            and status not in ("queued", "running", "skipped")
            and not (status == "completed" and entry["verified"])
            and not entry.get("retry_pending")
        )
        obs.AGENT_SCHEDULED_MISSING.labels(skill=entry["skill"]).set(1 if missing else 0)
        obs.AGENT_SCHEDULED_FAILED.labels(skill=entry["skill"]).set(1 if failed else 0)
