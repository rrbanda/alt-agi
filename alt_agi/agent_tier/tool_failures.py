"""Tool-failure ledger: every failed MCP tool call of an active agent run, recorded.

Learning belongs to the agent harness (agentic-first): Hermes' own memory, background review
and agent-authored skills turn mistakes into lessons, per profile. alt-agi only observes its
own tools — this ledger (``agent_tool_failures``) is telemetry: the failure count per run in
GET /v1/agent/value, the ``altagi_agent_tool_failures_total{tool}`` metric, and a
``[failure_id: tf_…]`` prefix on the error text the agent sees (so it and its operators can
refer to a failure). ``error_class`` is the message with ids, quoted values, numbers and
record ids in paths removed, so the same mistake with different inputs has one signature.
Failure ids are not evidence: they are never citable in records.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import Any

from alt_agi import observability as obs
from alt_agi.config import settings
from alt_agi.services.agent_runs import ActiveRun
from alt_agi.storage.agent_learning import AgentLearningRepo, NewFailure
from alt_agi.storage.duckdb_database import get_duck

logger = logging.getLogger(__name__)

MAX_FAILURES_PER_RUN = 200
MAX_MESSAGE_CHARS = 1000

# Metric label values (bounded cardinality: an unknown tool name is counted as "other").
_KNOWN_TOOL_LABELS = frozenset(
    {
        "get_lab_knowledge",
        "list_lab_ideas",
        "get_lab_idea",
        "list_lab_pending_reports",
        "lab_save_idea",
        "lab_refine_idea",
        "lab_publish_research",
        "lab_submit_spec",
        "lab_report",
        "get_session_summary",
        "list_intelligence",
        "get_intelligence",
        "list_snapshots",
        "get_snapshot",
        "get_performance",
        "get_execution_analytics",
        "get_portfolio_analytics",
        "list_experiments",
        "get_experiment",
        "get_experiment_catalog",
        "get_experiment_proof",
        "get_market_data",
        "calc",
        "get_intelligence_gate_value",
        "get_lever_registry",
        "get_ops_status",
        "get_briefing",
        "get_role_scorecards",
        "get_product_signals",
        "list_product_proposals",
        "get_profile",
        "get_strategy",
        "get_my_pots",
        "get_approach_menu",
        "check_decision",
        "get_pot_reviews",
        "get_habits",
        "list_my_changes",
        "get_person_overview",
        "record_note",
        "confirm_rules",
        "create_pot",
        "change_profile",
        "change_holdings",
        "change_idea",
        "record_decision",
        "undo_change",
        "publish_advisory_analysis",
        "publish_session_debrief",
        "publish_execution_analysis",
        "create_experiment",
        "publish_experiment_result",
        "report_no_op",
        "report_capability_gap",
        "begin_run",
        "end_run",
    }
)

_PREFIX = re.compile(r"^\s*Error executing tool [\w.-]+:\s*")
_HTTP = re.compile(r"^alt-agi (GET|POST|PUT|DELETE) (\S+) → HTTP (\d{3}):\s*(.*)$", re.DOTALL)
_PYD_TYPE = re.compile(r"\[type=([a-z_]+)")
_IDS = re.compile(r"\b(?:ev|tf|agr|les|cop|exp|fnd)[_-][A-Za-z0-9_-]+")
_QUOTED = re.compile(r"'[^']*'|\"[^\"]*\"")
_BRACKETS = re.compile(r"\[[^\]]*\]")
_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_DIGIT = re.compile(r"\d")
_SPACE = re.compile(r"\s+")
_ERROR_CLASS_MAX = 200

# REST collections whose next path segment is a record id, and the fixed route words that
# can follow them instead (alt-agi's routes; anything else after a collection is an id).
_ID_COLLECTIONS = frozenset(
    {"intelligence", "snapshots", "experiments", "runs", "findings", "lessons", "requests", "skills", "quarantine"}
)
_ROUTE_WORDS = frozenset(
    {
        "history",
        "export",
        "generating",
        "skill-coverage",
        "catalog",
        "claim",
        "promotions",
        "reversals",
        "escalations",
        "tasks",
        "log",
        "snapshots",
    }
)


def _repo() -> AgentLearningRepo:
    return AgentLearningRepo(get_duck())


def _values_out(text: str) -> str:
    """A message with ids, quoted values, bracketed lists and numbers removed."""
    text = _IDS.sub("<id>", text)
    text = _QUOTED.sub("<v>", text)
    text = _BRACKETS.sub("[]", text)
    text = _NUMBER.sub("N", text)
    return _SPACE.sub(" ", text).strip()


def _pydantic_class(text: str) -> str | None:
    """``validation: <loc>: <type>; ...`` for a pydantic validation error message."""
    if "validation error" not in text:
        return None
    parts: list[str] = []
    lines = text.splitlines()
    for i, line in enumerate(lines):
        m = _PYD_TYPE.search(line)
        if not m:
            continue
        loc = lines[i - 1].strip() if i > 0 else "?"
        parts.append(f"{_NUMBER.sub('N', loc)}: {m.group(1)}")
    return "validation: " + "; ".join(sorted(set(parts))) if parts else None


def _path_template(path: str) -> str:
    """``/v1/intelligence/abc-123/x`` → ``/v1/intelligence/{id}/x`` (query string dropped)."""
    segments = path.split("?", 1)[0].split("/")
    out: list[str] = []
    for i, seg in enumerate(segments):
        prev = segments[i - 1] if i else ""
        is_id = (prev in _ID_COLLECTIONS and seg not in _ROUTE_WORDS and seg) or (
            i > 1 and (_DIGIT.search(seg) or "_" in seg)
        )
        out.append("{id}" if is_id else seg)
    return "/".join(out)


def _http_class(method: str, path: str, status: str, body: str) -> str:
    reasons: list[str] = []
    try:
        detail = json.loads(body)
    except ValueError:
        detail = body
    if isinstance(detail, dict):
        code = detail.get("code") or detail.get("error_code")
        errors = detail.get("errors")
        if isinstance(code, str) and code:
            reasons.append(code)
        if isinstance(errors, list):
            reasons.extend(_values_out(str(e)) for e in errors[:3])
        elif not reasons:
            reasons.append(_values_out(str(detail.get("detail") or detail.get("message") or detail)))
    else:
        reasons.append(_values_out(str(detail)))
    return f"http{status} {method} {_path_template(path)}: " + "; ".join(sorted(set(reasons)))


def error_class(message: str) -> str:
    """Normalised failure signature: no values, ids, numbers or quoted text."""
    text = _PREFIX.sub("", str(message or ""))
    if m := _HTTP.match(text.strip()):
        out = _http_class(m.group(1), m.group(2), m.group(3), m.group(4))
    elif cls := _pydantic_class(text):
        out = cls
    else:
        out = _values_out(text.splitlines()[0] if text.strip() else "unknown error")
    return out[:_ERROR_CLASS_MAX] or "unknown error"


def args_digest(arguments: Any) -> str:
    canon = json.dumps(arguments, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canon.encode()).hexdigest()


async def record_tool_failure(run: ActiveRun, tool: str, message: str, arguments: Any) -> str | None:
    """Record one failed tool call of ``run``; returns its ``tf_`` id (None when not recorded:
    the per-run cap, or a storage error — recording must never break the tool call)."""
    failure = NewFailure(
        run_id=run.run_id,
        skill=run.skill,
        environment=getattr(run, "environment", None),
        tool=tool,
        error_class=error_class(message),
        message=str(message)[:MAX_MESSAGE_CHARS],
        args_sha256=args_digest(arguments),
    )
    try:
        repo = _repo()
        if len(await repo.failures_for_run(run.run_id)) >= MAX_FAILURES_PER_RUN:
            return None
        failure_id = await repo.record_failure(failure)
    except Exception as exc:  # noqa: BLE001 — telemetry, never a gate: the tool error must still reach the agent
        logger.warning("tool failures: could not record a %s failure of %s: %s", tool, run.run_id, exc)
        return None
    obs.AGENT_TOOL_FAILURES.labels(tool=tool if tool in _KNOWN_TOOL_LABELS else "other").inc()
    return failure_id


async def failure_summary(since: Any, environments: frozenset[str] | None) -> dict[str, Any]:
    """The ``tool_failures`` block of GET /v1/agent/value (informational)."""
    counts = await _repo().failure_counts(since, environments)
    return {**counts, "learning": "hermes-memory" if settings.AGENT_MEMORY_ENABLED else "off"}
