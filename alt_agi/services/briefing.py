"""The office briefing (spec 0003): ``GET /v1/briefing?session_date&role`` — deterministic, read-only,
no LLM. What the owner must decide, what each role delivered, and the facts each role works from.

- ``decisions[]`` — each with a stable ``decision_id``, the owning ``role``, ``what``, ``why``, a
  ``deadline`` (ISO-8601 UTC), the ``safe_default`` (always: do nothing — and what that leaves in
  place) and ``links``. Sources: pots whose rules await re-confirmation, pots past the owner's own
  drawdown trigger, experiment promotion / revert PRs waiting for a merge, a strategy that meets the
  owner's paper → live criteria (the readiness card), escalated agent findings whose issue waits
  for the owner, and Hermes chat cards waiting for an approval (an active chat-action run).
- ``deliverables[]`` — the session's scheduled jobs on time / late / missed / pending
  (``services.deliverables``); a missed one is listed, never dropped.
- ``info`` — per role, the facts it works from (pots due, promotable experiments, readiness gaps, the
  kill switch, positions at risk, firing alerts, unfiled escalations, ...).

Decisions are the CURRENT state (an open PR stays a decision until it is merged or closed);
deliverables and pot checks are the asked-for session's. Every item carries its environment and is
shown only to a principal allowed to read it (``public`` always): a public-only token sees no pot,
run, account finding or position. ``role=chief`` (or no role) is the whole office; another role gets
its own items; ``sre`` (HolmesGPT) gets ops facts and the office jobs' deliverables — no decisions,
no per-pot row, no run id.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

from alt_agi.analytics.experiment_variants import changed_params
from alt_agi.config import settings
from alt_agi.market_calendar import ET, is_trading_day, next_trading_day, next_trading_day_at
from alt_agi.services.agent_runs import CHAT_SKILL
from alt_agi.services.deliverables import OfficeSchedule, deliverables, summarize
from alt_agi.services.experiments.promotions import list_promotions, list_reversals
from alt_agi.services.ops_alerts import list_alerts
from alt_agi.services.pot_reviews import pot_reviews
from alt_agi.services.profile_checks import latest_check
from alt_agi.services.risk import load_halt_state
from alt_agi.services.scorecards import role_of_run
from alt_agi.services.snapshots import SnapshotQuery, list_snapshots
from alt_agi.services.strategies import shelf, tear_sheet
from alt_agi.storage.agent_findings import AgentFindingsRepo
from alt_agi.storage.agent_runs import AgentRunRepo
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.repos.strategy_criteria import StrategyCriteriaRepo

SRE, CHIEF = "sre", "chief"
DO_NOTHING = "do nothing"
DRAWDOWN_RULE = "plan:drawdown"
STALE_FINDING_DAYS = 7
UNFILED_ESCALATION_HOURS = 24
MAX_FINDING_DECISIONS = 10
_ESCALATED_LIMIT = 500
FIX_PR_AT = "18:30"  # the engineer's fix-pr run (engineer/schedule.toml), weekdays ET
HEARTBEAT_AT = "18:05"  # the weekly heartbeat of the pot reviews (the week's last trading day)
PRE_DEPLOY_AT = "07:30"  # alt-infra refuses deploys 07:30-16:15 ET: a merge before ships before the open


def _iso(at: datetime) -> str:
    return at.astimezone(UTC).isoformat()


def _week_end_at(now: datetime, clock: str) -> datetime:
    """``clock`` ET on the last trading day of the current week (next week's once it has passed)."""
    day = now.astimezone(ET).date()
    for _ in range(2):
        while not is_trading_day(day):
            day += timedelta(days=1)
        end = day
        while next_trading_day(end).isocalendar()[:2] == end.isocalendar()[:2]:
            end = next_trading_day(end)
        hh, mm = (int(x) for x in clock.split(":"))
        at = datetime(end.year, end.month, end.day, hh, mm, tzinfo=ET)
        if at > now:
            return at
        day = end + timedelta(days=1)
    return at


def _decision(
    decision_id: str, role: str, kind: str, environment: str, **fields: Any
) -> dict[str, Any]:  # fmt: skip
    effect = fields.pop("effect")
    return {
        "decision_id": decision_id,
        "role": role,
        "kind": kind,
        "environment": environment,
        "what": fields["what"],
        "why": fields["why"],
        "deadline": _iso(fields["deadline"]),
        "safe_default": {"action": DO_NOTHING, "effect": effect},
        "links": fields.get("links", []),
        "subject": fields.get("subject"),
    }


def _link(rel: str, href: str | None) -> list[dict[str, str]]:
    return [{"rel": rel, "href": href}] if href else []


def _can(principal: Any, environment: str | None) -> bool:
    allowed = getattr(principal, "environments", None)
    return allowed is None or not environment or environment == "public" or environment in allowed


# ── decisions ────────────────────────────────────────────────────────────────


async def _pot_items(principal: Any, session: date, now: datetime) -> tuple[list[dict], dict[str, Any]]:
    report = await pot_reviews(principal, session, 1)
    decisions: list[dict] = []
    drawdowns: list[str] = []
    for pot in report["pots"]:
        sid, env, label = pot["strategy_id"], pot["environment"], pot["label"]
        links = _link("profile", f"/v1/profiles/{sid}")
        if pot["reconfirm_due"]:
            since = pot["rules_confirmed_on"] or "never"
            decisions.append(_decision(
                f"reconfirm:{sid}:{since}", "coach", "pot_reconfirm", env, subject=sid, links=links,
                what=f"{label}: do your rules still hold as written?",
                why=f"rules last confirmed {since}; they are re-confirmed once a quarter",
                deadline=_week_end_at(now, HEARTBEAT_AT),
                effect="the rules stay exactly as written and you are asked again on the weekly heartbeat",
            ))  # fmt: skip
        row = await latest_check(sid, env, session)
        results = ((row or {}).get("typed_output") or {}).get("results") or []
        hit = next((r for r in results if r.get("rule") == DRAWDOWN_RULE and r.get("status") == "attention"), None)
        if hit is not None:
            drawdowns.append(sid)
            decisions.append(_decision(
                f"drawdown:{sid}:{session.isoformat()}", "coach", "pot_drawdown", env, subject=sid,
                links=links + _link("check", f"/v1/intelligence/{(row or {}).get('intelligence_id')}"),
                what=f"{label}: your holdings are past the drawdown trigger you set — follow your plan?",
                why=str(hit.get("summary") or "plan:drawdown is attention in the session's check"),
                deadline=next_trading_day_at(now, "09:30"),
                effect="nothing is sold or changed; the daily check keeps flagging it",
            ))  # fmt: skip
    info = {
        "pots": len(report["pots"]),
        "due": report["due"],
        "reconfirm": report["reconfirm"],
        "drawdown": drawdowns,
        "feedback_due": report["feedback_due"],
    }
    return decisions, info


def _change(item: dict[str, Any]) -> str:
    current = item.get("current_values") or {}
    return ", ".join(f"{k}: {current.get(k)} → {v}" for k, v in changed_params(item.get("variant")).items())


async def _experiment_items(principal: Any, now: datetime) -> tuple[list[dict], dict[str, Any]]:
    env = settings.AGENT_SCHEDULE_ENVIRONMENT
    if not _can(principal, env):
        return [], {}
    promotions, reversals = (await list_promotions())["items"], (await list_reversals())["items"]
    deadline = next_trading_day_at(now, PRE_DEPLOY_AT)
    decisions = []
    for p in promotions:
        if p["status"] == "PR_OPENED":
            eid = p["experiment_id"]
            decisions.append(_decision(
                f"promotion-pr:{eid}", "pm", "experiment_promotion", env, subject=eid, deadline=deadline,
                links=_link("pull_request", p.get("pr_url")) + _link("proof", f"/v1/experiments/{eid}/proof"),
                what=f"Merge or close the alt-backend PR promoting experiment {eid} ({_change(p)})",
                why="the experiment improved on its primary window and replicated (PROMOTABLE); only a merge changes "
                "the strategy",
                effect="the PR stays open and the strategy keeps its current parameters",
            ))  # fmt: skip
    for r in reversals:
        if r["status"] == "REVERSAL_PR_OPENED":
            eid = r["experiment_id"]
            decisions.append(_decision(
                f"reversal-pr:{eid}", "pm", "experiment_reversal", env, subject=eid, deadline=deadline,
                links=_link("pull_request", r.get("reversal_pr_url")) + _link("proof", f"/v1/experiments/{eid}/proof"),
                what=f"Merge or close the alt-backend PR reverting experiment {eid}",
                why=f"forward data after the promotion: {r.get('forward_verdict')} over {r.get('forward_days')} days",
                effect="the promoted parameters stay in place and forward monitoring continues",
            ))  # fmt: skip
    info = {
        "promotable_without_pr": [p["experiment_id"] for p in promotions if p["status"] == "PROMOTABLE"],
        "reversal_proposed": [r["experiment_id"] for r in reversals if r["status"] == "REVERSAL_PROPOSED"],
    }
    return decisions, info


async def _readiness_items(principal: Any, now: datetime) -> tuple[list[dict], dict[str, Any]]:
    env = settings.AGENT_SCHEDULE_ENVIRONMENT
    if not _can(principal, env):
        return [], {}
    decisions, info = [], {}
    repo = StrategyCriteriaRepo(get_duck())
    for entry in shelf():
        sid = entry["strategy_id"]
        if entry["stage"] != "paper" or await repo.get(sid) is None:
            continue
        readiness = (await tear_sheet(sid, env)).get("readiness") or {}
        info[sid] = {"all_met": readiness.get("all_met"), "unmet": readiness.get("unmet") or []}
        if readiness.get("all_met"):
            decisions.append(_decision(
                f"go-live-readiness:{sid}", "pm", "readiness", env, subject=sid,
                links=_link("tear_sheet", f"/v1/strategies/{sid}?environment={env}"),
                what=f"{sid} meets every paper → live criterion you set — decide whether to pursue live",
                why="the readiness card checks your own criteria against the recorded evidence; facts, not advice",
                deadline=_week_end_at(now, HEARTBEAT_AT),
                effect="the strategy stays on paper; going live is never a runtime action",
            ))  # fmt: skip
    return decisions, info


async def _finding_items(principal: Any, now: datetime) -> tuple[list[dict], dict[str, Any]]:
    repo = AgentFindingsRepo(get_duck())
    envs = getattr(principal, "environments", None)
    decisions = []
    waiting = []
    for f in await repo.list(status="escalated", kind="defect", environments=envs, limit=_ESCALATED_LIMIT):
        issue = await repo.get_issue(f["finding_id"]) or {}
        if issue.get("state") not in (None, "open"):
            continue
        waiting.append(f["finding_id"])
        if len(waiting) > MAX_FINDING_DECISIONS:
            continue  # counted in info (finding_issues_open / _not_listed), not a card each
        severity = (f.get("details") or {}).get("severity") or "unrated"
        decisions.append(_decision(
            f"finding:{f['finding_id']}", "chief", "finding_issue", f.get("environment") or "public",
            subject=f["finding_id"], deadline=next_trading_day_at(now, FIX_PR_AT),
            links=_link("issue", issue.get("issue_url")) + _link("finding", f"/v1/agent/findings/{f['finding_id']}"),
            what=f"Issue #{issue.get('issue_number')}: label it agent-fix for the engineer, or close it",
            why=f"a {severity} defect from {f.get('skill')} was auto-escalated and its issue is open",
            effect="the issue stays open; nothing is fixed and the finding stays escalated",
        ))  # fmt: skip
    stale_before = now - timedelta(days=STALE_FINDING_DAYS)
    opened = await repo.list(status="open", kind="defect", environments=envs, limit=500)
    stale = [f["finding_id"] for f in opened if _when(f.get("created_at"), now) < stale_before]
    return decisions, {
        "finding_issues_open": len(waiting),
        "finding_issues_not_listed": waiting[MAX_FINDING_DECISIONS:],
        "open_defects_older_than_7_days": stale[:20],
    }


async def _unfiled_escalations(principal: Any, now: datetime) -> list[str]:
    """Auto-escalation candidates the host-side issue filer has not filed for 24 h (an ops signal)."""
    unfiled = await AgentFindingsRepo(get_duck()).escalation_candidates(
        settings.auto_escalate_severities, environments=getattr(principal, "environments", None),
        escalate_environments=settings.auto_escalate_environments,
    )  # fmt: skip
    filed_by = now - timedelta(hours=UNFILED_ESCALATION_HOURS)
    return [f["finding_id"] for f in unfiled if _when(f.get("created_at"), now) < filed_by][:20]


def _when(raw: Any, default: datetime) -> datetime:
    """A finding row's timestamp: the findings repo returns ISO-8601 text (UTC); a datetime is accepted too,
    anything missing or unparsable counts as ``default`` (i.e. not yet stale). #140."""
    if isinstance(raw, datetime):
        return raw if raw.tzinfo else raw.replace(tzinfo=UTC)
    if isinstance(raw, str) and raw:
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError:
            return default
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    return default


async def _card_items(schedule: OfficeSchedule, principal: Any) -> list[dict]:
    repo = AgentRunRepo(get_duck())
    envs = getattr(principal, "environments", None)
    runs = [
        r
        for status in ("queued", "running")
        for r in await repo.list(skill=CHAT_SKILL, status=status, limit=50, environments=envs)
    ]
    out = []
    for run in runs:
        started = datetime.fromisoformat(str(run["started_at"]))
        out.append(_decision(
            f"card:{run['run_id']}", role_of_run(schedule, CHAT_SKILL, run.get("args")), "chat_card",
            str((run.get("args") or {}).get("environment") or settings.AGENT_SCHEDULE_ENVIRONMENT),
            subject=run["run_id"], links=_link("run", f"/v1/agent/runs/{run['run_id']}"),
            what="A chat change card may be waiting for your approval in its Mattermost thread",
            why="a chat-action run is active; Hermes holds its write until an approver answers",
            deadline=started + timedelta(seconds=float(settings.AGENT_RUN_TIMEOUT_SECONDS)),
            effect="the change is not made; the run times out and nothing is written",
        ))  # fmt: skip
    return out


# ── sre facts ────────────────────────────────────────────────────────────────


async def _positions_at_risk(principal: Any, session: date) -> dict[str, Any]:
    env, sid = settings.AGENT_SCHEDULE_ENVIRONMENT, settings.AGENT_SCHEDULE_STRATEGY_ID
    if not _can(principal, env):
        return {"available": False, "reason": "not visible to this principal"}
    q = SnapshotQuery(
        snapshot_type="PORTFOLIO", strategy_id=sid, environment=env, session_date=session.isoformat(), limit=1
    )
    items = (await list_snapshots(q))["items"]
    if not items:
        return {"available": False, "reason": f"no PORTFOLIO snapshot for {sid} {env} on {session.isoformat()}"}
    snap = items[0]
    positions = (snap.get("payload") or {}).get("positions") or []
    losing = [p for p in positions if p.get("unrealized_pnl") is not None and float(p["unrealized_pnl"]) < 0]
    return {
        "available": True,
        "snapshot_id": snap.get("snapshot_id"),
        "observed_at": snap.get("observed_at"),
        "open_positions": len(positions),
        "strategy_owned": sum(1 for p in positions if p.get("strategy_owned")),
        "losing": [{"symbol": p.get("symbol"), "unrealized_pnl": p.get("unrealized_pnl")} for p in losing],
    }


async def _sre_info(principal: Any, session: date, rows: list[dict], now: datetime) -> dict[str, Any]:
    halt = await load_halt_state()
    alerts = await list_alerts(principal, status="firing", severity=None, since=None, limit=1)
    missed = [r["deliverable_id"] for r in rows if r["status"] in ("missed", "late_in_progress")]
    return {
        "escalations_unfiled_over_24h": await _unfiled_escalations(principal, now),
        "kill_switch": {
            "trading_allowed": bool(halt.get("trading_allowed", True)),
            "reason": halt.get("halt_reason"),
            "halted_at": halt.get("halted_at"),
        },
        "positions_at_risk": await _positions_at_risk(principal, session),
        "alerts_firing": alerts["counts"]["firing_total"],
        "deliverables_missed": missed,
    }


# ── assembly ─────────────────────────────────────────────────────────────────


def _for_role(items: list[dict], role: str | None) -> list[dict]:
    return items if role in (None, CHIEF) else [i for i in items if i["role"] == role]


def _ops_rows(rows: list[dict]) -> list[dict]:
    """What @sre (HolmesGPT) sees of the deliverables: the office jobs only — no per-pot row (a
    person's pot) and no run id; ops facts, not personal records."""
    return [{**r, "run_id": None} for r in rows if not r.get("subject")]


async def briefing(
    schedule: OfficeSchedule, principal: Any, session: date, role: str | None, now: datetime | None = None
) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    rows = await deliverables(schedule, principal, [session], now)
    decisions: list[dict] = []
    info: dict[str, dict[str, Any]] = {r: {} for r in (*schedule.roles, SRE)}
    if role != SRE:
        pot_d, info["coach"]["pots"] = await _pot_items(principal, session, now)
        exp_d, info["pm"]["experiments"] = await _experiment_items(principal, now)
        ready_d, info["pm"]["readiness"] = await _readiness_items(principal, now)
        find_d, info[CHIEF]["findings"] = await _finding_items(principal, now)
        found = (*pot_d, *exp_d, *ready_d, *find_d, *await _card_items(schedule, principal))
        visible = [d for d in found if _can(principal, d["environment"])]
        decisions = sorted(visible, key=lambda d: (d["deadline"], d["decision_id"]))
    for name, block in info.items():
        block["deliverables"] = summarize(x for x in rows if x["role"] == name)
    if role in (None, CHIEF, SRE):
        info[SRE].update(await _sre_info(principal, session, rows if role != SRE else _ops_rows(rows), now))
    shown = _ops_rows(rows) if role == SRE else _for_role(rows, role)
    return {
        "session_date": session.isoformat(),
        "role": role,
        "as_of": _iso(now),
        "trading_day": is_trading_day(session),
        "decisions": [] if role == SRE else _for_role(decisions, role),
        "deliverables": shown,
        "deliverables_summary": summarize(shown),
        "info": info if role in (None, CHIEF) else {role: info.get(role, {})},
        "safe_default": f"every decision's safe default is to {DO_NOTHING}: nothing changes until you act",
    }
