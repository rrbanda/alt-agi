"""Product discovery signals (spec 0005): the evidence a product proposal starts from, in one place.

* ``report_capability_gap`` — an agent, inside its active run, says "this was asked for and I
  cannot do it": what, why and the run's own evidence ids. Stored in ``agent_capability_gaps``
  (migration 24); a gap report changes nothing else.
* ``signals_report`` — GET /v1/product/signals: over a window, every signal grouped by a stable
  key with counts and record ids:

  ============== ======================================================================
  capability_gaps  gaps reported by agents, keyed by the normalised ``what`` hash
  tool_failures    failed MCP calls that were not an alt-agi REST refusal (tool + class)
  refusals         failed MCP calls alt-agi's REST layer refused (HTTP 4xx), by code
  unverified_runs  finished agent runs (not chat, not eval) that did not verify
  approval_health  chat actions declined or never written (+ the approve rate)
  not_measured     what alt-agi says it does not measure (static, no occurrences)
  data_gaps        records with INSUFFICIENT_DATA, a limitation or ProfileCheck data gaps
  findings         agent findings by kind
  ============== ======================================================================

* ``count`` — one signal's (or one key's) occurrences in a time range: the number a proposal's
  success measure is judged on (services/proposals.py).

Read-only apart from the gap ledger; numbers, not a verdict. A restricted token sees only its
environments' (and public) rows.
"""

from __future__ import annotations

import json
import re
import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from alt_agi.contracts.errors import ValidationFailed
from alt_agi.services.agent_runs import CHAT_SKILL, ActiveRun
from alt_agi.services.habits import NOT_MEASURED
from alt_agi.storage.agent_findings import normalize_statement, statement_hash
from alt_agi.storage.agent_runs import AgentRunRepo
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.evidence_ledger import EvidenceLedgerRepo
from alt_agi.storage.repos import common
from alt_agi.storage.repos.signals import NewGap, SignalsRepo

MAX_GAPS_PER_RUN = 10
MAX_RECORD_IDS = 20
KEY_CHARS = 16  # a capability gap's group key: the first characters of its normalised-text hash
SIGNAL_GROUPS = (
    "capability_gaps",
    "tool_failures",
    "refusals",
    "unverified_runs",
    "approval_health",
    "not_measured",
    "data_gaps",
    "findings",
)
_REFUSAL = re.compile(r"^http4\d\d ")
_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_DECLINED_LABEL = "chat action declined or not written"
_CHAT_FINISHED = frozenset({"completed", "failed", "timeout", "error", "cancelled", "interrupted", "approval_denied"})


class GapRefused(ValidationFailed):
    """A capability-gap report alt-agi does not record (reaches the agent as a tool error)."""

    code = "CAPABILITY_GAP_REFUSED"


@dataclass(frozen=True)
class Occurrence:
    signal: str
    key: str
    label: str
    record_id: str
    at: datetime


def now() -> datetime:
    """The server clock (storage.repos.common.now_utc — tests freeze that one function)."""
    return common.now_utc()


def _repo() -> SignalsRepo:
    return SignalsRepo(get_duck())


def gap_key(what: str) -> str:
    return statement_hash(what)[:KEY_CHARS]


# ── capability gaps ──────────────────────────────────────────────────────────


async def report_capability_gap(
    run: ActiveRun, principal: str | None, what: str, why: str, evidence_ids: list[str]
) -> dict[str, Any]:
    """Record one gap of the caller's active ``run``; the cited ids must be this run's evidence."""
    ids = list(dict.fromkeys(evidence_ids))
    entries = await EvidenceLedgerRepo(get_duck()).get_many(ids)
    unknown = [i for i in ids if i not in entries or entries[i]["run_id"] != run.run_id]
    if unknown:
        raise GapRefused(detail=f"evidence ids {unknown} are not in this run's ledger — cite this run's reads")
    row = await AgentRunRepo(get_duck()).get(run.run_id)
    if row is None:  # fail closed: a gap is only ever tied to a recorded run
        raise GapRefused(detail="this run is not in the run ledger — nothing was stored")
    if row.get("trigger") == "eval":
        # an evaluation replay is not product evidence (and its run row is purged later while gaps stay)
        raise GapRefused(detail="eval runs don't report capability gaps — nothing was stored")
    repo = _repo()
    if await repo.gaps_for_run(run.run_id) >= MAX_GAPS_PER_RUN:
        raise GapRefused(detail=f"this run already reported {MAX_GAPS_PER_RUN} capability gaps")
    digest = statement_hash(what)
    gap = NewGap(
        gap_id=f"gap_{uuid.uuid4().hex[:20]}",
        run_id=run.run_id,
        skill=run.skill,
        environment=getattr(run, "environment", None),
        session_date=run.session_date,
        principal=principal,
        what=what.strip(),
        why=why.strip(),
        what_hash=digest,
        evidence_ids=ids,
        recorded_at=now(),
    )
    await repo.record_gap(gap)
    return {
        "gap_id": gap.gap_id,
        "key": digest[:KEY_CHARS],
        "occurrences": await repo.hash_count(digest),
        "producer_run_id": run.run_id,
    }


# ── occurrences ──────────────────────────────────────────────────────────────


def _norm_key(text: str) -> str:
    return _NUMBER.sub("N", normalize_statement(text))[:300] or "unknown"


def _failure_occurrence(row: tuple) -> Occurrence:
    failure_id, tool, error_class, at = row
    if _REFUSAL.match(error_class or ""):
        return Occurrence("refusals", error_class, error_class, failure_id, at)
    key = f"{tool}: {error_class}"
    return Occurrence("tool_failures", key, key, failure_id, at)


def _run_occurrence(row: tuple) -> Occurrence | None:
    run_id, skill, trigger, status, verified, at = row
    if verified:
        return None
    if skill == CHAT_SKILL or trigger == "chat":
        if status not in _CHAT_FINISHED:
            return None
        return Occurrence("approval_health", "declined_or_not_written", _DECLINED_LABEL, run_id, at)
    return Occurrence("unverified_runs", f"{skill}:{status}", f"{skill} ended {status}, not verified", run_id, at)


def _as_list(value: Any) -> list[Any]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return [value]
    return value if isinstance(value, list) else []


def _data_gap_occurrences(row: tuple) -> list[Occurrence]:
    intelligence_id, status, skill, limitations, profile_gaps, at = row
    labels: dict[str, str] = {}
    if status == "INSUFFICIENT_DATA":
        labels[f"INSUFFICIENT_DATA {skill}"] = f"{skill} published INSUFFICIENT_DATA"
    for text in [*_as_list(limitations), *_as_list(profile_gaps)]:
        labels.setdefault(_norm_key(str(text)), str(text)[:300])
    return [Occurrence("data_gaps", key, label, intelligence_id, at) for key, label in labels.items()]


async def _collect(start: datetime, end: datetime, environments: frozenset[str] | None) -> list[Occurrence]:
    repo = _repo()
    out = [
        Occurrence("capability_gaps", what_hash[:KEY_CHARS], what, gap_id, at)
        for gap_id, what_hash, what, _skill, at in await repo.gap_rows(start, end, environments)
    ]
    out += [_failure_occurrence(r) for r in await repo.failure_rows(start, end, environments)]
    out += [o for r in await repo.run_rows(start, end, environments) if (o := _run_occurrence(r)) is not None]
    for row in await repo.data_gap_rows(start, end, environments):
        out += _data_gap_occurrences(row)
    out += [
        Occurrence("findings", kind, f"{kind} findings", finding_id, at)
        for finding_id, kind, _status, at in await repo.finding_rows(start, end, environments)
    ]
    return out


async def count(signal: str, key: str | None, start: datetime, end: datetime, environment: str) -> int:
    """Occurrences of ``signal`` (only ``key`` when given) in ``[start, end)`` in ``environment``
    (plus public rows, as a reader restricted to it would see them)."""
    rows = await _collect(start, end, frozenset({environment}))
    return sum(1 for o in rows if o.signal == signal and (key is None or o.key == key))


async def existing_record_ids(ids: list[str], environment: str) -> set[str]:
    """The cited ids that name a stored signal record in ``environment`` (or public)."""
    return await _repo().known_record_ids(ids, frozenset({environment}))


# ── the report ───────────────────────────────────────────────────────────────


def _iso(at: Any) -> str:
    return at.isoformat() if isinstance(at, datetime) else str(at)


def _group(occurrences: list[Occurrence]) -> dict[str, Any]:
    by_key: dict[str, list[Occurrence]] = defaultdict(list)
    for o in occurrences:
        by_key[o.key].append(o)
    groups: list[dict[str, Any]] = [
        {
            "key": key,
            "label": items[-1].label,
            "count": len(items),
            "record_ids": [o.record_id for o in items[-MAX_RECORD_IDS:]][::-1],
            "first_seen": _iso(items[0].at),
            "last_seen": _iso(items[-1].at),
        }
        for key, items in by_key.items()
    ]
    groups.sort(key=lambda g: (-g["count"], g["key"]))
    return {"count": len(occurrences), "groups": groups}


def _approval_summary(rows: list[tuple]) -> dict[str, Any]:
    chat = [r for r in rows if r[1] == CHAT_SKILL or r[2] == "chat"]
    finished = [r for r in chat if r[3] in _CHAT_FINISHED]
    approved = sum(1 for r in finished if r[4])
    return {
        "chat_actions": len(chat),
        "verified": approved,
        "declined_or_not_written": len(finished) - approved,
        "approve_rate": f"{approved / len(finished):.2f}" if finished else None,
    }


async def signals_report(window_days: int, environments: frozenset[str] | None) -> dict[str, Any]:
    end = now()
    start = end - timedelta(days=window_days)
    occurrences = await _collect(start, end, environments)
    by_signal: dict[str, list[Occurrence]] = defaultdict(list)
    for o in sorted(occurrences, key=lambda o: o.at):
        by_signal[o.signal].append(o)
    groups: dict[str, Any] = {name: _group(by_signal.get(name, [])) for name in SIGNAL_GROUPS}
    runs = await _repo().run_rows(start, end, environments)
    groups["approval_health"] = {**groups["approval_health"], **_approval_summary(runs)}
    groups["not_measured"] = {
        "count": len(NOT_MEASURED),
        "groups": [
            {"key": _norm_key(t), "label": t, "count": 1, "record_ids": [], "source": "habits"} for t in NOT_MEASURED
        ],
    }
    return {
        "window_days": window_days,
        "since": start.isoformat(),
        "until": end.isoformat(),
        "signals": groups,
        "notice": (
            "Evidence for product proposals: counts and record ids, not a verdict. A proposal's success "
            "measure names one signal (and optionally one group key); lower is better."
        ),
    }
