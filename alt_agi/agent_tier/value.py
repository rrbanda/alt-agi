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

``refresh_metrics()`` updates the Prometheus gauges behind the agent alert rules.
"""
from __future__ import annotations

import json
import statistics
from datetime import datetime, timedelta, timezone
from typing import Any

from alt_agi.storage.agent_findings import KINDS, STATUSES
from alt_agi.storage.agent_runs import run_tokens
from alt_agi.storage.duckdb_database import get_duck

MIN_REVIEWED = 10
VALUE_CONFIRMED_RATE = 0.30
LOW_VALUE_CONFIRMED_RATE = 0.10
MIN_VERIFIED_RATE = 0.80
UNREVIEWED_STALE_DAYS = 7
# A scheduled entry with no run this long after its slot counts as missing.
SCHEDULE_GRACE_MINUTES = 30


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
    return ("COALESCE(json_extract_string(args, '$.environment'), ?)",
            [settings.AGENT_SCHEDULE_ENVIRONMENT or "paper"])


def _env_filter(col_sql: str, col_params: list[Any], environments, environment: str | None,
                public_ok: bool) -> tuple[str, list[Any]]:
    clauses, params = [], []
    if environments is not None:
        allowed = sorted(set(environments) | ({"public"} if public_ok else set()))
        clauses.append(f"{col_sql} IN ({', '.join('?' for _ in allowed)})")
        params += col_params + allowed
    if environment:
        clauses.append(f"{col_sql} = ?")
        params += col_params + [environment]
    return (" AND " + " AND ".join(clauses)) if clauses else "", params


async def agent_value(window_days: int = 30, now: datetime | None = None, *,
                      environments: frozenset[str] | set[str] | None = None,
                      environment: str | None = None) -> dict[str, Any]:
    """``environments`` — the caller token's allowed list (None = unrestricted);
    ``environment`` — restrict to one environment."""
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(days=window_days)
    db = get_duck()
    env_sql, env_params = run_environment_sql()
    run_where, run_params = _env_filter(env_sql, env_params, environments, environment, public_ok=False)
    f_where, f_params = _env_filter("f.environment", [], environments, environment, public_ok=True)

    def _do():
        c = db._db
        runs = c.execute(
            "SELECT run_id, trigger, status, verified, usage, runtime, outcome FROM agent_runs "
            f"WHERE started_at >= ?{run_where}", [since, *run_params]).fetchall()
        findings = c.execute(
            "SELECT f.kind, f.status, f.created_at, f.reviewed_at, f.occurrences, "
            "COALESCE(r.verified, FALSE), f.grounded_in FROM agent_findings f "
            "LEFT JOIN agent_runs r ON r.run_id = f.run_id "
            f"WHERE f.created_at >= ?{f_where}", [since, *f_params]).fetchall()
        backlog = c.execute(
            "SELECT COUNT(*) FROM agent_findings f LEFT JOIN agent_runs r ON r.run_id = f.run_id "
            "WHERE f.status='open' AND f.created_at < ? AND COALESCE(r.verified, FALSE) "
            f"AND f.kind <> 'open_question'{f_where}",
            [now - timedelta(days=UNREVIEWED_STALE_DAYS), *f_params]).fetchone()[0]
        exps = c.execute(
            "SELECT e.experiment_id, json_extract_string(e.spec, '$.status'), "
            "json_extract_string(e.spec, '$.producer_run_id'), "
            "(SELECT COUNT(*) FROM experiment_results r WHERE r.experiment_id = e.experiment_id), "
            "(SELECT COUNT(*) FROM experiment_results r WHERE r.experiment_id = e.experiment_id "
            "   AND json_extract_string(r.result, '$.acceptance_met') = 'true') "
            "FROM experiments e WHERE e.recorded_at >= ? "
            "AND json_extract_string(e.spec, '$.producer_run_id') LIKE 'agr\\_%' ESCAPE '\\' "
            "ORDER BY e.recorded_at DESC", [since]).fetchall()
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
    f_status = {st: 0 for st in STATUSES}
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
    items = []
    with_results = accepted = 0
    for exp_id, status, run_id, n_results, n_accepted in exps:
        status = status or "UNKNOWN"
        exp_status[status] = exp_status.get(status, 0) + 1
        with_results += 1 if n_results else 0
        accepted += 1 if n_accepted else 0
        if len(items) < 20:
            items.append({"experiment_id": exp_id, "status": status, "producer_run_id": run_id,
                          "results": int(n_results), "acceptance_met": int(n_accepted)})

    assessment = _assessment(window_days, attempted, reviewed - f_status["duplicate"], confirmed_rate,
                             f_status["actioned"], verified_rate, headline)
    return {
        "window_days": window_days,
        "since": since.isoformat(),
        "until": now.isoformat(),
        "advisory_only": True,
        "environment_filter": (sorted(environments) if environments is not None else None),
        "environment": environment,
        "runs": {
            "total": len(runs), "scheduled": scheduled, "on_demand": on_demand,
            "attempted": attempted, "skipped": skipped, "by_status": by_status,
            "completed": completed, "verified": verified,
            "completion_rate": completion_rate, "verified_rate": verified_rate,
            "verified_published": verified - no_op, "verified_no_op": no_op,
            "over_token_cap": over_cap,
        },
        "tokens": {
            "total": tokens_total,
            "avg_per_run": round(tokens_total / attempted) if attempted else None,
            "per_verified_run": round(tokens_total / verified) if verified else None,
        },
        "findings": {
            "total": headline, "by_kind": by_kind, "by_status": f_status,
            "reviewed": reviewed, "reviewed_excluding_duplicates": reviewed - f_status["duplicate"],
            "confirmed_rate": confirmed_rate,
            "actioned": f_status["actioned"],
            "median_hours_to_review": round(statistics.median(review_hours), 2) if review_hours else None,
            "repeat_occurrences": repeats,
            f"open_older_than_{UNREVIEWED_STALE_DAYS}d": int(backlog),
            "counted": "grounded disagreements/hypotheses from verified runs",
            "excluded": {"from_unverified_runs": unverified, "ungrounded_open_questions": open_questions},
        },
        "experiments": {
            "proposed": len(exps), "by_status": exp_status, "with_results": with_results,
            "acceptance_met": accepted, "items": items,
        },
        "assessment": assessment,
    }


def _assessment(window_days: int, attempted: int, reviewed: int, confirmed_rate: float | None,
                actioned: int, verified_rate: float | None, n_findings: int) -> str:
    if attempted == 0:
        return (f"No agent runs in the last {window_days} days — the agent tier is not being exercised; "
                "value cannot be assessed.")
    if reviewed < MIN_REVIEWED:
        text = (f"{reviewed} reviewed finding(s) (<{MIN_REVIEWED}) out of {n_findings} — value not yet "
                "demonstrated. Review open findings (POST /v1/agent/findings/{id}/review).")
    elif confirmed_rate is not None and confirmed_rate >= VALUE_CONFIRMED_RATE and actioned >= 1:
        text = (f"Value demonstrated: {_pct(confirmed_rate)} of {reviewed} reviewed findings were confirmed "
                f"or actioned; {actioned} led to a change (actioned_ref).")
    elif confirmed_rate is not None and confirmed_rate < LOW_VALUE_CONFIRMED_RATE:
        text = (f"Low value: only {_pct(confirmed_rate)} of {reviewed} reviewed findings were confirmed or "
                "actioned — revise the skills or reduce the schedule.")
    else:
        text = (f"Mixed: {_pct(confirmed_rate)} of {reviewed} reviewed findings were confirmed or actioned; "
                f"{actioned} actioned. Not yet clear evidence of value.")
    if verified_rate is not None and verified_rate < MIN_VERIFIED_RATE:
        text += f" Only {_pct(verified_rate)} of attempted runs were verified."
    return text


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
    obs.AGENT_FINDINGS_OLDEST_OPEN_AGE.set(
        (datetime.now(timezone.utc) - oldest).total_seconds() if oldest is not None else 0)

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
            minutes=SCHEDULE_GRACE_MINUTES)
        missing = state["trading_day"] and now_et >= deadline and entry["run_id"] is None
        status = entry["status"]
        # A verified no-op is a success; an attempt awaiting its bounded retry is not failed yet.
        failed = (entry["run_id"] is not None and status not in ("queued", "running", "skipped")
                  and not (status == "completed" and entry["verified"])
                  and not entry.get("retry_pending"))
        obs.AGENT_SCHEDULED_MISSING.labels(skill=entry["skill"]).set(1 if missing else 0)
        obs.AGENT_SCHEDULED_FAILED.labels(skill=entry["skill"]).set(1 if failed else 0)
