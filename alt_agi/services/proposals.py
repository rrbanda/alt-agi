"""Product proposals ledger (spec 0005): a proposal is a PRODUCT_PROPOSAL AdvisoryAnalysis (the
record, grounded like every advisory record); this ledger adds what happens to it. Proposals
are records and cards: nothing here changes code or config.

* **Grounding.** Every ``signal_record_ids`` entry must name a stored signal record (gap, tool
  failure, run, finding or intelligence id), and the success measure's signal must have
  occurred in the ``window_days`` before the proposal (its baseline > 0). Otherwise the
  proposal is ``UNGROUNDED`` and cannot be decided.
* **Deduplication** by a normalised hash of (signal, key, title), within the proposal's
  environment only (nothing links across environments, so no id or reason leaks to a restricted
  reader). A repeat of a live idea is a ``DUPLICATE`` (the original's ``occurrences`` = 1 + its
  stored duplicates, idempotent). The sync runs under one lock. A repeat of a **rejected** idea is a
  ``DUPLICATE`` carrying ``previously_rejected`` (reason, who, when) — unless it cites signal
  records the rejected one did not, then it is ``OPEN`` again with the earlier rejection attached.
* **Decision.** The owner approves, parks or rejects with a reason
  (``POST /v1/product/proposals/{id}/decision``): a UI principal (``COPILOT_PRINCIPALS``) or an
  admin — never an agent principal, never the principal that published the proposal.
* **Outcome.** An approved proposal is marked released (``…/release`` with the PR / version
  reference); the measure's count over the ``window_days`` before the release is frozen then
  (``PENDING``). Once the same span after the release has closed, its count is taken once:
  ``IMPROVED`` when it is below the frozen count, else ``NO_EFFECT``. All counts are in the
  proposal's environment. Read later than the signal's retention after the release (rows of the
  after window may be purged) it is ``INCONCLUSIVE`` instead of a silent undercount; the
  product-discovery skill's weekly read keeps verdicts timely (windows are ≤ 45 days).

The ledger is filled lazily: every read or decision first records PRODUCT_PROPOSAL records not
yet in it, oldest first (so "first" and "duplicate" are decided in recorded order).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal

from alt_agi.config import settings
from alt_agi.runtime import get_runtime
from alt_agi.contracts.advisory import PROPOSAL_VERDICTS
from alt_agi.contracts.errors import Conflict, Forbidden, NotFound
from alt_agi.contracts.advisory import PRODUCT_SIGNALS
from alt_agi.services import signals
from alt_agi.services.principals import Principal, environment_forbidden
from alt_agi.services.provenance import is_agent_principal
from alt_agi.storage.agent_findings import normalize_statement
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.repos.signals import SignalsRepo

Decision = Literal["approve", "park", "reject"]
# Signals agents produce themselves: a proposal can't prove its value by moving one (spec 0021). They stay
# valid as cited evidence (signal_record_ids), never as the success measure.
AGENT_WRITTEN_SIGNALS = frozenset({"capability_gaps", "findings", "unverified_runs"})
STATUSES = ("OPEN", "DUPLICATE", "UNGROUNDED", "APPROVED", "PARKED", "REJECTED", "RELEASED")
_DECIDED = {"approve": "APPROVED", "park": "PARKED", "reject": "REJECTED"}
_DECIDABLE = frozenset({"OPEN", "PARKED"})
PENDING, IMPROVED, NO_EFFECT, INCONCLUSIVE = PROPOSAL_VERDICTS


def _repo() -> SignalsRepo:
    return SignalsRepo(get_duck())


def proposal_hash(signal: str, key: str | None, title: str) -> str:
    return hashlib.sha256(f"{signal}|{key or ''}|{normalize_statement(title)}".encode()).hexdigest()


def _dt(value: Any) -> datetime:
    return value if isinstance(value, datetime) else datetime.fromisoformat(str(value))


# ── sync (records → ledger) ──────────────────────────────────────────────────


async def _grounding(proposal: dict[str, Any], proposed_at: datetime, environment: str) -> tuple[list[str], int]:
    """(problems, baseline count in the proposal's environment) of its citations and success measure."""
    measure = proposal["success_measure"]
    ids = list(proposal.get("signal_record_ids") or [])
    problems: list[str] = []
    missing = sorted(set(ids) - await signals.existing_record_ids(ids, environment))
    if missing:
        problems.append(f"signal_record_ids {missing} name no stored signal record in {environment!r} or public")
    if measure["signal"] in AGENT_WRITTEN_SIGNALS:
        problems.append(
            f"the success measure {measure['signal']!r} is written by agents themselves; measure the change with a "
            f"signal no agent writes ({', '.join(s for s in PRODUCT_SIGNALS if s not in AGENT_WRITTEN_SIGNALS)}) "
            "(spec 0021)"
        )
    window = timedelta(days=int(measure.get("window_days") or 14))
    baseline = await signals.count(
        measure["signal"], measure.get("key"), proposed_at - window, proposed_at, environment
    )
    if baseline == 0:
        problems.append(
            f"the success measure ({measure['signal']} {measure.get('key') or '(all)'}) has no occurrences in "
            f"the {window.days} days before the proposal — nothing to improve"
        )
    return problems, baseline


async def _dedupe(row: dict[str, Any]) -> None:
    """Set status / duplicate_of / previously_rejected for a grounded proposal (mutates ``row``)."""
    repo = _repo()
    current = await repo.latest_with_hash(row["proposal_hash"], row["environment"])
    if current is None:
        row["status"] = "OPEN"
        return
    if current["status"] == "REJECTED":
        row["previously_rejected"] = {
            "proposal_id": current["proposal_id"],
            "reason": current["decision_reason"],
            "decided_by": current["decided_by"],
            "decided_at": current["decided_at"],
        }
        if set(row["signal_record_ids"]) - set(current["signal_record_ids"] or []):
            row["status"] = "OPEN"  # new evidence since the rejection: the owner sees both
            return
    row["status"] = "DUPLICATE"
    row["duplicate_of"] = current["proposal_id"]


async def _recount(proposal_id: str) -> None:
    """occurrences = 1 + the stored duplicates of it — idempotent, so a replayed sync cannot double-count."""
    repo = _repo()
    await repo.update_proposal(proposal_id, occurrences=1 + await repo.duplicate_count(proposal_id))


async def _ledger_row(record: tuple) -> dict[str, Any]:
    intelligence_id, typed_output, environment, producer_run_id, produced_by, recorded_at = record
    output = json.loads(typed_output) if isinstance(typed_output, str) else typed_output
    proposal = output["product_proposal"]
    measure = proposal["success_measure"]
    proposed_at = _dt(recorded_at)
    problems, baseline = await _grounding(proposal, proposed_at, environment)
    row: dict[str, Any] = {
        "proposal_id": intelligence_id,
        "title": proposal["title"],
        "proposal_hash": proposal_hash(measure["signal"], measure.get("key"), proposal["title"]),
        "environment": environment,
        "producer_run_id": producer_run_id,
        "produced_by": produced_by,
        "signal": measure["signal"],
        "signal_key": measure.get("key"),
        "window_days": int(measure.get("window_days") or 14),
        "signal_record_ids": list(proposal["signal_record_ids"]),
        "baseline": baseline,
        "problems": problems,
        "occurrences": 1,
        "proposed_at": proposed_at,
        "recorded_at": signals.now(),
    }
    if problems:
        row["status"] = "UNGROUNDED"
    else:
        await _dedupe(row)
    return row


@dataclass
class ProposalSyncState:
    """Serialises the lazy ledger sync: concurrent reads must not record (or count) a proposal twice."""

    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


def _sync_state() -> ProposalSyncState:
    return get_runtime().slot(ProposalSyncState)


async def sync() -> int:
    """Record PRODUCT_PROPOSAL records not yet in the ledger; returns how many were added."""
    repo = _repo()
    added = 0
    async with _sync_state().lock:
        for record in await repo.unsynced_proposals():
            row = await _ledger_row(record)
            await repo.insert_proposal(row)
            if row.get("duplicate_of"):
                await _recount(row["duplicate_of"])
            added += 1
    return added


# ── outcome verdicts ─────────────────────────────────────────────────────────


def retention_days(signal: str) -> int | None:
    """How long the signal's source rows survive the scheduled purge (None = never purged)."""
    if signal in ("capability_gaps", "findings"):
        return None
    days = settings.INTEL_RETENTION_DAYS if signal == "data_gaps" else settings.AGENT_AUDIT_RETENTION_DAYS
    return int(days) or None


async def _frozen_before(row: dict[str, Any], released: datetime) -> dict[str, Any]:
    """The PENDING outcome stored at release: the count of the window before it, frozen."""
    window = timedelta(days=int(row["window_days"]))
    before = await signals.count(row["signal"], row["signal_key"], released - window, released, row["environment"])
    return {
        "verdict": PENDING,
        "before": before,
        "before_window": [(released - window).isoformat(), released.isoformat()],
        "after_window": [released.isoformat(), (released + window).isoformat()],
        "evaluable_at": (released + window).isoformat(),
    }


async def _outcome(row: dict[str, Any]) -> dict[str, Any] | None:
    """The stored verdict, or the final one once the window after the release has closed. The
    before count was frozen at release; the after count is taken once. Read later than the signal's
    retention after the release, rows of the after window may be purged: INCONCLUSIVE, never a
    silent undercount."""
    stored = row.get("outcome")
    if row["status"] != "RELEASED" or row.get("released_at") is None or not stored:
        return stored
    if stored.get("verdict") != PENDING:
        return stored
    released = _dt(row["released_at"])
    window = timedelta(days=int(row["window_days"]))
    now = signals.now()
    if now < released + window:
        return stored
    retention = retention_days(row["signal"])
    outcome: dict[str, Any] = {**stored, "evaluated_at": now.isoformat()}
    outcome.pop("evaluable_at", None)
    if retention is not None and now - released > timedelta(days=retention):
        outcome.update(
            verdict=INCONCLUSIVE,
            after=None,
            reason=(
                f"read {(now - released).days} days after the release: rows older than the {retention}-day "
                "retention may already be purged from the after window"
            ),
        )
    else:
        after = await signals.count(row["signal"], row["signal_key"], released, released + window, row["environment"])
        outcome.update(
            verdict=IMPROVED if after < stored["before"] else NO_EFFECT,
            after=after,
            rule="IMPROVED when the count in the window after the release is below the window before it",
        )
    await _repo().update_proposal(row["proposal_id"], outcome=outcome)
    return outcome


async def _view(row: dict[str, Any]) -> dict[str, Any]:
    return {
        **row,
        "success_measure": {"signal": row["signal"], "key": row["signal_key"], "window_days": row["window_days"]},
        "outcome": await _outcome(row),
    }


# ── reads ────────────────────────────────────────────────────────────────────


def _environments(principal: Any) -> frozenset[str] | None:
    return principal.environments if isinstance(principal, Principal) else None


async def list_proposals(principal: Any, status: str | None, limit: int) -> list[dict[str, Any]]:
    await sync()
    rows = await _repo().list_proposals(status=status, environments=_environments(principal), limit=limit)
    return [await _view(r) for r in rows]


async def _visible(proposal_id: str, principal: Any) -> dict[str, Any]:
    await sync()
    row = await _repo().get_proposal(proposal_id)
    if row is None:
        raise NotFound(detail=f"no product proposal {proposal_id!r}")
    allowed = _environments(principal)
    if allowed is not None and row["environment"] != "public" and row["environment"] not in allowed:
        raise environment_forbidden(principal, f"proposal in environment {row['environment']!r} is not allowed")
    return row


async def get_proposal(proposal_id: str, principal: Any) -> dict[str, Any]:
    return await _view(await _visible(proposal_id, principal))


# ── the owner's decision and the release ────────────────────────────────────


def require_owner(principal: Any, row: dict[str, Any]) -> str:
    """A UI principal or an admin; never an agent principal, never the proposal's own publisher."""
    name = getattr(principal, "name", None)
    if principal is None or is_agent_principal(name):
        raise Forbidden(detail={"error": "PROPOSAL_DECISION_FORBIDDEN", "message": "agents never decide proposals"})
    if not (principal.has("admin") or name in settings.copilot_principals):
        raise Forbidden(
            detail={
                "error": "PROPOSAL_DECISION_FORBIDDEN",
                "message": "proposals are decided by a UI principal (ALT_AGI_COPILOT_PRINCIPALS) or an admin",
            }
        )
    if name and name == row.get("produced_by"):
        raise Forbidden(detail={"error": "PROPOSAL_DECISION_FORBIDDEN", "message": "not your own proposal"})
    return str(name)


async def decide(proposal_id: str, decision: Decision, reason: str, principal: Any) -> dict[str, Any]:
    row = await _visible(proposal_id, principal)
    name = require_owner(principal, row)
    if row["status"] not in _DECIDABLE:
        raise Conflict(detail=f"proposal {proposal_id} is {row['status']}: only OPEN or PARKED proposals are decided")
    await _repo().update_proposal(
        proposal_id,
        status=_DECIDED[decision],
        decision=decision,
        decision_reason=reason.strip(),
        decided_by=name,
        decided_at=signals.now(),
    )
    return await get_proposal(proposal_id, principal)


async def release(proposal_id: str, reference: str, principal: Any) -> dict[str, Any]:
    row = await _visible(proposal_id, principal)
    name = require_owner(principal, row)
    if row["status"] != "APPROVED":
        raise Conflict(detail=f"proposal {proposal_id} is {row['status']}: only an APPROVED proposal is released")
    released = signals.now()
    await _repo().update_proposal(
        proposal_id,
        status="RELEASED",
        release_ref=reference.strip(),
        released_by=name,
        released_at=released,
        outcome=await _frozen_before(row, released),
    )
    return await get_proposal(proposal_id, principal)
