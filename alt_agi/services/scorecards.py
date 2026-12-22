"""Role scorecards (spec 0003): each agent of the office measured like staff over ``window_days`` —
deterministic, read-only, from the run ledger, the findings / issue ledger and the experiment loop.

Per role:
- ``deliverables`` — its scheduled jobs on time / late / missed (``services.deliverables``) and the
  on-time rate over the judged ones;
- ``runs`` — its runs (eval replays and chat actions excluded, as in ``/v1/agent/value``): attempted,
  verified, verified rate, justified no-ops, failed;
- ``findings`` — defects of its verified runs settled by AUTOMATIC signals only (the auto-filed issue
  closed completed → confirmed, not planned / duplicate → rejected); admin reviews are reported as
  ``admin_reviewed`` and never count;
- ``experiments`` — experiments its runs proposed, by lifecycle status (the verdicts are the
  server's: IMPROVED → PROMOTABLE, NOT_REPLICATED, WORSE, ...);
- ``approval_health`` — its chat actions (a person approved or declined each write in Hermes):
  written vs declined / not written, unfinished;
- ``tokens`` — the tokens of its runs and chat actions (evaluation replays excluded, like everywhere
  else here), per run and per verified run over the same runs.

A run belongs to the role that owns its skill (roles.yaml); a ``chat-action`` belongs to @pm when it
is about the scheduled strategy, else to @coach (a pot). Environment rules: a token with an
``environments`` list counts only runs (and their experiments) in those environments and findings
from them or public records.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from alt_agi.config import settings
from alt_agi.services.agent_runs import CHAT_SKILL
from alt_agi.services.deliverables import ET, OfficeSchedule, deliverables, summarize
from alt_agi.storage.agent_findings import ISSUE_CLOSED_STATUS
from alt_agi.storage.agent_runs import AgentRunRepo, run_tokens
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.repos.agent_value import AgentValueQueries

UNASSIGNED = "unassigned"
_NOT_ATTEMPTED = ("skipped", "queued", "running")
_FAILED = ("failed", "cancelled", "interrupted", "timeout", "approval_denied", "error")
_UNFINISHED = ("queued", "running")
_RUN_LIMIT = 20000


def _json(val: Any) -> Any:
    if isinstance(val, str):
        try:
            return json.loads(val)
        except ValueError:
            return {}
    return val or {}


def _rate(num: int, den: int) -> float | None:
    return round(num / den, 4) if den else None


def _started(run: dict[str, Any]) -> datetime | None:
    try:
        return datetime.fromisoformat(str(run.get("started_at"))) if run.get("started_at") else None
    except ValueError:
        return None


def role_of_run(schedule: OfficeSchedule, skill: str | None, args: dict[str, Any] | None) -> str:
    if skill == CHAT_SKILL:
        strategy_role, pot_role = schedule.chat_roles
        scheduled = settings.AGENT_SCHEDULE_STRATEGY_ID
        return strategy_role if (args or {}).get("strategy_id") in (None, scheduled) else pot_role
    return schedule.skill_roles.get(skill or "", UNASSIGNED)


def _blank() -> dict[str, Any]:
    return {
        "runs": {"runs": 0, "attempted": 0, "verified": 0, "no_ops": 0, "failed": 0},
        "findings": {
            "defects_confirmed": 0,
            "defects_rejected": 0,
            "defects_open": 0,
            "defects_escalated": 0,
            "informational": 0,
            "from_unverified_runs": 0,
            "admin_reviewed": dict.fromkeys(("confirmed", "actioned", "rejected", "duplicate"), 0),
        },
        "experiments": {"proposed": 0, "by_status": {}},
        "approval_health": {"chat_actions": 0, "written": 0, "declined_or_not_written": 0, "unfinished": 0},
        "tokens": {"total": 0, "verified_runs": 0},
    }


def _count_run(card: dict[str, Any], run: dict[str, Any]) -> None:
    if run.get("trigger") == "eval":
        return  # evaluation replays: not the role's work, in no block (tokens included)
    status, verified = run.get("status"), bool(run.get("verified"))
    card["tokens"]["total"] += run_tokens(_json(run.get("usage")))
    card["tokens"]["verified_runs"] += 1 if verified else 0
    if run.get("trigger") == "chat":
        health = card["approval_health"]
        health["chat_actions"] += 1
        if status in _UNFINISHED:
            health["unfinished"] += 1
        else:
            health["written" if verified else "declined_or_not_written"] += 1
        return
    stats = card["runs"]
    stats["runs"] += 1
    stats["attempted"] += 0 if status in _NOT_ATTEMPTED else 1
    stats["verified"] += 1 if verified else 0
    stats["no_ops"] += 1 if verified and run.get("outcome") == "no_op" else 0
    stats["failed"] += 1 if status in _FAILED or (status == "completed" and not verified) else 0


def _count_finding(card: dict[str, Any], row: tuple) -> None:
    _skill, kind, status, _sev, _c, _r, run_verified, _g, has_issue, issue_state, issue_reason, _u = row[:12]
    f = card["findings"]
    if not run_verified:
        f["from_unverified_runs"] += 1
        return
    auto = ISSUE_CLOSED_STATUS.get(issue_reason or "") if has_issue and issue_state == "closed" else None
    if status in f["admin_reviewed"] and auto is None:
        f["admin_reviewed"][status] += 1
    if kind != "defect":
        f["informational"] += 1
        return
    bucket = {"confirmed": "defects_confirmed", "rejected": "defects_rejected"}.get(auto or "")
    f[bucket or ("defects_escalated" if has_issue else "defects_open")] += 1


_FINDING_RUN_ID = 12  # verdict_rows' finding column holding the producing run (#147)


def _count_findings(schedule: OfficeSchedule, cards: dict[str, Any], findings: list, run_roles: dict[str, str]) -> None:
    """Each finding to the role of its producing run (a chat-action about the scheduled strategy is @pm's,
    #147), else to its skill's owner."""
    for row in findings:
        run_id = row[_FINDING_RUN_ID] if len(row) > _FINDING_RUN_ID else None
        role = run_roles.get(run_id) if run_id else None
        _count_finding(cards[role or role_of_run(schedule, row[0], None)], row)


def _finish(card: dict[str, Any], delivered: list[dict[str, Any]]) -> dict[str, Any]:
    runs = card["runs"]
    runs["verified_rate"] = _rate(runs["verified"], runs["attempted"])
    health = card["approval_health"]
    health["written_rate"] = _rate(health["written"], health["written"] + health["declined_or_not_written"])
    tokens = card["tokens"]
    counted = runs["runs"] + health["chat_actions"]
    tokens["per_run"] = round(tokens["total"] / counted) if counted else None
    tokens["per_verified_run"] = round(tokens["total"] / tokens["verified_runs"]) if tokens["verified_runs"] else None
    missed = [d["deliverable_id"] for d in delivered if d["status"] == "missed"]
    return {"deliverables": {**summarize(delivered), "missed_ids": missed[:20]}, **card}


def _count_experiments(
    schedule: OfficeSchedule, cards: dict[str, Any], exps: list, run_roles: dict[str, str], restricted: bool
) -> None:
    """Each agent-proposed experiment to the role of its proposing run, by lifecycle status."""
    for _exp_id, status, run_id, skill in exps:
        if restricted and run_id not in run_roles:
            continue  # its proposing run is outside the caller's environments
        role = run_roles.get(run_id) or role_of_run(schedule, skill, None)
        block = cards[role]["experiments"]
        name = str(status or "UNKNOWN")
        block["proposed"] += 1
        block["by_status"][name] = block["by_status"].get(name, 0) + 1


async def _runs(principal: Any, since: datetime) -> list[dict[str, Any]]:
    rows = await AgentRunRepo(get_duck()).list(limit=_RUN_LIMIT, environments=getattr(principal, "environments", None))
    return [r for r in rows if (started := _started(r)) is not None and started >= since]


async def role_scorecards(
    schedule: OfficeSchedule, principal: Any, window_days: int, now: datetime | None = None
) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    since = now - timedelta(days=window_days)
    today = now.astimezone(ET).date()
    days = [today - timedelta(days=i) for i in range(window_days - 1, -1, -1)]
    delivered = await deliverables(schedule, principal, days, now)
    cards = {role: _blank() for role in (*schedule.roles, UNASSIGNED)}
    runs = await _runs(principal, since)
    run_roles = {r["run_id"]: role_of_run(schedule, r.get("skill"), r.get("args")) for r in runs}
    for run in runs:
        _count_run(cards[run_roles[run["run_id"]]], run)
    environments = getattr(principal, "environments", None)
    _unused, findings, exps = await AgentValueQueries(get_duck()).verdict_rows(
        start_dt=since, environments=environments, environment=None
    )
    _count_findings(schedule, cards, findings, run_roles)
    _count_experiments(schedule, cards, exps, run_roles, environments is not None)
    by_role = {role: [d for d in delivered if d["role"] == role] for role in cards}
    if cards[UNASSIGNED] == _blank():
        cards.pop(UNASSIGNED)  # every run / finding / experiment belongs to an office role
    out = {role: _finish(card, by_role[role]) for role, card in cards.items()}
    return {
        "window_days": window_days,
        "since": since.isoformat(),
        "until": now.isoformat(),
        "window": [days[0].isoformat(), today.isoformat()],
        "roles": out,
        "signals": "automatic only: deliverables from the run ledger, verified runs, defects settled by their "
        "auto-filed issue, server-computed experiment verdicts; admin reviews are informational",
    }
