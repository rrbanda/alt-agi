"""Pot-change tools — chat only: a person changes one of their own pots as a diff card.

Every argument set is the card: ``old`` (what is stored now — the server refuses anything else) →
``new``. Explicit-tier tools (change_profile, change_holdings, change_idea) sit on Hermes' untrusted
chat write server, so the person approves the card in the thread before it runs; the implicit-tier
tools (record_decision, undo_change) on the trusted journal server, undoable for 24 h. Each needs the
chat principal's active chat-action run begun with subject = the pot's strategy_id.
"""

from __future__ import annotations

from mcp.server.mcpserver import Context
from pydantic import BaseModel, Field

from alt_agi.agent_tier.scope import writable_run
from alt_agi.contracts.pot_change import (
    ConfirmRules,
    ChangeCard,
    DecisionEntry,
    HoldingsChange,
    IdeaChange,
    NoteEntry,
    PotCreate,
    ProfileChange,
)
from alt_agi.mcp_server.core import _call, _refusals_as_tool_errors, mcp

_CARD = (
    " `change` is the diff card the person approves: each `old` must be exactly what is stored now (read "
    "it first: get_my_pots, get_profile, list_snapshots) — a stale old is refused with the current value; "
    "`source_message` quotes the person's own words. Needs this chat's chat-action run begun with subject = the "
    "pot's strategy_id."
)


async def _post(ctx: Context, tool: str, kind: str, body: BaseModel) -> ChangeCard:
    writable_run(tool)
    data = await _call(
        ctx, "POST", f"/v1/persons/me/changes/{kind}", body=body.model_dump(mode="json", exclude_none=True)
    )
    return ChangeCard.model_validate(data)


@mcp.tool(
    description=(
        "End of onboarding: create the person's new advisory pot from the approach they picked on the menu "
        "(get_approach_menu), its label, their if-then rules and their plan (purpose, loss scenario, drawdown "
        "plan) in their own words (explicit tier: the person approves the card). Every number in a rule must "
        "appear in source_message — ask them for it, never pick a threshold. Needs this chat's chat-action run."
    )
)
@_refusals_as_tool_errors
async def create_pot(ctx: Context, pot: PotCreate) -> ChangeCard:
    return await _post(ctx, "create_pot", "pot", pot)


@mcp.tool(description="Change the rules, label or plan of an advisory pot the person owns (explicit tier)." + _CARD)
@_refusals_as_tool_errors
async def change_profile(ctx: Context, change: ProfileChange) -> ChangeCard:
    return await _post(ctx, "change_profile", "profile", change)


@mcp.tool(
    description="Change positions or cash, or add fills the person reports, in their pot's book (explicit tier)."
    + _CARD
)
@_refusals_as_tool_errors
async def change_holdings(ctx: Context, change: HoldingsChange) -> ChangeCard:
    return await _post(ctx, "change_holdings", "holdings", change)


@mcp.tool(
    description="Write, replace or close (status closed) the person's idea for one symbol (explicit tier)." + _CARD
)
@_refusals_as_tool_errors
async def change_idea(ctx: Context, change: IdeaChange) -> ChangeCard:
    return await _post(ctx, "change_idea", "idea", change)


@mcp.tool(
    description=(
        "Journal what the person did or declined (implicit tier: no approval prompt; undo_change within "
        "24 h). Never an order. Needs this chat's chat-action run begun with subject = the pot's strategy_id."
    )
)
@_refusals_as_tool_errors
async def record_decision(ctx: Context, entry: DecisionEntry) -> ChangeCard:
    return await _post(ctx, "record_decision", "decision", entry)


@mcp.tool(
    description=(
        "Keep a note in the person's own words on one of their pots, optionally tagged and tied to a symbol "
        "(implicit tier: no approval prompt; undo_change within 24 h). Their words, not your analysis — your "
        "own observations are a CHAT_NOTE. Needs this chat's chat-action run begun with subject = the pot."
    )
)
@_refusals_as_tool_errors
async def record_note(ctx: Context, note: NoteEntry) -> ChangeCard:
    return await _post(ctx, "record_note", "note", note)


@mcp.tool(
    description=(
        "The person says their pot's rules still hold as written (the weekly heartbeat asks once they are "
        "a quarter old): today becomes rules_confirmed_on (implicit tier). Quote their words in "
        "source_message. If they want a change instead, use change_profile."
    )
)
@_refusals_as_tool_errors
async def confirm_rules(ctx: Context, confirm: ConfirmRules) -> ChangeCard:
    return await _post(ctx, "confirm_rules", "confirm", confirm)


class _Undo(BaseModel):
    change_id: str


@mcp.tool(
    description=(
        "Undo a journal entry — a decision or a note (change_id from its card) — within 24 h; explicit "
        "changes are not undone."
    )
)
@_refusals_as_tool_errors
async def undo_change(ctx: Context, change_id: str = Field(pattern=r"^chg_[0-9a-f]{8,40}$")) -> ChangeCard:
    return await _post(ctx, "undo_change", "undo", _Undo(change_id=change_id))
