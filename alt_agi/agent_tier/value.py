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

import statistics
from datetime import datetime, timedelta, UTC
from typing import Any

from alt_agi.agent_tier.tool_failures import failure_summary
from alt_agi.storage.agent_findings import KINDS, STATUSES
from alt_agi.storage.agent_runs import run_tokens
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.repos.agent_value import AgentValueQueries
from alt_agi.agent_tier.verdict import (
    COPILOT_SKILL,
    VALUE_START_META_KEY,
    VERDICT_MIN_VERIFIED_RATE,
    VERDICTS,
    _json,
    _pct,
    _rate,
    experiment_outcomes,
    value_verdict,
)

__all__ = [
    "COPILOT_SKILL",
    "VALUE_START_META_KEY",
    "VERDICTS",
    "VERDICT_MIN_VERIFIED_RATE",
    "agent_value",
    "experiment_outcomes",
    "refresh_metrics",
    "value_verdict",
]

MIN_REVIEWED = 10
VALUE_CONFIRMED_RATE = 0.30
LOW_VALUE_CONFIRMED_RATE = 0.10
MIN_VERIFIED_RATE = 0.80
UNREVIEWED_STALE_DAYS = 7
# A scheduled entry with no run this long after its slot counts as missing.
SCHEDULE_GRACE_MINUTES = 30


def _run_stats(runs: list) -> dict[str, Any]:
    by_status: dict[str, int] = {}
    scheduled = on_demand = verified = completed = no_op = 0
    tokens_total = 0
    for _rid, trigger, status, ver, usage, _runtime, outcome in runs:
        by_status[status] = by_status.get(status, 0) + 1
        if trigger == "schedule":
            scheduled += 1
        else:
            on_demand += 1
        verified += 1 if ver else 0
        no_op += 1 if ver and outcome == "no_op" else 0
        completed += 1 if status == "completed" else 0
        tokens_total += run_tokens(_json(usage))
    skipped = by_status.get("skipped", 0)
    attempted = len(runs) - skipped - by_status.get("queued", 0) - by_status.get("running", 0)
    runs_out = {
        "total": len(runs),
        "scheduled": scheduled,
        "on_demand": on_demand,
        "attempted": attempted,
        "skipped": skipped,
        "by_status": by_status,
        "completed": completed,
        "verified": verified,
        "completion_rate": _rate(completed, attempted),
        "verified_rate": _rate(verified, attempted),
        "verified_published": verified - no_op,
        "verified_no_op": no_op,
        "over_token_cap": 0,  # retired per-run cap flag; kept constant for payload compatibility
    }
    tokens = {
        "total": tokens_total,
        "avg_per_run": round(tokens_total / attempted) if attempted else None,
        "per_verified_run": round(tokens_total / verified) if verified else None,
    }
    return {"runs": runs_out, "tokens": tokens}


def _finding_stats(findings: list, backlog: Any) -> dict[str, Any]:
    """Headline: grounded findings of verified runs."""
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
    return {
        "total": headline,
        "by_kind": by_kind,
        "by_status": f_status,
        "reviewed": reviewed,
        "reviewed_excluding_duplicates": reviewed - f_status["duplicate"],
        # A duplicate verdict says nothing about the finding's merit: not in the denominator.
        "confirmed_rate": _rate(valuable, reviewed - f_status["duplicate"]),
        "actioned": f_status["actioned"],
        "median_hours_to_review": round(statistics.median(review_hours), 2) if review_hours else None,
        "repeat_occurrences": repeats,
        f"open_older_than_{UNREVIEWED_STALE_DAYS}d": int(backlog),
        "counted": "grounded disagreements/hypotheses from verified runs",
        "excluded": {"from_unverified_runs": unverified, "ungrounded_open_questions": open_questions},
    }


def _experiment_stats(exps: list) -> dict[str, Any]:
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
    return {
        "proposed": len(exps),
        "by_status": exp_status,
        "with_results": with_results,
        "acceptance_met": accepted,
        "items": items,
    }


async def _profile_outcomes(environments: frozenset[str] | set[str] | None) -> list[dict[str, Any]]:
    """Non-ORB profiles scored only from their own outcome records."""
    from alt_agi.services.journal import profile_outcome_report  # noqa: PLC0415

    return await profile_outcome_report(environments)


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
    runs, findings, backlog, exps = await AgentValueQueries(get_duck()).window_rows(
        since=since,
        stale_before=now - timedelta(days=UNREVIEWED_STALE_DAYS),
        environments=environments,
        environment=environment,
    )
    if environments is not None or environment:
        visible = {r[0] for r in runs}
        exps = [e for e in exps if e[2] in visible]
    run_stats = _run_stats(runs)
    finding_stats = _finding_stats(findings, backlog)
    assessment = _assessment(window_days, run_stats["runs"], finding_stats)
    learning_envs = frozenset({environment}) if environment else environments
    tool_failures = await failure_summary(since, frozenset(learning_envs) if learning_envs is not None else None)
    return {
        "window_days": window_days,
        "since": since.isoformat(),
        "until": now.isoformat(),
        "advisory_only": True,
        "environment_filter": (sorted(environments) if environments is not None else None),
        "environment": environment,
        "runs": run_stats["runs"],
        "tokens": run_stats["tokens"],
        "findings": finding_stats,
        "experiments": _experiment_stats(exps),
        "tool_failures": tool_failures,
        "assessment": assessment,
        "profile_outcomes": await _profile_outcomes(environments),
    }


def _assessment(window_days: int, runs: dict[str, Any], findings: dict[str, Any]) -> str:
    attempted = runs["attempted"]
    verified_rate = runs["verified_rate"]
    reviewed = findings["reviewed_excluding_duplicates"]
    confirmed_rate = findings["confirmed_rate"]
    actioned = findings["actioned"]
    n_findings = findings["total"]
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


# ── Prometheus gauges for the alert rules ────────────────────────────────────


async def _refresh_finding_gauges(obs: Any, repo: Any) -> None:
    for status, n in (await repo.status_counts()).items():
        obs.AGENT_FINDINGS.labels(status=status).set(n)
    oldest = await repo.oldest_open_created_at()
    obs.AGENT_FINDINGS_OLDEST_OPEN_AGE.set((datetime.now(UTC) - oldest).total_seconds() if oldest is not None else 0)


async def _refresh_verdict_gauges(obs: Any) -> None:
    try:
        verdict = await value_verdict()
        for v in VERDICTS:
            obs.AGENT_VALUE_VERDICT.labels(verdict=v).set(1 if verdict["verdict"] == v else 0)
        obs.AGENT_CONFIRMED_DEFECTS.set((verdict.get("overall") or {}).get("confirmed_defects") or 0)
    except ValueError:
        pass  # invalid AGENT_VALUE_START_DATE: reported by GET /v1/agent/value


async def _refresh_escalation_gauges(obs: Any, repo: Any) -> None:
    from alt_agi.config import settings  # noqa: PLC0415

    pending = await repo.escalation_candidates(
        settings.auto_escalate_severities, limit=1000, escalate_environments=settings.auto_escalate_environments
    )
    obs.AGENT_ESCALATIONS_PENDING.set(len(pending))
    oldest_pending = min((p["created_at"] for p in pending), default=None)
    obs.AGENT_ESCALATIONS_OLDEST_PENDING_AGE.set(
        (datetime.now(UTC) - datetime.fromisoformat(oldest_pending)).total_seconds() if oldest_pending else 0
    )


def _schedule_entry_flags(entry: dict[str, Any], *, now_et: datetime, trading_day: Any, missed_reason: str) -> tuple:
    """(missing, failed) alert flags of one schedule entry."""
    hh, mm = (int(x) for x in entry["at_et"].split(":"))
    deadline = now_et.replace(hour=hh, minute=mm, second=0, microsecond=0) + timedelta(minutes=SCHEDULE_GRACE_MINUTES)
    status = entry["status"]
    # A slot recorded skipped("missed: after cutoff") never ran: still missing for alerts.
    missed = status == "skipped" and entry.get("error") == missed_reason
    missing = trading_day and now_et >= deadline and (entry["run_id"] is None or missed)
    # A verified no-op is a success; an attempt awaiting its bounded retry is not failed yet.
    failed = (
        entry["run_id"] is not None
        and status not in ("queued", "running", "skipped")
        and not (status == "completed" and entry["verified"])
        and not entry.get("retry_pending")
    )
    return missing, failed


async def refresh_metrics(now_et: datetime | None = None) -> None:
    """Findings by status, review backlog age, scheduled-run missing/failed."""
    from alt_agi import observability as obs  # noqa: PLC0415
    from alt_agi.agent_tier import service  # noqa: PLC0415
    from alt_agi.storage.agent_findings import AgentFindingsRepo  # noqa: PLC0415

    repo = AgentFindingsRepo(get_duck())
    await _refresh_finding_gauges(obs, repo)
    await _refresh_verdict_gauges(obs)
    await _refresh_escalation_gauges(obs, repo)

    try:
        state = await service.schedule_state(now_et)
    except ValueError:
        return  # an invalid schedule is refused at startup / logged by the scheduler
    now_et = now_et or datetime.now(service._ET)
    entries = list(state["entries"])
    covered = {e["skill"] for e in entries}
    entries += [e for e in await service.harness_schedule_state(now_et) if e["skill"] not in covered]
    for entry in entries:
        missing, failed = _schedule_entry_flags(
            entry, now_et=now_et, trading_day=state["trading_day"], missed_reason=service.MISSED_REASON
        )
        # office jobs (two per office skill) are labelled by job name; every other entry by its skill
        label = entry.get("metric_label") or entry["skill"]
        obs.AGENT_SCHEDULED_MISSING.labels(skill=label).set(1 if missing else 0)
        obs.AGENT_SCHEDULED_FAILED.labels(skill=label).set(1 if failed else 0)
