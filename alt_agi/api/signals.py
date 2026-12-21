"""Product discovery (spec 0005): the signals a proposal starts from and the proposals ledger.

GET  /v1/product/signals?window_days=30          (read)  — gaps, tool failures, refusals, unverified
     runs, approval health, not_measured, data gaps and findings, grouped with counts and record ids
GET  /v1/product/proposals[?status=]              (read)  — PRODUCT_PROPOSAL records with their ledger state
GET  /v1/product/proposals/{proposal_id}          (read)
POST /v1/product/proposals/{proposal_id}/decision (write + owner check) — approve | park | reject + reason
POST /v1/product/proposals/{proposal_id}/release  (write + owner check) — the approved proposal shipped

Owner check: a UI principal (ALT_AGI_COPILOT_PRINCIPALS) or an admin; never an agent principal and
never the proposal's own publisher. A token with an ``environments`` list sees only those (and public)
rows. Nothing here changes code or configuration.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field

from alt_agi.api.auth import require_token
from alt_agi.contracts.errors import ValidationFailed
from alt_agi.services import proposals, signals
from alt_agi.services.principals import Principal

router = APIRouter(prefix="/v1/product", tags=["product"])

ProposalPath = Annotated[str, Field(pattern=r"^[A-Za-z0-9._:-]{1,200}$")]


class ProposalDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: proposals.Decision
    reason: str = Field(min_length=1, max_length=2000, description="Why — kept with the proposal")


class ProposalRelease(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reference: str = Field(min_length=1, max_length=300, description="What shipped it: PR URL, commit or version")


@router.get("/signals")
async def get_product_signals(
    window_days: int = Query(30, ge=1, le=365), _principal: Principal = Depends(require_token)
) -> dict:
    """Product discovery signals over the window, each grouped by a stable key with counts and record ids.
    Evidence for proposals, not a verdict."""
    environments = _principal.environments if isinstance(_principal, Principal) else None
    return await signals.signals_report(window_days, environments)


@router.get("/proposals")
async def list_product_proposals(
    status: str | None = Query(None, description=f"One of {', '.join(proposals.STATUSES)}"),
    limit: int = Query(50, ge=1, le=200),
    _principal: Principal = Depends(require_token),
) -> dict:
    """Product proposals, newest first, with grounding, duplicates, the owner's decision and the outcome."""
    if status is not None and status not in proposals.STATUSES:
        raise ValidationFailed(detail=f"status must be one of {list(proposals.STATUSES)}")
    items = await proposals.list_proposals(_principal, status, limit)
    return {"proposals": items, "count": len(items)}


@router.get("/proposals/{proposal_id}")
async def get_product_proposal(proposal_id: ProposalPath, _principal: Principal = Depends(require_token)) -> dict:
    """One product proposal with its ledger state."""
    return await proposals.get_proposal(proposal_id, _principal)


@router.post("/proposals/{proposal_id}/decision")
async def decide_product_proposal(
    proposal_id: ProposalPath, body: ProposalDecision, _principal: Principal = Depends(require_token)
) -> dict:
    """The owner's decision on an OPEN or PARKED proposal: approve, park or reject, with a reason."""
    return await proposals.decide(proposal_id, body.decision, body.reason, _principal)


@router.post("/proposals/{proposal_id}/release")
async def release_product_proposal(
    proposal_id: ProposalPath, body: ProposalRelease, _principal: Principal = Depends(require_token)
) -> dict:
    """Mark an APPROVED proposal released; its outcome verdict follows once the measure's window has passed."""
    return await proposals.release(proposal_id, body.reference, _principal)
