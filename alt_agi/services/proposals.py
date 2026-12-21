"""Product proposals ledger (spec 0005): a proposal is a PRODUCT_PROPOSAL AdvisoryAnalysis (the
record, grounded like every advisory record); this ledger adds what happens to it. Proposals
are records and cards: nothing here changes code or config.

* **Grounding.** Every ``signal_record_ids`` entry must name a stored signal record (gap, tool
  failure, run, finding or intelligence id), and the success measure's signal must have
  occurred in the ``window_days`` before the proposal (its baseline > 0). Otherwise the
  proposal is ``UNGROUNDED`` and cannot be decided.
* **Deduplication** by a normalised hash of (signal, key, title). A repeat of a live idea is a
  ``DUPLICATE`` (the original's ``occurrences`` goes up). A repeat of a **rejected** idea is a
  ``DUPLICATE`` carrying ``previously_rejected`` (reason, who, when) — unless it cites signal
  records the rejected one did not, then it is ``OPEN`` again with the earlier rejection attached.
* **Decision.** The owner approves, parks or rejects with a reason
  (``POST /v1/product/proposals/{id}/decision``): a UI principal (``COPILOT_PRINCIPALS``) or an
  admin — never an agent principal, never the principal that published the proposal.
* **Outcome.** An approved proposal is marked released (``…/release`` with the PR / version
  reference). Once ``window_days`` have passed since the release, the server compares the
  measure's count in the window after the release with the same span before it: ``IMPROVED``
  when it fell, else ``NO_EFFECT`` (stored once, never recomputed). Until then ``PENDING``.

The ledger is filled lazily: every read or decision first records PRODUCT_PROPOSAL records not
yet in it, oldest first (so "first" and "duplicate" are decided in recorded order).
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta
from typing import Any, Literal

from alt_agi.config import settings
from alt_agi.contracts.errors import Conflict, Forbidden, NotFound
from alt_agi.services import signals
from alt_agi.services.principals import Principal, environment_forbidden
from alt_agi.services.provenance import is_agent_principal
from alt_agi.storage.agent_findings import normalize_statement
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.repos.signals import SignalsRepo

Decision = Literal["approve", "park", "reject"]
STATUSES = ("OPEN", "DUPLICATE", "UNGROUNDED", "APPROVED", "PARKED", "REJECTED", "RELEASED")
_DECIDED = {"approve": "APPROVED", "park": "PARKED", "reject": "REJECTED"}
_DECIDABLE = frozenset({"OPEN", "PARKED"})


def _repo() -> SignalsRepo:
    return SignalsRepo(get_duck())


def proposal_hash(signal: str, key: str | None, title: str) -> str:
    return hashlib.sha256(f"{signal}|{key or ''}|{normalize_statement(title)}".encode()).hexdigest()


def _dt(value: Any) -> datetime:
    return value if isinstance(value, datetime) else datetime.fromisoformat(str(value))


# ── sync (records → ledger) ──────────────────────────────────────────────────


async def _grounding(proposal: dict[str, Any], proposed_at: datetime) -> tuple[list[str], int]:
    """(problems, baseline count) of one proposal's citations and success measure."""
    measure = proposal["success_measure"]
    ids = list(proposal.get("signal_record_ids") or [])
    problems: list[str] = []
    missing = sorted(set(ids) - await signals.existing_record_ids(ids))
    if missing:
        problems.append(f"signal_record_ids {missing} name no stored signal record")
    window = timedelta(days=int(measure.get("window_days") or 14))
    baseline = await signals.count(measure["signal"], measure.get("key"), proposed_at - window, proposed_at)
    if baseline == 0:
        problems.append(
            f"the success measure ({measure['signal']} {measure.get('key') or '(all)'}) has no occurrences in "
            f"the {window.days} days before the proposal — nothing to improve"
        )
    return problems, baseline


async def _dedupe(row: dict[str, Any]) -> None:
    """Set status / duplicate_of / previously_rejected for a grounded proposal (mutates ``row``)."""
    repo = _repo()
    current = await repo.latest_with_hash(row["proposal_hash"])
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
    await repo.update_proposal(current["proposal_id"], occurrences=int(current["occurrences"]) + 1)


async def _ledger_row(record: tuple) -> dict[str, Any]:
    intelligence_id, typed_output, environment, producer_run_id, produced_by, recorded_at = record
    output = json.loads(typed_output) if isinstance(typed_output, str) else typed_output
    proposal = output["product_proposal"]
    measure = proposal["success_measure"]
    proposed_at = _dt(recorded_at)
    problems, baseline = await _grounding(proposal, proposed_at)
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


async def sync() -> int:
    """Record PRODUCT_PROPOSAL records not yet in the ledger; returns how many were added."""
    repo = _repo()
    added = 0
    for record in await repo.unsynced_proposals():
        await repo.insert_proposal(await _ledger_row(record))
        added += 1
    return added


# ── outcome verdicts ─────────────────────────────────────────────────────────


async def _outcome(row: dict[str, Any]) -> dict[str, Any] | None:
    """The stored verdict, or a fresh one once the window after the release has closed."""
    if row["status"] != "RELEASED" or row.get("released_at") is None:
        return row.get("outcome")
    if (row.get("outcome") or {}).get("verdict") in ("IMPROVED", "NO_EFFECT"):
        return row["outcome"]
    released = _dt(row["released_at"])
    window = timedelta(days=int(row["window_days"]))
    if signals.now() < released + window:
        return {"verdict": "PENDING", "evaluable_at": (released + window).isoformat()}
    before = await signals.count(row["signal"], row["signal_key"], released - window, released)
    after = await signals.count(row["signal"], row["signal_key"], released, released + window)
    outcome = {
        "verdict": "IMPROVED" if after < before else "NO_EFFECT",
        "before": before,
        "after": after,
        "before_window": [(released - window).isoformat(), released.isoformat()],
        "after_window": [released.isoformat(), (released + window).isoformat()],
        "evaluated_at": signals.now().isoformat(),
        "rule": "IMPROVED when the count in the window after the release is below the window before it",
    }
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
    await _repo().update_proposal(
        proposal_id, status="RELEASED", release_ref=reference.strip(), released_by=name, released_at=signals.now()
    )
    return await get_proposal(proposal_id, principal)
