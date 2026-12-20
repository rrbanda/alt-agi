""""Explain my day": SESSION_DEBRIEF trade_explanations — server-side validation against
the cited TRADE_OUTCOME read, coverage flagging, the read API (auth + environment
isolation) and the public-safety rule (never in escalated issues / public records).

The happy path uses a synthetic session in the TRADE_OUTCOME shape (8 trades, total +61.85).
No LLM: payloads are constructed and published through the MCP tools, as the other
skill-output tests do.
"""
from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from alt_agi.agent_tier import service
from alt_agi.agent_tier.evidence import run_grounding_problems
from alt_agi.agent_tier.trade_explanations import explanation_errors
from alt_agi.config import settings
from alt_agi.contracts.advisory import AdvisoryAnalysis, TradeExplanation
from alt_agi.storage.agent_findings import AgentFindingsRepo, extract_findings
from alt_agi.storage.agent_runs import AgentRunRepo
from tests.integration.test_agent_tier import (  # noqa: F401 — fixtures
    HERMES_TOK, PIPE_TOK, READ_TOK, TOKENS, H, auth_on, client, db, mcp_session,
)
from tests.integration.test_data_integrity import _ctx

SESSION = "2030-01-02"
TO_ID = "trade-outcome-2030-01-02-abc123def456"
CANDS_ID = "candidates-2030-01-02"
FILER_TOK = "issue-filer-token-0123456789abcdef"
LIVE_TOK = "live-ui-token-0123456789abcdef"
PAPER_UI_TOK = "paper-ui-token-0123456789abcdef"

# SYNTHETIC session in the alt-backend orb_eod TRADE_OUTCOME shape (invented tickers,
# prices and P&L; no real account data): 8 trades, one stopped, seven eod, total +61.85.
TRADES = [
    {"symbol": "AAAA", "gross_pnl": -90.0, "quantity": 30, "avg_entry": 20.5, "stop_price": 17.5,
     "close_reason": "stopped", "costs_known": True},
    {"symbol": "BBBB", "gross_pnl": 72.5, "quantity": 5, "avg_entry": 410.25, "stop_price": 405.1,
     "close_reason": "eod", "costs_known": True},
    {"symbol": "CCCC", "gross_pnl": -25.1, "quantity": 10, "avg_entry": 77.4, "stop_price": 74.6,
     "close_reason": "eod", "costs_known": True},
    {"symbol": "DDDD", "gross_pnl": -40.25, "quantity": 50, "avg_entry": 12.3, "stop_price": 11.65,
     "close_reason": "eod", "costs_known": True},
    {"symbol": "EEEE", "gross_pnl": -33.3, "quantity": 60, "avg_entry": 8.15, "stop_price": 7.7,
     "close_reason": "eod", "costs_known": True},
    {"symbol": "FFFF", "gross_pnl": 48.75, "quantity": 4, "avg_entry": 455.6, "stop_price": 451.2,
     "close_reason": "eod", "costs_known": True},
    {"symbol": "GGGG", "gross_pnl": -2.15, "quantity": 25, "avg_entry": 26.8, "stop_price": 25.4,
     "close_reason": "eod", "costs_known": True},
    {"symbol": "HHHH", "gross_pnl": 131.4, "quantity": 12, "avg_entry": 118.35, "stop_price": 115.05,
     "close_reason": "eod", "costs_known": True},
]
RANKINGS = [{"symbol": "AAAA", "tier": "approved", "contextual_rank": 1},
            {"symbol": "HHHH", "tier": "approved", "contextual_rank": 2},
            {"symbol": "DDDD", "tier": "doubtful", "contextual_rank": 7},
            {"symbol": "ZZZZ", "tier": "doubtful", "contextual_rank": 9}]
SECRET_PHRASE = "opening range breakout above the first five minutes"


@pytest.fixture(autouse=True)
def _tokens(auth_on, monkeypatch):
    entries = json.loads(TOKENS) + [
        {"name": "issue-filer", "token": FILER_TOK, "scopes": ["write"]},
        {"name": "live-ui", "token": LIVE_TOK, "scopes": ["read"], "environments": ["live"]},
        {"name": "paper-ui", "token": PAPER_UI_TOK, "scopes": ["read"], "environments": ["paper"]},
    ]
    monkeypatch.setattr(settings, "API_TOKENS", json.dumps(entries))
    monkeypatch.setattr(settings, "ISSUE_FILER_PRINCIPALS", "issue-filer")


async def _activate(run_id: str, session_date: str = SESSION, skill: str = "session-debrief") -> str:
    from alt_agi.storage.duckdb_database import get_duck
    repo = AgentRunRepo(get_duck())
    await repo.create(run_id=run_id, skill=skill, trigger="test",
                      args={"session_date": session_date, "strategy_id": "ALT-ORB-01", "environment": "paper"},
                      session_date=session_date, requested_by="test")
    await repo.update(run_id, status="running")
    service.state().active = service.ActiveRun(run_id, skill, "agent:hermes-agent", session_date)
    return run_id


async def _finish(db, run_id: str, verified: bool = True) -> None:
    service.state().active = None
    await AgentRunRepo(db).finish(run_id, status="completed", verified=verified)


async def _seed(client, *, to_id: str = TO_ID, session_date: str = SESSION, trades=None,
                environment: str = "paper", observed: str = "2030-01-02T21:05:00Z") -> None:
    src = {"paper": "PAPER_ACTUAL", "live": "LIVE_ACTUAL"}[environment]
    body = {"snapshot_id": to_id, "snapshot_type": "TRADE_OUTCOME",
            "context": _ctx(src, environment, session_date=session_date), "source_ref": f"orb-session-{session_date}",
            "content_digest": to_id[-12:], "observed_at": observed, "available_at": observed,
            "quality": "COMPLETE",
            "payload": {"session_date": session_date, "closed_trades": TRADES if trades is None else trades}}
    r = await client.post("/v1/snapshots", json=body, headers=H(PIPE_TOK))
    assert r.status_code == 201, r.text


async def _seed_candidates(client) -> None:
    body = {"snapshot_id": CANDS_ID, "snapshot_type": "CANDIDATES",
            "context": _ctx("PAPER_ACTUAL", "paper", session_date=SESSION), "source_ref": "orb-scan",
            "observed_at": "2030-01-02T14:35:00Z", "available_at": "2030-01-02T14:35:00Z", "quality": "COMPLETE",
            "payload": {"candidates": [{"symbol": r["symbol"]} for r in RANKINGS], "rankings": RANKINGS}}
    r = await client.post("/v1/snapshots", json=body, headers=H(PIPE_TOK))
    assert r.status_code == 201, r.text


def _item(t: dict, ev_to: str, **over) -> dict:
    sym = t["symbol"]
    how = "hit its stop" if t["close_reason"] == "stopped" else "was closed at the end of the day"
    item = {"symbol": sym, "action": "entered",
            "entry_reason": "Opening range breakout entry (reason not recorded beyond the breakout).",
            "exit_reason": t["close_reason"], "pnl": t["gross_pnl"],
            "explanation": f"The bot bought {sym} at {t['avg_entry']} and it {how}; gross P&L {t['gross_pnl']:+.2f} USD.",
            "grounded_in": [ev_to]}
    item.update(over)
    return item


def _happy_items(ev_to: str, ev_cands: str) -> list[dict]:
    items = []
    for t in TRADES:
        tier = {"AAAA": "approved", "HHHH": "approved", "DDDD": "doubtful"}.get(t["symbol"])
        if tier:
            items.append(_item(t, ev_to, tier=tier, grounded_in=[ev_to, ev_cands],
                               entry_reason=f"Breakout entry; the ranking marked {t['symbol']} {tier}."))
        else:
            items.append(_item(t, ev_to))
    items.append({"symbol": "ZZZZ", "action": "skipped", "skip_reason": "reason not recorded",
                  "explanation": "ZZZZ was a candidate (ranked doubtful) but no trade was taken; the reason "
                                 "was not recorded.", "tier": "doubtful", "grounded_in": [ev_cands]})
    return items


async def _reads(sess) -> tuple[str, str, str]:
    ev_to = (await sess.call_tool("get_snapshot", {"snapshot_id": TO_ID})).structured_content["evidence_id"]
    ev_c = (await sess.call_tool("get_snapshot", {"snapshot_id": CANDS_ID})).structured_content["evidence_id"]
    calc = await sess.call_tool("calc", {"expression": "sum(p)", "variables": {
        "p": {"ref": ev_to, "path": "payload.closed_trades[*].gross_pnl"}}})
    assert not calc.is_error, calc.content
    return ev_to, ev_c, calc.structured_content["evidence_id"]


async def _publish(sess, items: list[dict], evidence_ids: list[str], **over):
    args = {"summary": "8 closed trades; total gross P&L +61.85 USD.", "trade_explanations": items,
            "evidence_ids": evidence_ids}
    args.update(over)
    return await sess.call_tool("publish_session_debrief", args)


# ── contract ─────────────────────────────────────────────────────────────────

def test_contract_shape_and_debrief_only():
    ok = TradeExplanation.model_validate(_item(TRADES[0], "ev_1"))
    assert ok.exit_reason == "stopped" and ok.pnl == -90.0
    with pytest.raises(ValidationError, match="exit_reason and pnl"):
        TradeExplanation.model_validate(_item(TRADES[0], "ev_1", pnl=None))
    with pytest.raises(ValidationError):
        TradeExplanation.model_validate(_item(TRADES[0], "ev_1", exit_reason="trailing"))
    with pytest.raises(ValidationError, match="no exit_reason / pnl"):
        TradeExplanation.model_validate({"symbol": "ZZZZ", "action": "skipped", "skip_reason": "x",
                                         "explanation": "x", "pnl": 1.0})
    with pytest.raises(ValidationError, match="skip_reason"):
        TradeExplanation.model_validate({"symbol": "ZZZZ", "action": "skipped", "explanation": "x"})
    with pytest.raises(ValidationError, match="only allowed on a SESSION_DEBRIEF"):
        AdvisoryAnalysis.model_validate({"analysis_kind": "PERFORMANCE_ANALYSIS",
                                         "trade_explanations": [_item(TRADES[0], "ev_1")]})
    AdvisoryAnalysis.model_validate({"analysis_kind": "SESSION_DEBRIEF",
                                     "trade_explanations": [_item(TRADES[0], "ev_1")]})


def test_explanations_never_become_findings():
    """Escalated issues are rendered from agent_findings only: explanations are not extracted."""
    typed = {"analysis_kind": "SESSION_DEBRIEF", "trade_explanations": [_item(t, "ev_1") for t in TRADES],
             "explanation_coverage": {"status": "complete"}}
    assert extract_findings(typed) == []


def test_public_record_with_explanations_is_rejected():
    body = {"context": {"environment": "public", "source_type": "PUBLIC_OBSERVATION"}, "evidence": [],
            "typed_output": {"analysis_kind": "SESSION_DEBRIEF", "trade_explanations": [_item(TRADES[0], "ev_1")]}}
    errors = explanation_errors(body, {}, session_date=SESSION, environment="paper", strategy_id="ALT-ORB-01")
    assert any("account data" in e for e in errors)


# ── happy path: synthetic 8-trade session ──────────────────────────────────

async def test_happy_path_synthetic_session(db, client):
    await _seed(client)
    await _seed_candidates(client)
    run_id = await _activate("agr_emdhappy0001")
    async with mcp_session(HERMES_TOK) as sess:
        ev_to, ev_c, ev_calc = await _reads(sess)
        res = await _publish(sess, _happy_items(ev_to, ev_c), [ev_to, ev_c, ev_calc],
                             input_snapshot_ids=[TO_ID, CANDS_ID])
        assert not res.is_error, res.content
        out = res.structured_content
    assert out["environment"] == "paper" and out["session_date"] == SESSION
    assert out["explanation_coverage"] == {"status": "complete", "trade_outcome_snapshot_id": TO_ID,
                                           "trades": 8, "explained": 8, "missing_symbols": []}
    rec = (await client.get(f"/v1/intelligence/{out['id']}", headers=H(READ_TOK))).json()
    assert rec["context"]["source_type"] == "PAPER_ACTUAL" and rec["context"]["environment"] == "paper"
    exps = rec["typed_output"]["trade_explanations"]
    assert [(e["symbol"], e["exit_reason"], e["pnl"]) for e in exps if e["action"] == "entered"] == [
        (t["symbol"], t["close_reason"], t["gross_pnl"]) for t in TRADES]
    assert round(sum(e["pnl"] for e in exps if e["action"] == "entered"), 2) == 61.85
    # run verification re-checks the record against the ledger
    assert await run_grounding_problems(run_id) == []
    await _finish(db, run_id)

    r = await client.get(f"/v1/session/{SESSION}/explanations", headers=H(READ_TOK))
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["available"] and data["run_verified"] and data["complete"]
    assert data["intelligence_id"] == out["id"] and data["entered"] == 8 and data["skipped"] == 1
    assert data["trade_outcome"] == {"snapshot_id": TO_ID, "latest_snapshot_id": TO_ID, "stale": False}
    assert {e["symbol"]: e.get("tier") for e in data["explanations"]}["AAAA"] == "approved"
    # never visible as public data
    pub = (await client.get("/v1/intelligence", params={"skill_name": "session-debrief"},
                            headers=H(PAPER_UI_TOK))).json()
    assert out["id"] not in [i["intelligence_id"] for i in pub["items"]]


# ── hard validation ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("case,expect", [
    ("exit_reason", "does not match TRADE_OUTCOME close_reason 'stopped'"),
    ("pnl", "does not match TRADE_OUTCOME gross_pnl"),
    ("fabricated", "is not a closed trade in TRADE_OUTCOME"),
    ("uncited", "has empty grounded_in"),
    ("ticker_in_text", "names ['XXXX']"),
    ("number_in_text", "9.99"),
    ("tier", "tier 'approved' for CCCC is not recorded"),
    ("no_trade_outcome", "an entered trade must cite the authoritative (latest) TRADE_OUTCOME"),
    ("forged_symbol_evidence", "symbol WWWW does not appear in the evidence"),
])
async def test_publish_rejects_unverifiable_explanations(db, client, case, expect):
    await _seed(client)
    await _seed_candidates(client)
    await _activate(f"agr_emdrej{case[:6]}01")
    async with mcp_session(HERMES_TOK) as sess:
        ev_to, ev_c, ev_calc = await _reads(sess)
        items = _happy_items(ev_to, ev_c)
        if case == "exit_reason":
            items[0] = {**items[0], "exit_reason": "eod"}                    # AAAA was stopped
        elif case == "pnl":
            items[1] = {**items[1], "pnl": 72.4}                             # BBBB +72.50
        elif case == "fabricated":
            items.append(_item({"symbol": "YYYY", "gross_pnl": 12.0, "avg_entry": 410.0, "close_reason": "eod"},
                               ev_to))
        elif case == "uncited":
            items[2] = {**items[2], "grounded_in": []}
        elif case == "ticker_in_text":
            items[3] = {**items[3], "explanation": "DDDD moved with XXXX and closed at the end of the day."}
        elif case == "number_in_text":
            items[4] = {**items[4], "explanation": "EEEE fell 9.99% before the close."}
        elif case == "tier":
            items[2] = {**items[2], "tier": "approved", "grounded_in": [ev_to, ev_c]}
        elif case == "no_trade_outcome":
            items[5] = {**items[5], "grounded_in": [ev_c]}
        elif case == "forged_symbol_evidence":
            items.append({"symbol": "WWWW", "action": "skipped", "skip_reason": "reason not recorded",
                          "explanation": "WWWW was skipped.", "grounded_in": [ev_c]})
        res = await _publish(sess, items, [ev_to, ev_c, ev_calc])
        assert res.is_error, f"{case}: publish should be rejected"
        assert expect in res.content[0].text, res.content[0].text


async def test_cited_trade_outcome_must_be_the_runs_session(db, client):
    await _seed(client, to_id="trade-outcome-2030-01-01-aaaaaaaaaaaa", session_date="2030-01-01")
    await _activate("agr_emdwrongday1")
    async with mcp_session(HERMES_TOK) as sess:
        ev = (await sess.call_tool("get_snapshot", {"snapshot_id": "trade-outcome-2030-01-01-aaaaaaaaaaaa"})
              ).structured_content["evidence_id"]
        res = await _publish(sess, [_item(TRADES[0], ev)], [ev], summary="One trade.")
        assert res.is_error
        assert "not the run's session '2030-01-02'" in res.content[0].text
        assert "must cite the session's TRADE_OUTCOME read" in res.content[0].text


async def test_forged_coverage_rejected_on_direct_rest_write(db, client):
    """Coverage is server-computed: an agent posting straight to REST cannot claim 'complete'."""
    from datetime import datetime, timezone

    from alt_agi.agent_tier.evidence import ledger, render_evidence
    await _seed(client)
    run_id = await _activate("agr_emdforged001")
    snap = (await client.get(f"/v1/snapshots/{TO_ID}", headers=H(READ_TOK))).json()
    entry = await ledger().record(run_id=run_id, tool="get_snapshot", args={"snapshot_id": TO_ID}, payload=snap,
                                  source="alt-agi:snapshot", source_reference=TO_ID,
                                  as_of=datetime(2030, 1, 2, 21, 5, tzinfo=timezone.utc),
                                  known_at=datetime(2030, 1, 2, 21, 6, tzinfo=timezone.utc))
    ev = entry["evidence_id"]
    body = {"intelligence_id": f"{run_id}-adv", "producer_run_id": run_id, "skill_name": "session-debrief",
            "skill_version": "", "model_id": "agent:hermes-agent",
            "context": {**_ctx("PAPER_ACTUAL", "paper", session_date=SESSION)},
            "input_snapshot_ids": [], "as_of": "2030-01-02T21:30:00Z", "valid_until": "2030-04-02T21:30:00Z",
            "status": "COMPLETE", "evidence": [render_evidence(entry, datetime.now(timezone.utc))],
            "findings": [], "metrics": {}, "typed_output_type": "AdvisoryAnalysis",
            "typed_output": {"advisory_only": True, "analysis_kind": "SESSION_DEBRIEF", "session_date": SESSION,
                             "trade_explanations": [_item(TRADES[0], ev)],
                             "explanation_coverage": {"status": "complete", "trade_outcome_snapshot_id": TO_ID,
                                                      "trades": 8, "explained": 8, "missing_symbols": []}},
            "summary": "Debrief.", "limitations": []}
    r = await client.post("/v1/intelligence", json=body, headers=H(HERMES_TOK))
    assert r.status_code == 422 and "explanation_coverage is computed by alt-agi" in r.text, r.text


async def test_explanations_refused_outside_session_debrief(db, client):
    await _seed(client)
    await _activate("agr_emdperfkind01", skill="performance-evaluation")
    async with mcp_session(HERMES_TOK) as sess:
        ev = (await sess.call_tool("get_snapshot", {"snapshot_id": TO_ID})).structured_content["evidence_id"]
        res = await sess.call_tool("publish_advisory_analysis", {
            "summary": "Performance.", "evidence_ids": [ev], "trade_explanations": [_item(TRADES[0], ev)]})
        assert res.is_error and "only accepted for analysis_kind SESSION_DEBRIEF" in res.content[0].text


# ── coverage ─────────────────────────────────────────────────────────────────

async def test_missing_trade_is_flagged_incomplete(db, client):
    await _seed(client)
    await _seed_candidates(client)
    run_id = await _activate("agr_emdpartial01")
    async with mcp_session(HERMES_TOK) as sess:
        ev_to, ev_c, ev_calc = await _reads(sess)
        items = [i for i in _happy_items(ev_to, ev_c) if i["symbol"] != "GGGG"]
        res = await _publish(sess, items, [ev_to, ev_c, ev_calc])
        assert not res.is_error, res.content
        cov = res.structured_content["explanation_coverage"]
    assert cov == {"status": "incomplete", "trade_outcome_snapshot_id": TO_ID, "trades": 8, "explained": 7,
                   "missing_symbols": ["GGGG"]}
    assert await run_grounding_problems(run_id) == []
    await _finish(db, run_id)
    data = (await client.get(f"/v1/session/{SESSION}/explanations", headers=H(READ_TOK))).json()
    assert data["available"] and data["complete"] is False
    assert data["coverage"]["status"] == "incomplete" and data["coverage"]["missing_symbols"] == ["GGGG"]


async def test_newer_trade_outcome_marks_explanations_stale(db, client):
    await _seed(client)
    await _seed_candidates(client)
    run_id = await _activate("agr_emdstale0001")
    async with mcp_session(HERMES_TOK) as sess:
        ev_to, ev_c, ev_calc = await _reads(sess)
        assert not (await _publish(sess, _happy_items(ev_to, ev_c), [ev_to, ev_c, ev_calc])).is_error
    await _finish(db, run_id)
    await _seed(client, to_id="trade-outcome-2030-01-02-ffffffffffff", trades=TRADES[:7],
                observed="2030-01-02T21:40:00Z")
    data = (await client.get(f"/v1/session/{SESSION}/explanations", headers=H(READ_TOK))).json()
    assert data["trade_outcome"] == {"snapshot_id": TO_ID, "latest_snapshot_id": "trade-outcome-2030-01-02-ffffffffffff",
                                     "stale": True}
    assert data["complete"] is False


# ── read API: auth, environment isolation, verified only ─────────────────────

async def test_explanations_api_auth_isolation_and_verified_only(db, client):
    await _seed(client)
    await _seed_candidates(client)
    run_id = await _activate("agr_emdapi000001")
    async with mcp_session(HERMES_TOK) as sess:
        ev_to, ev_c, ev_calc = await _reads(sess)
        assert not (await _publish(sess, _happy_items(ev_to, ev_c), [ev_to, ev_c, ev_calc])).is_error
    path = f"/v1/session/{SESSION}/explanations"
    # unverified run → not served
    await _finish(db, run_id, verified=False)
    data = (await client.get(path, headers=H(READ_TOK))).json()
    assert data["available"] is False and "none from a verified run" in data["reason"]
    await AgentRunRepo(db).update(run_id, verified=True)
    # auth
    assert (await client.get(path)).status_code == 401
    assert (await client.get(path, headers=H("not-a-valid-token-xxxxxxxx"))).status_code == 401
    assert (await client.get(path, headers=H(READ_TOK))).json()["available"] is True
    assert (await client.get(path, headers=H(PAPER_UI_TOK))).json()["available"] is True
    # environment isolation: a live-only principal cannot read paper (default env) ...
    r = await client.get(path, headers=H(LIVE_TOK))
    assert r.status_code == 403 and r.json()["detail"]["error"] == "ENVIRONMENT_FORBIDDEN"
    # ... its own environment never returns the paper record
    live = (await client.get(path, params={"environment": "live"}, headers=H(LIVE_TOK))).json()
    assert live["available"] is False and "explanations" not in live
    # a paper principal cannot ask for live; public is not an account environment
    assert (await client.get(path, params={"environment": "live"}, headers=H(PAPER_UI_TOK))).status_code == 403
    assert (await client.get(path, params={"environment": "public"}, headers=H(READ_TOK))).status_code == 422
    assert (await client.get("/v1/session/02-01-2030/explanations", headers=H(READ_TOK))).status_code == 422
    # another strategy sees nothing
    other = (await client.get(path, params={"strategy_id": "ALT-MOM-01"}, headers=H(READ_TOK))).json()
    assert other["available"] is False


# ── public safety: explanations never reach escalated issues ─────────────────

async def test_issue_escalation_renderer_cannot_include_explanations(db, client, monkeypatch):
    from alt_agi.agent_tier.escalation import render_issue
    monkeypatch.setattr(settings, "AGENT_AUTO_ESCALATE_SEVERITIES", "blocker,high,medium,low")
    monkeypatch.setattr(settings, "AGENT_AUTO_ESCALATE_ENVIRONMENTS", "public,paper,live")   # widest possible
    await _seed(client)
    await _seed_candidates(client)
    run_id = await _activate("agr_emdescal0001")
    async with mcp_session(HERMES_TOK) as sess:
        ev_to, ev_c, ev_calc = await _reads(sess)
        items = _happy_items(ev_to, ev_c)
        items[0] = {**items[0], "entry_reason": f"Entered on an {SECRET_PHRASE}."}
        res = await _publish(sess, items, [ev_to, ev_c, ev_calc], disagreements=[
            {"statement": "The ranking record lists four candidates.", "grounded_in": [ev_c]}])
        assert not res.is_error, res.content
    await _finish(db, run_id)
    findings = [f for f in await AgentFindingsRepo(db).list() if f["run_id"] == run_id]
    assert [f["kind"] for f in findings] == ["disagreement"]          # explanations are not findings
    assert all(f["environment"] == "paper" for f in findings)
    esc = (await client.get("/v1/agent/findings/escalations", headers=H(FILER_TOK))).json()
    assert esc["items"] == []
    for f in findings:
        issue = await render_issue(f)
        text = issue["title"] + issue["body"]
        assert SECRET_PHRASE not in text and "-90.00" not in text and "131.40" not in text
        for t in TRADES:
            assert f"{t['symbol']} " not in issue["title"]
