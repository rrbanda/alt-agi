"""Read tools: every result is recorded in the caller's active run evidence ledger and
returned with its server-minted ``evidence_id`` — the only ids publish tools accept.
Payloads are trimmed per agent_tier/read_views.py (token cost)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from alt_agi.agent_tier.read_evidence import ReadEvidence, query_ref
from alt_agi.agent_tier.read_queries import (
    IntelligenceListRequest,
    SnapshotListRequest,
)
from alt_agi.agent_tier.read_views import (
    item_ids,
    summarize_intelligence,
    summarize_items,
    summarize_session,
    summarize_snapshot,
)
from alt_agi.agent_tier.refs import InputRef, RefError, as_numbers, given_flags
from alt_agi.contracts.decision_check import ConsideredAction
from alt_agi.mcp_server.core import _call, _compact_result, _record, _resolve, mcp
from alt_agi.mcp_server.models import DATE, REF_HELP, STRATEGY, SnapshotTypeName


@mcp.tool(description="Session overview for one date: which skills produced records, their status and summaries.")
@_compact_result
async def get_session_summary(
    ctx: Context,
    session_date: DATE,
    strategy_id: STRATEGY = "ALT-ORB-01",
    environment: Literal["paper", "live"] = "paper",
) -> dict[str, Any]:
    params = {
        "session_date": session_date,
        "strategy_id": strategy_id,
        "environment": environment,
        "include_evidence": "false",
        "include_metrics": "false",
    }
    data = summarize_session(await _call(ctx, "GET", "/v1/session/history", params=params))
    return await _record(
        ctx,
        data,
        ReadEvidence(
            "get_session_summary",
            params,
            source="alt-agi:session-history",
            source_reference=query_ref("session-history", params),
        ),
    )


@mcp.tool(
    description=(
        "List intelligence records (deterministic decision records and advisory analyses). Returns "
        "summaries (id, type, status, as_of, summary, key typed fields) — call get_intelligence(id) for a "
        "full record, or include_full=true (costly). known_at (ISO timestamp) asks for what was known at "
        "that time where the server supports bitemporal reads. include_superseded=true also returns records "
        "that a later record superseded (e.g. the premarket regime next to its -open refresh)."
    )
)
@_compact_result
async def list_intelligence(
    ctx: Context,
    strategy_id: STRATEGY = "ALT-ORB-01",
    environment: Literal["paper", "live"] = "paper",
    session_date: DATE | None = None,
    skill_name: str | None = Field(default=None, max_length=64),
    typed_output_type: str | None = Field(default=None, max_length=64),
    known_at: datetime | None = None,
    include_expired: bool = False,
    include_superseded: bool = False,
    include_full: bool = False,
    limit: int = Field(default=10, ge=1, le=25),
) -> dict[str, Any]:
    req = IntelligenceListRequest(
        strategy_id,
        environment,
        session_date,
        skill_name,
        typed_output_type,
        known_at,
        include_expired,
        include_superseded,
        include_full,
        limit,
    )
    return await _list_intelligence(ctx, req)


async def _list_intelligence(ctx: Context, req: IntelligenceListRequest) -> dict[str, Any]:
    from alt_agi.agent_tier.profile_reads import bound_strategy  # noqa: PLC0415

    params = req.params()
    params["strategy_id"] = await bound_strategy(req.strategy_id)
    data = await _call(ctx, "GET", "/v1/intelligence", params=params)
    if not req.include_full:
        data = summarize_items(data, summarize_intelligence)
    return await _record(
        ctx,
        data,
        ReadEvidence(
            "list_intelligence",
            {**params, "include_full": req.include_full},
            source="alt-agi:intelligence",
            source_reference=query_ref("intelligence", params),
            known_at=req.known_at,
            derived_from=item_ids(data, "intelligence_id"),
        ),
    )


@mcp.tool(description="Fetch one intelligence record by id.")
@_compact_result
async def get_intelligence(ctx: Context, intelligence_id: str = Field(max_length=200)) -> dict[str, Any]:
    from alt_agi.agent_tier.profile_reads import refuse_foreign_strategy  # noqa: PLC0415

    data = await _call(ctx, "GET", f"/v1/intelligence/{intelligence_id}")
    ctx_row = data.get("context") if isinstance(data.get("context"), dict) else {}
    await refuse_foreign_strategy(ctx_row.get("strategy_id"))
    return await _record(
        ctx,
        data,
        ReadEvidence(
            "get_intelligence",
            {"intelligence_id": intelligence_id},
            source="alt-agi:intelligence",
            source_reference=intelligence_id,
            as_of=data.get("as_of"),
            known_at=data.get("recorded_at"),
            derived_from=list(data.get("input_snapshot_ids") or []),
        ),
    )


@mcp.tool(
    description=(
        "List observation snapshots (CANDIDATES, EXECUTIONS, PERFORMANCE, PORTFOLIO, DECISION, ...). "
        "Returns metadata and payload_shape (field sizes) — call get_snapshot(id) for the payload, or "
        "include_payload=true (costly)."
    )
)
@_compact_result
async def list_snapshots(
    ctx: Context,
    snapshot_type: SnapshotTypeName,
    session_date: DATE | None = None,
    environment: Literal["paper", "live"] = "paper",
    strategy_id: STRATEGY | None = None,
    include_payload: bool = False,
    limit: int = Field(default=10, ge=1, le=25),
) -> dict[str, Any]:
    from alt_agi.agent_tier.profile_reads import bound_strategy  # noqa: PLC0415

    req = SnapshotListRequest(snapshot_type, session_date, environment, strategy_id, include_payload, limit)
    params = req.params()
    params["strategy_id"] = await bound_strategy(req.strategy_id)
    data = await _call(ctx, "GET", "/v1/snapshots", params=params)
    if not req.include_payload:
        data = summarize_items(data, summarize_snapshot)
    return await _record(
        ctx,
        data,
        ReadEvidence(
            "list_snapshots",
            {**params, "include_payload": req.include_payload},
            source="alt-agi:snapshots",
            source_reference=query_ref("snapshots", params),
            derived_from=item_ids(data, "snapshot_id"),
        ),
    )


@mcp.tool(description="Fetch one snapshot (with payload) by id.")
@_compact_result
async def get_snapshot(ctx: Context, snapshot_id: str = Field(max_length=200)) -> dict[str, Any]:
    from alt_agi.agent_tier.profile_reads import refuse_foreign_strategy  # noqa: PLC0415

    data = await _call(ctx, "GET", f"/v1/snapshots/{snapshot_id}")
    ctx_row = data.get("context") if isinstance(data.get("context"), dict) else {}
    await refuse_foreign_strategy(ctx_row.get("strategy_id"))
    return await _record(
        ctx,
        data,
        ReadEvidence(
            "get_snapshot",
            {"snapshot_id": snapshot_id},
            source="alt-agi:snapshot",
            source_reference=snapshot_id,
            as_of=data.get("observed_at"),
            known_at=data.get("available_at"),
        ),
    )


async def _snapshot_payload(ctx: Context, snapshot_id: str, expected: str) -> dict:
    snap = await _call(ctx, "GET", f"/v1/snapshots/{snapshot_id}")
    if snap.get("snapshot_type") != expected:
        raise ToolError(f"snapshot {snapshot_id!r} is {snap.get('snapshot_type')!r}, expected {expected}")
    payload = snap.get("payload")
    return payload if isinstance(payload, dict) else {}


def _snapshot_input(name: str, snapshot_id: str, path: str) -> dict[str, Any]:
    return {"name": name, "ref": f"snapshot:{snapshot_id}", "path": path, "from": "snapshot"}


def _performance_body(p: dict[str, Any], snapshot_id: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """POST /v1/analytics/performance body from a PERFORMANCE payload + its input origins."""
    body: dict[str, Any] = {
        "trades": [
            {
                "gross_pnl": str(t.get("gross_pnl", "0")),
                "net_pnl": t.get("net_pnl"),
                "costs_known": bool(t.get("costs_known")),
            }
            for t in p.get("closed_trades", [])
        ],
    }
    inputs = [_snapshot_input("trades", snapshot_id, "payload.closed_trades")]
    for k in ("equity_start", "equity_end", "deposits", "withdrawals"):
        if p.get(k) is not None:
            body[k] = str(p[k])
            inputs.append(_snapshot_input(k, snapshot_id, f"payload.{k}"))
    return body, inputs


def _return_series(values: dict[str, Any]) -> dict[str, list[str]]:
    try:
        return {
            name: [str(v) for v in as_numbers(name, values[name])]
            for name in ("returns", "benchmark_returns")
            if name in values
        }
    except RefError as exc:
        raise ToolError(f"input reference refused: {exc}") from None


@mcp.tool(
    description=(
        "Deterministic performance statistics (win rate, expectancy, drawdown, Modified Dietz; Sortino/"
        "VaR/Calmar/IR when a return series is given) computed from a PERFORMANCE snapshot. Numbers come "
        "from the stored snapshot — never type them in. returns / benchmark_returns are evidence "
        "references: " + REF_HELP + ". The output lists every input with its origin."
    )
)
@_compact_result
async def get_performance(
    ctx: Context,
    performance_snapshot_id: str = Field(max_length=200),
    returns: InputRef | None = Field(default=None, description="Period returns (decimal) for risk ratios"),
    benchmark_returns: InputRef | None = None,
) -> dict[str, Any]:
    values, ref_inputs, derived = await _resolve(ctx, {"returns": returns, "benchmark_returns": benchmark_returns})
    p = await _snapshot_payload(ctx, performance_snapshot_id, "PERFORMANCE")
    body, inputs = _performance_body(p, performance_snapshot_id)
    body.update(_return_series(values))
    inputs += ref_inputs
    out = {
        "snapshot_id": performance_snapshot_id,
        "analytics": await _call(ctx, "POST", "/v1/analytics/performance", body=body),
        "inputs": inputs,
        "given_inputs": given_flags(inputs),
    }
    return await _record(
        ctx,
        out,
        ReadEvidence(
            "get_performance",
            {
                "performance_snapshot_id": performance_snapshot_id,
                "returns": returns and returns.model_dump(exclude_none=True),
                "benchmark_returns": benchmark_returns and benchmark_returns.model_dump(exclude_none=True),
            },
            source="alt-agi:analytics/performance",
            source_reference=performance_snapshot_id,
            derived_from=[performance_snapshot_id, *derived],
            inputs=inputs,
        ),
    )


async def _snapshot_analytics(
    ctx: Context, tool: str, snapshot_id: str, *, path: str, body: dict[str, Any], inputs: list[dict[str, Any]]
) -> dict[str, Any]:
    """Deterministic analytics over one stored snapshot, recorded as evidence."""
    out = {
        "snapshot_id": snapshot_id,
        "analytics": await _call(ctx, "POST", path, body=body),
        "inputs": inputs,
        "given_inputs": [],
    }
    arg = "executions_snapshot_id" if tool == "get_execution_analytics" else "portfolio_snapshot_id"
    return await _record(
        ctx,
        out,
        ReadEvidence(
            tool,
            {arg: snapshot_id},
            source=f"alt-agi:{path.removeprefix('/v1/')}",
            source_reference=snapshot_id,
            derived_from=[snapshot_id],
            inputs=inputs,
        ),
    )


@mcp.tool(
    description="Deterministic execution-quality metrics (fill ratio, slippage, rejections) from an EXECUTIONS snapshot."
)
@_compact_result
async def get_execution_analytics(ctx: Context, executions_snapshot_id: str = Field(max_length=200)) -> dict[str, Any]:
    p = await _snapshot_payload(ctx, executions_snapshot_id, "EXECUTIONS")
    inputs = [_snapshot_input("orders", executions_snapshot_id, "payload.orders")]
    return await _snapshot_analytics(
        ctx,
        "get_execution_analytics",
        executions_snapshot_id,
        path="/v1/analytics/execution",
        body={"orders": p.get("orders", [])},
        inputs=inputs,
    )


@mcp.tool(description="Deterministic exposure / concentration metrics from a PORTFOLIO snapshot.")
@_compact_result
async def get_portfolio_analytics(ctx: Context, portfolio_snapshot_id: str = Field(max_length=200)) -> dict[str, Any]:
    p = await _snapshot_payload(ctx, portfolio_snapshot_id, "PORTFOLIO")
    inputs = [
        _snapshot_input("positions", portfolio_snapshot_id, "payload.positions"),
        _snapshot_input("equity", portfolio_snapshot_id, "payload.account_equity"),
    ]
    return await _snapshot_analytics(
        ctx,
        "get_portfolio_analytics",
        portfolio_snapshot_id,
        path="/v1/analytics/portfolio",
        body={"positions": p.get("positions", []), "equity": p.get("account_equity") or 0},
        inputs=inputs,
    )


@mcp.tool(
    description=(
        "One persona profile (who the strategy_id is, its template and its rules) and, for an advisory "
        "profile, that session's deterministic ProfileCheck: every rule and open idea evaluated against the "
        "book and public facts (status ok | attention | breach | unknown, the values and sources used, data "
        "gaps). Omit strategy_id to read the active run's profile. Cite the evidence_id when you explain a result."
    )
)
@_compact_result
async def get_profile(
    ctx: Context,
    strategy_id: STRATEGY | None = None,
    session_date: DATE | None = None,
) -> dict[str, Any]:
    from alt_agi.agent_tier.profile_reads import bound_strategy  # noqa: PLC0415

    sid = await bound_strategy(strategy_id)
    if sid is None:
        msg = "strategy_id is required outside an advisory-profile run"
        raise ToolError(msg)
    params = {"session_date": session_date} if session_date else None
    data = await _call(ctx, "GET", f"/v1/profiles/{sid}", params=params)
    check = data.get("check") or {}
    return await _record(
        ctx,
        data,
        ReadEvidence(
            "get_profile",
            {"strategy_id": sid, "session_date": session_date},
            source="alt-agi:profile",
            source_reference=check.get("intelligence_id") or f"profile:{sid}",
            known_at=check.get("recorded_at"),
            derived_from=[check["intelligence_id"]] if check.get("intelligence_id") else [],
        ),
    )


@mcp.tool(
    description=(
        "A strategy's tear sheet (omit strategy_id for the shelf: every strategy with its stage). The tear "
        "sheet has the plain-language description, its stage (research / backtest / paper / live), the current "
        "configuration and engine fidelity, the backtest of that configuration (in-sample, out-of-sample, "
        "replication), the forward paper/live record (sessions, win rate, expectancy, drawdown, worst sessions), "
        "the AI layer's measured value, the experiment loop and what evidence is still missing before a "
        "paper -> live decision. Information about recorded evidence — never a recommendation."
    )
)
@_compact_result
async def get_strategy(
    ctx: Context,
    strategy_id: STRATEGY | None = None,
    environment: Literal["paper", "live"] = "paper",
) -> dict[str, Any]:
    if strategy_id is None:
        data = await _call(ctx, "GET", "/v1/strategies")
        ref = "strategies"
    else:
        data = await _call(ctx, "GET", f"/v1/strategies/{strategy_id}", params={"environment": environment})
        ref = f"strategy:{strategy_id}:{environment}"
    derived = list((data.get("forward") or {}).get("source_snapshot_ids") or [])
    for phase in ("primary", "replication"):
        rid = ((data.get("backtest") or {}).get(phase) or {}).get("result_id")
        if rid:
            derived.append(rid)
    return await _record(
        ctx,
        data,
        ReadEvidence(
            "get_strategy",
            {"strategy_id": strategy_id, "environment": environment},
            source="alt-agi:strategy",
            source_reference=ref,
            derived_from=derived,
        ),
    )


@mcp.tool(
    description=(
        "Who you are talking for and their pots: the person mapped to this connection's principal, the "
        "strategies alt-backend runs for them (autonomous) and the profiles they own (advisory), each with "
        "its label. Use it to know which pot a request is about; ask the person when it is ambiguous."
    )
)
@_compact_result
async def get_my_pots(ctx: Context) -> dict[str, Any]:
    data = await _call(ctx, "GET", "/v1/persons/me")
    person_id = (data.get("person") or {}).get("person_id")
    return await _record(
        ctx,
        data,
        ReadEvidence("get_my_pots", {}, source="alt-agi:person", source_reference=f"person:{person_id}"),
    )


@mcp.tool(
    description=(
        "Onboarding: what alt-agi does and never does, the interview questions, and every approach (what it "
        "is, the time it takes, what can go wrong, base rates with sources) — the same menu in the same order "
        "for everyone. Show it neutrally; never say an approach suits the person; they pick."
    )
)
@_compact_result
async def get_approach_menu(ctx: Context) -> dict[str, Any]:
    data = await _call(ctx, "GET", "/v1/onboarding")
    return await _record(
        ctx, data, ReadEvidence("get_approach_menu", {}, source="alt-agi:onboarding", source_reference="onboarding")
    )


@mcp.tool(
    description=(
        "Before the person decides (\"I'm thinking of buying X\"): their pot's own rules evaluated on the book "
        "as it would be after that trade, against freshly fetched facts — `changes` lists what it would make "
        "worse or create (concentration, earnings or a filing inside the planned hold, stand-down names, "
        "event rules). Put their written reason in action.reason; reason_missing=true means ask for it. "
        "Ask for their read first, then show the changes. Never say whether to trade."
    )
)
@_compact_result
async def check_decision(ctx: Context, strategy_id: STRATEGY, action: ConsideredAction) -> dict[str, Any]:
    params = {"strategy_id": strategy_id, **action.model_dump(mode="json", exclude_none=True)}
    data = await _call(ctx, "GET", "/v1/persons/me/decision-check", params=params)
    ref = f"{strategy_id}:{action.symbol}"
    return await _record(
        ctx, data, ReadEvidence("check_decision", params, source="alt-agi:decision-check", source_reference=ref)
    )


@mcp.tool(
    description=(
        "Advisory pots and their stored daily checks over the last `window_days` trading days (clean, "
        "breaches, attention, unknown, whether the review ran). `due` lists the pots whose latest check is "
        "not clean and not yet reviewed — review only those; a clean day needs no message."
    )
)
@_compact_result
async def get_pot_reviews(
    ctx: Context, session_date: DATE | None = None, window_days: int = Field(default=1, ge=1, le=31)
) -> dict[str, Any]:
    params = {"session_date": session_date, "window_days": window_days}
    data = await _call(ctx, "GET", "/v1/profiles/reviews", params=params)
    return await _record(
        ctx, data, ReadEvidence("get_pot_reviews", params, source="alt-agi:profile-checks", source_reference="pots")
    )


@mcp.tool(
    description=(
        "Targeted feedback for one of the person's pots from its own records over the last `window_days` "
        "trading days: round trips, how long winners vs losers were held, turnover, and per rule the results "
        "of trips held while it was breached vs not, plus what could not be measured. Numbers, not verdicts: "
        "show them, ask what they make of it, never tell them what to do."
    )
)
@_compact_result
async def get_habits(
    ctx: Context, strategy_id: STRATEGY, window_days: int = Field(default=21, ge=5, le=63)
) -> dict[str, Any]:
    params = {"strategy_id": strategy_id, "window_days": window_days}
    data = await _call(ctx, "GET", "/v1/persons/me/habits", params=params)
    return await _record(
        ctx, data, ReadEvidence("get_habits", params, source="alt-agi:habits", source_reference=strategy_id)
    )


@mcp.tool(
    description=(
        "The person's own change cards, newest first: notes, journal decisions, rule / holdings / idea changes "
        "and new pots (old → new, their words, change_id, whether undone). Filter by kind (e.g. note) or pot."
    )
)
@_compact_result
async def list_my_changes(
    ctx: Context,
    kind: Literal["pot", "profile", "holdings", "idea", "decision", "note", "undo"] | None = None,
    strategy_id: STRATEGY | None = None,
) -> dict[str, Any]:
    params = {"kind": kind, "strategy_id": strategy_id, "limit": 50}
    data = await _call(ctx, "GET", "/v1/persons/me/changes", params=params)
    return await _record(
        ctx, data, ReadEvidence("list_my_changes", params, source="alt-agi:person-changes", source_reference="me")
    )


@mcp.tool(
    description=(
        "All of the person's advisory pots together, at fresh closes: each pot's value and holdings, combined "
        "holdings across pots (`in_several_pots`; a name under each pot's limit can be large in total), and per "
        "pot the drawdown trigger they stated next to what their holdings did (`revealed`). Numbers, not advice."
    )
)
@_compact_result
async def get_person_overview(ctx: Context) -> dict[str, Any]:
    data = await _call(ctx, "GET", "/v1/persons/me/overview")
    return await _record(
        ctx, data, ReadEvidence("get_person_overview", {}, source="alt-agi:person-overview", source_reference="me")
    )
