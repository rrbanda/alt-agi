"""Run verification (what ``verified=true`` means — see agent_tier/service.py) and the
legitimate no-op outcome (MCP ``report_no_op``)."""

from __future__ import annotations

import json
from typing import Any

from alt_agi.adapters import agent_harness
from alt_agi.agent_tier.catalog import NoOpRefused
from alt_agi.config import settings
from alt_agi.agent_tier.skill_outputs import CLEAN_PRE_OPEN, NO_NEW_SIGNALS, NOTHING_TO_REPORT
from alt_agi.services.agent_runs import active_run_by_id, agent_tier_state
from alt_agi.storage.agent_runs import AgentRunRepo
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.repos.agent_records import AgentRecordQueries


def _as_dict(value: Any) -> dict[str, Any]:
    """``value`` if it is a dict, else a new empty dict."""
    return value if isinstance(value, dict) else {}


def _repo() -> AgentRunRepo:
    return AgentRunRepo(get_duck())


async def _produced_intelligence(run_id: str) -> list[dict[str, Any]]:
    out = []
    for iid, skill, tot, typed in await AgentRecordQueries(get_duck()).produced_intelligence(run_id):
        if isinstance(typed, str):
            try:
                typed = json.loads(typed)
            except ValueError:
                typed = None
        out.append({"intelligence_id": iid, "skill_name": skill, "typed_output_type": tot, "typed_output": typed})
    return out


# ── no-op outcome ────────────────────────────────────────────────────────────


def _is_zero_row_read(entry: dict[str, Any], tool: str, required: dict[str, Any], scope: Any) -> bool:
    """True when ``entry`` is a kept ``tool`` read in the run's scope with the ``required``
    args that returned zero items."""
    a = _as_dict(entry.get("args"))
    payload = entry.get("payload") if isinstance(entry.get("payload"), dict) else None
    if entry.get("tool") != tool or payload is None or not entry.get("payload_kept"):
        return False
    if scope.session_date and a.get("session_date") != scope.session_date:
        return False
    if a.get("environment") not in (None, scope.environment):
        return False
    if tool == "list_intelligence" and (
        a.get("strategy_id") != scope.strategy_id or a.get("exclude_expired") != "false"
    ):
        return False
    if any(a.get(k) != v for k, v in required.items()):
        return False
    items = payload.get("items")
    return isinstance(items, list) and len(items) == 0


def _missing_read_problem(tool: str, required: dict[str, Any], scope: Any, spec: Any) -> str:
    return (
        f"no cited zero-row read {tool}({', '.join(f'{k}={v!r}' for k, v in required.items())}) for "
        f"session_date={scope.session_date!r}, environment={scope.environment!r}"
        + (", strategy_id=" + repr(scope.strategy_id) + ", include_expired=true" if tool == "list_intelligence" else "")
        + f" — required: {spec.describe_no_op()}"
    )


async def _own_entries(led: Any, run_id: str, evidence_ids: list[str]) -> tuple[list[dict[str, Any]], list[str]]:
    """The cited ledger entries of this run, and a problem naming cited ids that are not."""
    entries = await led.get_many(list(dict.fromkeys(evidence_ids)))
    own = [e for e in entries.values() if e["run_id"] == run_id]
    unknown = [i for i in evidence_ids if i not in entries or entries[i]["run_id"] != run_id]
    return own, ([f"evidence ids {unknown} are not in this run's ledger"] if unknown else [])


def _no_op_rule_check(rule: str | None):
    """The named no-op rule's check (``SkillSpec.no_op_rule``), or None for the zero-row reads."""
    from alt_agi.agent_tier import clean_no_op, lab_runs  # noqa: PLC0415
    from alt_agi.agent_tier.experiment_no_op import experiment_queue_no_op_problems  # noqa: PLC0415

    return {
        "experiment_queue": experiment_queue_no_op_problems,
        "no_activity": clean_no_op.no_activity_no_op_problems,
        "clean_record": clean_no_op.clean_record_no_op_problems,
        NOTHING_TO_REPORT: clean_no_op.nothing_to_report_no_op_problems,
        NO_NEW_SIGNALS: clean_no_op.no_new_signals_no_op_problems,
        CLEAN_PRE_OPEN: clean_no_op.clean_pre_open_no_op_problems,
        lab_runs.NO_LAB_RESEARCH: lab_runs.no_lab_research_no_op_problems,
        lab_runs.NO_LAB_REPORTS: lab_runs.no_lab_reports_no_op_problems,
    }.get(rule or "")


async def no_op_problems(run_id: str, evidence_ids: list[str]) -> list[str]:
    """Why a no-op outcome is not justified by the run's ledger ([] when it is)."""
    from alt_agi.agent_tier.evidence import ledger, load_run_scope  # noqa: PLC0415
    from alt_agi.agent_tier.skill_outputs import spec_for  # noqa: PLC0415

    scope = await load_run_scope(run_id)
    if scope is None:
        return [f"unknown run {run_id!r}"]
    spec = spec_for(scope.skill)
    rule = _no_op_rule_check(spec.no_op_rule) if spec is not None else None
    if rule is not None:
        return await rule(run_id, evidence_ids)
    if spec is None or not spec.no_op_reads:
        return [f"skill {scope.skill!r} has no no-op outcome — publish its analysis"]
    own, problems = await _own_entries(ledger(), run_id, evidence_ids)
    for tool, required in spec.no_op_reads:
        if not any(_is_zero_row_read(e, tool, required, scope) for e in own):
            problems.append(_missing_read_problem(tool, required, scope, spec))
    return problems


async def _runnable_experiments(skill: str | None, run_id: str) -> list[str]:
    """``experiment:<id>`` for runnable experiments (QUEUED variant) this run created, when
    the skill counts them as its expected output (SkillSpec.experiments)."""
    from alt_agi.agent_tier.skill_outputs import spec_for  # noqa: PLC0415

    spec = spec_for(skill)
    if spec is None or not spec.experiments:
        return []
    ids = await AgentRecordQueries(get_duck()).run_experiment_ids(run_id, runnable_only=True)
    return [f"experiment:{eid}" for eid in ids]


async def _pot_changes(skill: str | None, run_id: str) -> list[str]:
    """``change:<id>`` for the pot changes a chat-action run made (a person's diff card)."""
    if skill != "chat-action":
        return []
    from alt_agi.services.pot_changes import change_ids_for_run  # noqa: PLC0415

    return [f"change:{cid}" for cid in await change_ids_for_run(run_id)]


async def _lab_records(skill: str | None, run_id: str) -> list[str]:
    """Strategy Lab records the run wrote (spec 0017): its skill's expected output."""
    from alt_agi.agent_tier.lab_runs import lab_records  # noqa: PLC0415

    return await lab_records(skill, run_id)


async def record_no_op(run_id: str, reason: str, evidence_ids: list[str]) -> None:
    """Record a legitimate "nothing to review" outcome for an active run of any slot (MCP
    report_no_op resolves the caller's own run)."""
    from alt_agi.agent_tier.skill_outputs import is_expected_output  # noqa: PLC0415

    run = active_run_by_id(run_id)
    if run is None:
        raise NoOpRefused("no active run")
    produced = await _produced_intelligence(run_id)
    if any(is_expected_output(run.skill, p["typed_output_type"], p["typed_output"]) for p in produced):
        raise NoOpRefused("this run already published its analysis")
    if await _runnable_experiments(run.skill, run_id):
        raise NoOpRefused("this run already created a runnable experiment")
    from alt_agi.agent_tier.skill_outputs import spec_for  # noqa: PLC0415

    spec = spec_for(run.skill)
    justification = None
    if spec is not None and spec.no_op_rule == "experiment_queue":
        from alt_agi.agent_tier.experiment_no_op import assess_experiment_no_op  # noqa: PLC0415

        problems, justification = await assess_experiment_no_op(run_id, evidence_ids)
    else:
        problems = await no_op_problems(run_id, evidence_ids)
    if problems:
        raise NoOpRefused("; ".join(problems))
    detail: dict[str, Any] = {"reason": reason[:1000], "evidence_ids": evidence_ids}
    if justification:
        detail["justification"] = justification
    await _repo().update(run_id, outcome="no_op", outcome_detail=detail)


# ── verification ─────────────────────────────────────────────────────────────


def _result_fields(result: agent_harness.RunResult, produced: list[str]) -> dict[str, Any]:
    """The run row fields recorded from the harness result (unverified until checked)."""
    return {
        "harness_run_id": result.run_id,
        "status": result.status,
        "usage": result.usage,
        "runtime": {
            **result.runtime,
            "elapsed_seconds": result.elapsed_seconds,
            "events_seen": result.events_seen,
            "stopped": result.stopped,
            "tool_errors": result.tool_errors,
            "skill_sha256": result.skill_sha256,
        },
        "tools_called": result.tools_called,
        "skill_loaded": result.skill_loaded,
        "produced_record_ids": produced,
        "error": result.error,
        "verified": False,
        "outcome": None,
    }


async def _gateway_problems(result: agent_harness.RunResult) -> list[str]:
    """(a) the gateway confirms ``completed``; (b) the skill text reached the agent."""
    problems: list[str] = []
    try:
        status = await agent_harness.get_run_status(
            settings.AGENT_URL,
            settings.AGENT_API_KEY.get_secret_value(),
            result.run_id or "",
            runs_path=settings.AGENT_RUNS_PATH,
        )
        if status.get("status") != "completed":
            problems.append(f"gateway reports status {status.get('status')!r}")
    except Exception as exc:
        problems.append(f"gateway status check failed: {exc}")
    if not result.skill_loaded:
        problems.append("the reviewed skill text was not delivered with the run")
    return problems


async def _outcome_problems(
    run_id: str, skill: str, row: dict[str, Any], produced: list[str], fields: dict[str, Any]
) -> list[str]:
    """(c) the run published its skill's expected output, or ended with a justified no-op;
    sets ``fields["outcome"]``."""
    from alt_agi.agent_tier.skill_outputs import is_expected_output, spec_for  # noqa: PLC0415

    intel = await _produced_intelligence(run_id)
    expected = [
        p["intelligence_id"] for p in intel if is_expected_output(skill, p["typed_output_type"], p["typed_output"])
    ]
    expected += await _runnable_experiments(skill, run_id)
    expected += await _pot_changes(skill, run_id)
    expected += await _lab_records(skill, run_id)
    if expected:
        fields["outcome"] = "published"
        fields["runtime"]["expected_records"] = expected
        return []
    if row.get("outcome") == "no_op" and not produced:
        detail = _as_dict(row.get("outcome_detail"))
        np = await no_op_problems(run_id, list(detail.get("evidence_ids") or []))
        if np:
            return ["no-op not justified: " + "; ".join(np)]
        fields["outcome"] = "no_op"
        return []
    if not produced:
        return ["no records carry this producer_run_id (and no justified no-op was reported)"]
    spec = spec_for(skill)
    kinds = (list(spec.kinds) + list(spec.typed)) if spec else []
    return [f"the run published only records that are not its skill's expected output {kinds}: {produced[:10]}"]


async def _grounding_problems(run_id: str, fields: dict[str, Any]) -> list[str]:
    """(d) every produced record passes the evidence-ledger grounding checks again."""
    try:
        from alt_agi.agent_tier.evidence import ledger, run_grounding_problems  # noqa: PLC0415

        grounding = await run_grounding_problems(run_id)
        rows = await ledger().list_for_run(run_id)
        fields["runtime"]["evidence_entries"] = len(rows)
        fields["runtime"]["evidence_digest_only"] = sum(1 for r in rows if not r["payload_kept"])
    except Exception as exc:
        grounding = [f"grounding check failed: {exc}"]
    if not grounding:
        return []
    fields["runtime"]["grounding_problems"] = grounding[:50]
    return [f"{len(grounding)} ungrounded claim/evidence problem(s): {grounding[0]}"]


async def _verify(run_id: str, result: agent_harness.RunResult) -> dict[str, Any]:
    produced = await _repo().produced_records(run_id)
    row = await _repo().get(run_id) or {}
    skill = row.get("skill") or getattr(agent_tier_state().active, "skill", "")
    fields = _result_fields(result, produced)
    if result.status != "completed":
        return fields
    problems = await _gateway_problems(result)
    problems += await _outcome_problems(run_id, skill, row, produced, fields)
    problems += await _grounding_problems(run_id, fields)
    if problems:
        fields["error"] = "unverified: " + "; ".join(problems)
    else:
        fields["verified"] = True
    return fields


async def verify_outcome(run_id: str, skill: str, row: dict[str, Any], runtime: dict[str, Any]) -> dict[str, Any]:
    """Verification of a run the harness started itself (``begin_run`` / ``end_run``):
    the gateway checks (a)/(b) do not apply — the run ended by calling ``end_run`` and the
    harness loaded the reviewed skill from the mounted skills directory (its sha256 is
    recorded at ``begin_run``) — so verified = (c) expected output or justified no-op and
    (d) every produced record grounded."""
    produced = await _repo().produced_records(run_id)
    fields: dict[str, Any] = {
        "status": "completed",
        "runtime": dict(runtime),
        "produced_record_ids": produced,
        "skill_loaded": True,
        "verified": False,
        "outcome": None,
        "error": None,
    }
    problems = await _outcome_problems(run_id, skill, row, produced, fields)
    problems += await _grounding_problems(run_id, fields)
    if problems:
        fields["error"] = "unverified: " + "; ".join(problems)
    else:
        fields["verified"] = True
    return fields
