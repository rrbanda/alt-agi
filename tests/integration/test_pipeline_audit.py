"""pipeline-audit skill (PIPELINE_AUDIT defects), automatic escalation to GitHub issues
(issue-filer callbacks, no token in alt-agi) and the autonomous value verdict."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from alt_agi.agent_tier import service
from alt_agi.agent_tier.skill_outputs import spec_for
from alt_agi.agent_tier.value import experiment_outcomes, refresh_metrics, value_verdict
from alt_agi.config import settings
from alt_agi.contracts.advisory import AdvisoryAnalysis
from alt_agi.storage.agent_findings import AgentFindingsRepo, extract_findings
from alt_agi.storage.agent_runs import AgentRunRepo
from alt_agi.storage.duckdb_database import LATEST_SCHEMA_VERSION
from tests.integration.test_agent_tier import (  # noqa: F401 — fixtures
    ADMIN_TOK, ET, HERMES_TOK, PIPE_TOK, READ_TOK, TOKENS, H, _activate, auth_on, client, db, mcp_session,
)
from tests.integration.test_data_integrity import _intel

FILER_TOK = "issue-filer-token-0123456789abcdef"
SESSION = "2026-12-15"
REC = f"market-regime-{SESSION}"


@pytest.fixture(autouse=True)
def _filer_token(auth_on, monkeypatch):
    entries = json.loads(TOKENS) + [{"name": "issue-filer", "token": FILER_TOK, "scopes": ["write"]}]
    monkeypatch.setattr(settings, "API_TOKENS", json.dumps(entries))
    monkeypatch.setattr(settings, "ISSUE_FILER_PRINCIPALS", "issue-filer")
    monkeypatch.setattr(settings, "AGENT_AUTO_ESCALATE_SEVERITIES", "blocker,high")
    monkeypatch.setattr(settings, "AGENT_AUTO_ESCALATE_ENVIRONMENTS", "public")
    monkeypatch.setattr(settings, "AGENT_VALUE_START_DATE", "")
    monkeypatch.setattr(settings, "AGENT_VALUE_MIN_DAYS", 28)
    monkeypatch.setattr(settings, "AGENT_VALUE_MIN_CONFIRMED", 3)


def _defect(**over) -> dict:
    d = {"statement": "Opening gap has the wrong sign", "severity": "high", "record_ids": [REC],
         "check": "opening-gap sign", "expected": "positive gap", "observed": "negative gap",
         "fix_area": "pipeline/deterministic.py previous close", "grounded_in": ["ev_1"]}
    d.update(over)
    return d


# ── contract ─────────────────────────────────────────────────────────────────

def test_audit_contract_requires_performed_checks_and_listed_records():
    ok = {"analysis_kind": "PIPELINE_AUDIT", "reviewed_record_ids": [REC],
          "checks": [{"check": "gap sign", "record_ids": [REC], "outcome": "defect", "grounded_in": ["ev_1"]}],
          "defects": [_defect()]}
    AdvisoryAnalysis.model_validate(ok)
    clean = {**ok, "defects": [], "checks": [{**ok["checks"][0], "outcome": "pass"}]}
    AdvisoryAnalysis.model_validate(clean)            # a clean audit is fine — it lists its checks
    with pytest.raises(ValidationError, match="at least one performed check"):
        AdvisoryAnalysis.model_validate({**clean, "checks": [{"check": "x", "record_ids": [REC],
                                                             "outcome": "not_checked", "note": "gap"}]})
    with pytest.raises(ValidationError, match="reviewed_record_ids"):
        AdvisoryAnalysis.model_validate({**ok, "reviewed_record_ids": []})
    with pytest.raises(ValidationError, match="only allowed on an audit analysis"):
        AdvisoryAnalysis.model_validate({"analysis_kind": "REGIME_REVIEW", "defects": [_defect()]})
    with pytest.raises(ValidationError):
        AdvisoryAnalysis.model_validate({**ok, "defects": [_defect(severity="critical")]})


def test_defects_extracted_as_defect_findings():
    items = extract_findings({"defects": [_defect()], "disagreements": []})
    assert items == [{"kind": "defect", "statement": "Opening gap has the wrong sign", "grounded_in": ["ev_1"],
                      "details": {"severity": "high", "record_ids": [REC], "check": "opening-gap sign",
                                  "expected": "positive gap", "observed": "negative gap",
                                  "fix_area": "pipeline/deterministic.py previous close"}}]


def test_pipeline_audit_spec_and_schedule():
    spec = spec_for("pipeline-audit")
    assert spec.kinds == ("PIPELINE_AUDIT",) and spec.scope == "public"
    assert {a["skill_name"] for _, a in spec.no_op_reads} == {
        "market-regime", "premarket-scan", "catalyst-research", "opportunity-ranking", "event-calendar",
        "eligibility"}
    assert "pipeline-audit" in service.AGENT_SKILLS
    assert ("pipeline-audit", "16:30") in [(e.skill, e.at_et) for e in service.parse_schedule()]


async def test_migration_13_creates_issue_table(db):
    assert LATEST_SCHEMA_VERSION >= 13     # 14 = experiment loop (PR #8)
    cols = {r[0] for r in await db.run_async(
        lambda: db._db.execute("DESCRIBE agent_finding_issues").fetchall())}
    assert {"finding_id", "issue_url", "issue_number", "state", "state_reason", "filed_by"} <= cols


# ── MCP end-to-end ───────────────────────────────────────────────────────────

async def _seed_regime(client, rec_id: str = REC, **metrics) -> None:
    body = _intel(rec_id, source_type="PUBLIC_OBSERVATION", environment="public",
                  metrics={"opening_gap_pct": -0.42, "prev_close": 601.25, **metrics})
    body["context"] = {**body["context"], "session_date": SESSION}
    r = await client.post("/v1/intelligence", json=body, headers=H(PIPE_TOK))
    assert r.status_code == 201, r.text


async def test_audit_publishes_defects_grounded_in_record_reads(db, client):
    await _seed_regime(client)
    run_id = await _activate("agr_audit0000001", skill="pipeline-audit")
    async with mcp_session(HERMES_TOK) as sess:
        ev = (await sess.call_tool("get_intelligence", {"intelligence_id": REC})).structured_content["evidence_id"]
        res = await sess.call_tool("publish_advisory_analysis", {
            "summary": "Audit of the regime record: one defect.",
            "checks": [{"check": "opening-gap sign", "record_ids": [REC], "outcome": "defect", "grounded_in": [ev]}],
            "defects": [_defect(statement="Opening gap -0.42% is negative although prior close 601.25 is "
                                          "below the open", expected="a positive gap", observed="-0.42%",
                                grounded_in=[ev])]})
        assert not res.is_error, res.content
        out = res.structured_content
    assert out["environment"] == "public" and out["skill_name"] == "pipeline-audit"
    rec = (await client.get(f"/v1/intelligence/{out['id']}", headers=H(READ_TOK))).json()
    assert rec["typed_output"]["analysis_kind"] == "PIPELINE_AUDIT"
    assert rec["typed_output"]["reviewed_record_ids"] == [REC]          # added from the defect/check
    [f] = await AgentFindingsRepo(db).list(kind="defect")
    assert f["run_id"] == run_id and f["details"]["severity"] == "high" and f["details"]["record_ids"] == [REC]
    assert f["environment"] == "public" and f["grounded_in"] == [ev]


async def test_audit_refuses_unread_records_ungrounded_numbers_and_wrong_kind(db, client):
    await _seed_regime(client)
    await _activate("agr_audit0000002", skill="pipeline-audit")
    async with mcp_session(HERMES_TOK) as sess:
        ev_list = (await sess.call_tool("list_intelligence", {
            "session_date": SESSION, "skill_name": "market-regime", "include_expired": True})).structured_content[
            "evidence_id"]
        # judged a record without reading it in full
        res = await sess.call_tool("publish_advisory_analysis", {
            "summary": "Audit.", "checks": [{"check": "gap", "record_ids": [REC], "outcome": "pass",
                                             "grounded_in": [ev_list]}]})
        assert res.is_error and "must be read in this run" in res.content[0].text
        ev = (await sess.call_tool("get_intelligence", {"intelligence_id": REC})).structured_content["evidence_id"]
        # a number that is not in the cited evidence
        res = await sess.call_tool("publish_advisory_analysis", {
            "summary": "Audit.", "checks": [{"check": "gap", "record_ids": [REC], "outcome": "defect",
                                             "grounded_in": [ev]}],
            "defects": [_defect(observed="gap of 9.99%", grounded_in=[ev])]})
        assert res.is_error and "9.99" in res.content[0].text
        # a performed check without evidence
        res = await sess.call_tool("publish_advisory_analysis", {
            "summary": "Audit.", "checks": [{"check": "gap", "record_ids": [REC], "outcome": "pass"}]})
        assert res.is_error and "empty grounded_in" in res.content[0].text
    await AgentRunRepo(db).finish("agr_audit0000002", status="completed")
    await _activate("agr_audit0000003", skill="regime-review")
    async with mcp_session(HERMES_TOK) as sess:
        res = await sess.call_tool("publish_advisory_analysis", {"summary": "x", "defects": [_defect()]})
        assert res.is_error and "only accepted for the audit kinds PIPELINE_AUDIT / PREMARKET_CHECK" in res.content[0].text


async def test_list_intelligence_include_superseded_passthrough(db, client):
    await _seed_regime(client)
    body = _intel(f"{REC}-open", source_type="PUBLIC_OBSERVATION", environment="public", supersedes_id=REC)
    body["context"] = {**body["context"], "session_date": SESSION}
    assert (await client.post("/v1/intelligence", json=body, headers=H(PIPE_TOK))).status_code == 201
    await _activate("agr_audit0000004", skill="pipeline-audit")
    async with mcp_session(HERMES_TOK) as sess:
        args = {"session_date": SESSION, "skill_name": "market-regime", "include_expired": True}
        cur = (await sess.call_tool("list_intelligence", args)).structured_content
        both = (await sess.call_tool("list_intelligence", {**args, "include_superseded": True})).structured_content
    assert [i["intelligence_id"] for i in cur["items"]] == [f"{REC}-open"]
    assert {i["intelligence_id"] for i in both["items"]} == {REC, f"{REC}-open"}


async def test_audit_no_op_needs_all_six_zero_reads(db, client):
    run_id = await _activate("agr_audit0000005", skill="pipeline-audit")
    skills = ["market-regime", "premarket-scan", "catalyst-research", "opportunity-ranking", "event-calendar",
              "eligibility"]
    async with mcp_session(HERMES_TOK) as sess:
        ids = [(await sess.call_tool("list_intelligence", {
            "session_date": SESSION, "skill_name": s, "include_expired": True})).structured_content["evidence_id"]
            for s in skills]
        res = await sess.call_tool("report_no_op", {"reason": "nothing", "evidence_ids": ids[:5]})
        assert res.is_error and "eligibility" in res.content[0].text
        res = await sess.call_tool("report_no_op", {"reason": "no deterministic records", "evidence_ids": ids})
        assert not res.is_error, res.content
    assert (await AgentRunRepo(db).get(run_id))["outcome"] == "no_op"


# ── automatic escalation ─────────────────────────────────────────────────────

async def _defect_finding(db, *, run_id="agr_escal0000001", verified=True, severity="high",
                          environment="public", statement="Gap sign wrong", ev_payload=None, **defect_over) -> str:
    from alt_agi.agent_tier.evidence import ledger
    runs = AgentRunRepo(db)
    if await runs.get(run_id) is None:
        await runs.create(run_id=run_id, skill="pipeline-audit", trigger="schedule", args={},
                          session_date=SESSION, requested_by="scheduler")
        await runs.finish(run_id, status="completed", verified=verified)
    entry = await ledger().record(
        run_id=run_id, tool="get_intelligence", args={"intelligence_id": REC},
        payload=ev_payload or {"intelligence_id": REC, "context": {"source_type": "PUBLIC_OBSERVATION"}},
        source="alt-agi:intelligence", source_reference=REC,
        as_of=datetime(2026, 12, 15, 13, tzinfo=timezone.utc), known_at=datetime(2026, 12, 15, 13, tzinfo=timezone.utc))
    await AgentFindingsRepo(db).record_from_advisory(
        intelligence_id=f"{run_id}-adv", run_id=run_id, skill="pipeline-audit", session_date=SESSION,
        strategy_id="ALT-ORB-01", environment=environment,
        typed_output={"defects": [_defect(**{"statement": statement, "severity": severity,
                                             "expected": "@everyone positive", "grounded_in": [entry["evidence_id"]],
                                             **defect_over})]})
    rows = [f for f in await AgentFindingsRepo(db).list(kind="defect") if f["statement"] == statement]
    return rows[0]["finding_id"]


async def test_escalations_eligibility_and_rendering(db, client):
    fid = await _defect_finding(db)
    await _defect_finding(db, run_id="agr_escal0000002", verified=False, statement="unverified run defect")
    await _defect_finding(db, run_id="agr_escal0000003", severity="medium", statement="medium defect")
    await _defect_finding(db, run_id="agr_escal0000004", environment="paper", statement="paper defect")
    for tok in (HERMES_TOK, READ_TOK):
        assert (await client.get("/v1/agent/findings/escalations", headers=H(tok))).status_code == 403
    r = await client.get("/v1/agent/findings/escalations", headers=H(FILER_TOK))
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["enabled"] and data["severities"] == ["blocker", "high"] and data["environments"] == ["public"]
    [item] = data["items"]
    assert item["finding_id"] == fid and item["labels"] == ["agent-finding", "severity:high"]
    assert item["marker"] == f"<!-- alt-agi-finding: {fid} -->" and item["body"].startswith(item["marker"])
    body = item["body"]
    assert "alt-agi:intelligence" in body and f"GET /v1/intelligence/{REC}" in body
    assert "agr_escal0000001" in body and "verified: True" in body
    assert "@​everyone" in body and "@everyone" not in body          # mentions neutralised
    # admin may read too; empty severities disables escalation
    assert (await client.get("/v1/agent/findings/escalations", headers=H(ADMIN_TOK))).json()["count"] == 1
    settings.AGENT_AUTO_ESCALATE_SEVERITIES = ""
    off = (await client.get("/v1/agent/findings/escalations", headers=H(FILER_TOK))).json()
    assert {k: off[k] for k in ("enabled", "severities", "environments", "items", "count")} == {
        "enabled": False, "severities": [], "environments": ["public"], "items": [], "count": 0}


async def test_mixed_audit_only_public_defect_escalates_and_body_leaks_no_paper_data(db, client):
    """An audit citing the PAPER ranking is a paper record (conservative), but its
    regime-only defect is public and escalation-eligible; the paper defect is not, and the
    public issue body carries no paper record id, value or the paper advisory record id."""
    await _seed_regime(client)
    paper_rec = f"opportunity-ranking-{SESSION}-ALT-ORB-01-paperdigest0001"
    body = _intel(paper_rec, skill_name="opportunity-ranking", metrics={"top_score": 77.31})
    body["context"] = {**body["context"], "session_date": SESSION}
    r = await client.post("/v1/intelligence", json=body, headers=H(PIPE_TOK))
    assert r.status_code == 201, r.text
    run_id = await _activate("agr_mixaudit00001", skill="pipeline-audit")
    async with mcp_session(HERMES_TOK) as sess:
        ev_pub = (await sess.call_tool("get_intelligence", {"intelligence_id": REC})).structured_content["evidence_id"]
        ev_pap = (await sess.call_tool("get_intelligence", {"intelligence_id": paper_rec})).structured_content[
            "evidence_id"]
        res = await sess.call_tool("publish_advisory_analysis", {
            "summary": "Audit of regime and ranking: two defects.",
            "checks": [{"check": "opening-gap sign", "record_ids": [REC], "outcome": "defect", "grounded_in": [ev_pub]},
                       {"check": "ranking score bound", "record_ids": [paper_rec], "outcome": "defect",
                        "grounded_in": [ev_pap]}],
            "defects": [
                _defect(statement="Opening gap -0.42% is negative although prior close 601.25 is below the open",
                        expected="a positive gap", observed="-0.42%", grounded_in=[ev_pub]),
                _defect(statement="Ranking top score 77.31 exceeds the configured cap", record_ids=[paper_rec],
                        check="ranking score bound", expected="a capped score", observed="77.31",
                        fix_area="analytics/ranking.py", grounded_in=[ev_pap])]})
        assert not res.is_error, res.content
        out = res.structured_content
    assert out["environment"] == "paper"                     # record-level scope stays conservative
    envs = {f["details"]["record_ids"][0]: f["environment"] for f in await AgentFindingsRepo(db).list(kind="defect")}
    assert envs == {REC: "public", paper_rec: "paper"}
    service.state().active = None
    await AgentRunRepo(db).finish(run_id, status="completed", verified=True)
    data = (await client.get("/v1/agent/findings/escalations", headers=H(FILER_TOK))).json()
    [item] = data["items"]
    assert item["environment"] == "public" and item["record_ids"] == [REC]
    issue = item["body"] + item["title"]
    assert REC in issue and ev_pub in issue
    assert paper_rec not in issue and ev_pap not in issue and "77.31" not in issue
    assert out["id"] not in issue and "(non-public record withheld)" in issue
    # the run read paper data: no agent free text at all, only server-rendered public parts
    assert item["redacted"] is True
    for text in ("Opening gap", "-0.42", "601.25", "opening-gap sign", "positive gap", "deterministic.py"):
        assert text not in issue, text
    assert item["title"] == f"[agent-finding][high] pipeline-audit defect in market-regime: {REC}"
    assert f"GET /v1/agent/findings/{item['finding_id']}" in issue


async def _mixed_audit_defect(db, client, run_id: str, **regime_defect) -> list[dict]:
    """Mixed audit (public regime + paper ranking naming NVDA); one regime-cited defect."""
    await _seed_regime(client)
    paper_rec = f"opportunity-ranking-{SESSION}-ALT-ORB-01-paperdigest0002"
    body = _intel(paper_rec, skill_name="opportunity-ranking", summary="Top paper candidate NVDA")
    body["context"] = {**body["context"], "session_date": SESSION}
    r = await client.post("/v1/intelligence", json=body, headers=H(PIPE_TOK))
    assert r.status_code == 201, r.text
    await _activate(run_id, skill="pipeline-audit")
    async with mcp_session(HERMES_TOK) as sess:
        ev_pub = (await sess.call_tool("get_intelligence", {"intelligence_id": REC})).structured_content["evidence_id"]
        ev_pap = (await sess.call_tool("get_intelligence", {"intelligence_id": paper_rec})).structured_content[
            "evidence_id"]
        defect = _defect(statement="Opening gap sign is wrong", expected="a positive gap",
                         observed="a negative gap", grounded_in=[ev_pub])
        defect.update({k: (v.replace("{paper_rec}", paper_rec) if isinstance(v, str) else v)
                       for k, v in regime_defect.items()})
        res = await sess.call_tool("publish_advisory_analysis", {
            "summary": "Audit of regime and ranking.",
            "checks": [{"check": "opening-gap sign", "record_ids": [REC], "outcome": "defect", "grounded_in": [ev_pub]},
                       {"check": "ranking read", "record_ids": [paper_rec], "outcome": "pass",
                        "grounded_in": [ev_pap]}],
            "defects": [defect]})
        assert not res.is_error, res.content
    service.state().active = None
    await AgentRunRepo(db).finish(run_id, status="completed", verified=True)
    return await AgentFindingsRepo(db).list(kind="defect")


async def test_public_defect_naming_a_paper_record_id_is_not_escalated(db, client):
    [f] = await _mixed_audit_defect(db, client, "agr_leak00000001",
                                    statement="Opening gap sign is wrong; compare {paper_rec}")
    assert f["environment"] == "paper"
    assert (await client.get("/v1/agent/findings/escalations", headers=H(FILER_TOK))).json()["items"] == []


@pytest.mark.parametrize("field", ["check", "fix_area"])
async def test_public_defect_naming_a_paper_symbol_is_not_escalated(db, client, field):
    [f] = await _mixed_audit_defect(db, client, f"agr_leaksym{field[:4]}01", **{field: "NVDA position sizing"})
    assert f["environment"] == "paper"
    assert (await client.get("/v1/agent/findings/escalations", headers=H(FILER_TOK))).json()["items"] == []


async def test_clean_public_defect_of_mixed_run_escalates_redacted(db, client):
    [f] = await _mixed_audit_defect(db, client, "agr_leakclean001")
    assert f["environment"] == "public"
    [item] = (await client.get("/v1/agent/findings/escalations", headers=H(FILER_TOK))).json()["items"]
    assert item["redacted"] and "Opening gap sign" not in item["body"] + item["title"]
    assert "NVDA" not in item["body"] + item["title"]


async def test_pure_public_audit_run_renders_agent_text(db, client):
    await _seed_regime(client)
    run_id = await _activate("agr_purepublic01", skill="pipeline-audit")
    async with mcp_session(HERMES_TOK) as sess:
        ev = (await sess.call_tool("get_intelligence", {"intelligence_id": REC})).structured_content["evidence_id"]
        res = await sess.call_tool("publish_advisory_analysis", {
            "summary": "Audit of the regime record.",
            "checks": [{"check": "opening-gap sign", "record_ids": [REC], "outcome": "defect", "grounded_in": [ev]}],
            "defects": [_defect(statement="Opening gap sign is wrong", expected="a positive gap",
                                observed="a negative gap", grounded_in=[ev])]})
        assert not res.is_error, res.content
    service.state().active = None
    await AgentRunRepo(db).finish(run_id, status="completed", verified=True)
    [item] = (await client.get("/v1/agent/findings/escalations", headers=H(FILER_TOK))).json()["items"]
    assert item["redacted"] is False
    assert "> Opening gap sign is wrong" in item["body"] and "opening-gap sign" in item["title"]
    assert "pipeline/deterministic.py previous close" in item["body"]


async def test_public_defect_render_withholds_non_public_evidence(db, client):
    """Defence in depth: a finding stored as public whose evidence is not public data
    never renders that evidence or the records it names."""
    fid = await _defect_finding(db, ev_payload={"intelligence_id": REC,
                                                "context": {"source_type": "PAPER_ACTUAL"}, "x": 55.5})
    [item] = (await client.get("/v1/agent/findings/escalations", headers=H(FILER_TOK))).json()["items"]
    assert item["finding_id"] == fid
    assert f"GET /v1/intelligence/{REC}" not in item["body"] and "alt-agi:intelligence" not in item["body"]
    assert "non-public evidence withheld" in item["body"] and item["record_ids"] == []


async def test_issue_filed_is_idempotent_audited_and_state_sync_settles_finding(db, client):
    fid = await _defect_finding(db)
    url = "https://github.com/rrbanda/alt-agi/issues/42"
    assert (await client.post(f"/v1/agent/findings/{fid}/issue-filed", json={"issue_url": url, "issue_number": 42},
                              headers=H(HERMES_TOK))).status_code == 403
    assert (await client.post(f"/v1/agent/findings/{fid}/issue-filed", json={"issue_url": url, "issue_number": 7},
                              headers=H(FILER_TOK))).status_code == 422
    r = await client.post(f"/v1/agent/findings/{fid}/issue-filed", json={"issue_url": url, "issue_number": 42},
                          headers=H(FILER_TOK))
    assert r.status_code == 200 and r.json()["created"] is True
    assert r.json()["finding"]["status"] == "escalated" and r.json()["finding"]["actioned_ref"] == url
    again = await client.post(f"/v1/agent/findings/{fid}/issue-filed", json={"issue_url": url, "issue_number": 42},
                              headers=H(FILER_TOK))
    assert again.status_code == 200 and again.json()["created"] is False
    other = await client.post(f"/v1/agent/findings/{fid}/issue-filed",
                              json={"issue_url": "https://github.com/rrbanda/alt-agi/issues/43", "issue_number": 43},
                              headers=H(FILER_TOK))
    assert other.status_code == 409
    assert (await client.get("/v1/agent/findings/escalations", headers=H(FILER_TOK))).json()["count"] == 0
    got = (await client.get(f"/v1/agent/findings/{fid}", headers=H(READ_TOK))).json()
    assert got["issue"]["issue_number"] == 42
    # state sync: closed as completed → confirmed; reopened → escalated; not planned → rejected
    async def state(s, reason):
        r = await client.post(f"/v1/agent/findings/{fid}/issue-state", json={"state": s, "state_reason": reason},
                              headers=H(FILER_TOK))
        assert r.status_code == 200, r.text
        return r.json()["finding"]["status"]
    assert await state("closed", "completed") == "confirmed"
    assert await state("open", "reopened") == "escalated"
    assert await state("closed", "not_planned") == "rejected"
    assert await state("closed", "duplicate") == "rejected"
    audit = (await client.get("/v1/audit/admin", headers=H(ADMIN_TOK))).json()["items"]
    filer_rows = [a for a in audit if a["actor"] == "issue-filer"]
    assert {a["status_code"] for a in filer_rows} >= {200, 409} and len(filer_rows) >= 7
    assert all(FILER_TOK not in json.dumps(a) for a in audit)
    # no issue recorded → 404; a non-defect finding cannot be filed
    fid2 = await _defect_finding(db, run_id="agr_escal0000009", statement="second defect")
    assert (await client.post(f"/v1/agent/findings/{fid2}/issue-state", json={"state": "closed"},
                              headers=H(FILER_TOK))).status_code == 404
    await AgentFindingsRepo(db).record_from_advisory(
        intelligence_id="x-adv", run_id="agr_escal0000009", skill="pipeline-audit", session_date=SESSION,
        strategy_id="ALT-ORB-01", environment="public",
        typed_output={"disagreements": [{"statement": "an opinion", "grounded_in": ["ev_x"]}]})
    [dis] = await AgentFindingsRepo(db).list(kind="disagreement")
    assert (await client.post(f"/v1/agent/findings/{dis['finding_id']}/issue-filed",
                              json={"issue_url": url, "issue_number": 42}, headers=H(FILER_TOK))).status_code == 422


async def test_escalations_daily_cap_orders_by_severity_then_age(db, client, monkeypatch):
    monkeypatch.setattr(settings, "AGENT_MAX_ESCALATIONS_PER_DAY", 3)
    fids = []
    for i, sev in enumerate(["high", "high", "blocker", "high", "blocker"]):
        fids.append(await _defect_finding(db, run_id="agr_cap000000001", severity=sev, statement=f"defect {chr(97 + i)}",
                                          record_ids=[f"rec-{i}"], check=f"check {chr(97 + i)}"))
    data = (await client.get("/v1/agent/findings/escalations", params={"limit": 100}, headers=H(FILER_TOK))).json()
    assert [it["finding_id"] for it in data["items"]] == [fids[2], fids[4], fids[0]]   # blockers first, then oldest
    assert data["max_per_day"] == 3 and data["filed_today"] == 0 and data["remaining_today"] == 3
    assert data["held_by_daily_cap"] == 2
    # issues already recorded today (ET) count against the cap
    for n, fid in enumerate(fids[2:4], start=1):
        assert (await client.post(f"/v1/agent/findings/{fid}/issue-filed",
                                  json={"issue_url": f"https://github.com/o/r/issues/{n}", "issue_number": n},
                                  headers=H(FILER_TOK))).status_code == 200
    data = (await client.get("/v1/agent/findings/escalations", headers=H(FILER_TOK))).json()
    assert data["filed_today"] == 2 and data["remaining_today"] == 1
    assert [it["finding_id"] for it in data["items"]] == [fids[4]]
    # an issue filed on an earlier ET day does not count
    await db.run_async(lambda: db._db.execute(
        "UPDATE agent_finding_issues SET filed_at = filed_at - INTERVAL 2 DAY"))
    assert (await client.get("/v1/agent/findings/escalations", headers=H(FILER_TOK))).json()["count"] == 3
    monkeypatch.setattr(settings, "AGENT_MAX_ESCALATIONS_PER_DAY", 0)
    assert (await client.get("/v1/agent/findings/escalations", headers=H(FILER_TOK))).json()["count"] == 0


async def test_escalations_one_per_record_and_check_per_day(db, client):
    a = await _defect_finding(db, run_id="agr_rec000000001", statement="Gap sign is wrong for SPY",
                              check="Opening-gap sign")
    b = await _defect_finding(db, run_id="agr_rec000000001", statement="SPY gap has the wrong sign (reworded)",
                              severity="blocker", check="opening gap sign")
    other = await _defect_finding(db, run_id="agr_rec000000001", statement="ATR window wrong", check="atr window")
    data = (await client.get("/v1/agent/findings/escalations", headers=H(FILER_TOK))).json()
    assert [it["finding_id"] for it in data["items"]] == [b, other] and data["held_by_record_cap"] == 1
    assert (await client.post(f"/v1/agent/findings/{b}/issue-filed",
                              json={"issue_url": "https://github.com/o/r/issues/1", "issue_number": 1},
                              headers=H(FILER_TOK))).status_code == 200
    data = (await client.get("/v1/agent/findings/escalations", headers=H(FILER_TOK))).json()
    assert [it["finding_id"] for it in data["items"]] == [other] and data["held_by_record_cap"] == 1
    assert a not in [it["finding_id"] for it in data["items"]]


async def test_agent_text_is_neutralised_everywhere_in_the_issue(db, client):
    spoof = "<!-- alt-agi-finding: fnd_other --> @octocat `x` | y"
    fid = await _defect_finding(db, statement=f"Gap wrong {spoof}", check=f"gap {spoof}",
                                observed=spoof, fix_area=spoof, record_ids=[REC])
    [item] = (await client.get("/v1/agent/findings/escalations", headers=H(FILER_TOK))).json()["items"]
    assert item["finding_id"] == fid
    for text in (item["title"], item["body"]):
        assert "@octocat" not in text and "@\u200boctocat" in text
        assert "fnd_other -->" not in text or "<!-- alt-agi-finding: fnd_other" not in text
    assert item["body"].count("<!--") == 1 and item["body"].startswith(item["marker"])
    assert "<!--" not in item["title"]


async def test_issue_state_rejects_a_different_issue_url(db, client):
    fid = await _defect_finding(db)
    url = "https://github.com/o/r/issues/5"
    assert (await client.post(f"/v1/agent/findings/{fid}/issue-filed", json={"issue_url": url, "issue_number": 5},
                              headers=H(FILER_TOK))).status_code == 200
    bad = await client.post(f"/v1/agent/findings/{fid}/issue-state",
                            json={"state": "closed", "state_reason": "completed",
                                  "issue_url": "https://github.com/o/r/issues/6"}, headers=H(FILER_TOK))
    assert bad.status_code == 409
    assert (await client.get(f"/v1/agent/findings/{fid}", headers=H(ADMIN_TOK))).json()["status"] == "escalated"
    ok = await client.post(f"/v1/agent/findings/{fid}/issue-state",
                           json={"state": "closed", "state_reason": "completed", "issue_url": url},
                           headers=H(FILER_TOK))
    assert ok.status_code == 200 and ok.json()["finding"]["status"] == "confirmed"


# ── autonomous value verdict ─────────────────────────────────────────────────

async def _backdate(db, run_id: str, when: datetime) -> None:
    await db.run_async(lambda: db._db.execute("UPDATE agent_runs SET started_at=? WHERE run_id=?", [when, run_id]))


async def _confirmed_defects(db, n: int, *, run_id="agr_value0000001") -> None:
    """n defects the owner confirmed after review (spec 0021: the only confirmation that counts)."""
    for i in range(n):
        fid = await _defect_finding(db, run_id=run_id, statement=f"defect number {chr(97 + i)}")
        await AgentFindingsRepo(db).review(fid, verdict="confirmed", note="checked", reviewer="operator",
                                           actioned_ref=None)


async def _issue_closed_defects(db, n: int, *, run_id="agr_value0000001") -> None:
    """n defects whose auto-filed issue was closed as completed (e.g. by merging the agents' own fix)."""
    for i in range(n):
        fid = await _defect_finding(db, run_id=run_id, statement=f"closed defect {chr(97 + i)}")
        repo = AgentFindingsRepo(db)
        await repo.record_issue(fid, issue_url=f"https://github.com/o/r/issues/{i + 1}", issue_number=i + 1,
                                filed_by="issue-filer")
        await repo.apply_issue_state(fid, state="closed", state_reason="completed", updated_by="issue-filer")


async def test_verdict_collecting_without_runs_and_during_window(db):
    v = await value_verdict()
    assert v["verdict"] == "COLLECTING" and v["start_date"] is None and "no verified scheduled run" in v["reason"]
    await _confirmed_defects(db, 3)
    await _backdate(db, "agr_value0000001", datetime(2026, 12, 1, 21, tzinfo=timezone.utc))
    v = await value_verdict(datetime(2026, 12, 16, 22, tzinfo=timezone.utc))
    assert v["start_date"] == "2026-12-01" and v["start_source"] == "first verified scheduled run"
    assert v["trading_days"] == 12 and v["verdict"] == "COLLECTING"


async def test_verdict_start_date_is_persisted_and_survives_run_purge(db, monkeypatch):
    """The derived window start is stored in metadata the first time: purging the first
    agent runs (90-day retention) must not move it forward. An explicit config value wins."""
    await _confirmed_defects(db, 1)
    await _backdate(db, "agr_value0000001", datetime(2026, 12, 1, 21, tzinfo=timezone.utc))
    now = datetime(2026, 12, 16, 22, tzinfo=timezone.utc)
    assert (await value_verdict(now))["start_date"] == "2026-12-01"
    stored = await db.run_async(lambda: db._db.execute(
        "SELECT value FROM metadata WHERE key='agent_value_start_date'").fetchone())
    assert stored == ("2026-12-01",)
    # a later verified scheduled run remains; the first one is purged
    runs = AgentRunRepo(db)
    await runs.create(run_id="agr_value0000002", skill="pipeline-audit", trigger="schedule", args={},
                      session_date=SESSION, requested_by="scheduler")
    await runs.finish("agr_value0000002", status="completed", verified=True)
    await db.run_async(lambda: db._db.execute("DELETE FROM agent_runs WHERE run_id='agr_value0000001'"))
    v = await value_verdict(now)
    assert v["start_date"] == "2026-12-01" and v["start_source"] == "first verified scheduled run"
    monkeypatch.setattr(settings, "AGENT_VALUE_START_DATE", "2026-12-08")
    v = await value_verdict(now)
    assert v["start_date"] == "2026-12-08" and v["start_source"] == "ALT_AGI_AGENT_VALUE_START_DATE"


async def test_verdict_value_shown_and_no_value_yet(db, monkeypatch):
    await _confirmed_defects(db, 3)
    # a non-defect opinion and an open defect never count as value
    await AgentFindingsRepo(db).record_from_advisory(
        intelligence_id="op", run_id="agr_value0000001", skill="pipeline-audit", session_date=SESSION,
        strategy_id="ALT-ORB-01", environment="public",
        typed_output={"hypotheses": [{"statement": "an idea", "grounded_in": ["ev_x"]}]})
    await _defect_finding(db, run_id="agr_value0000001", statement="still open defect")
    monkeypatch.setattr(settings, "AGENT_VALUE_START_DATE", "2026-10-01")
    now = datetime(2026, 12, 16, 22, tzinfo=timezone.utc)
    await _backdate(db, "agr_value0000001", datetime(2026, 12, 2, 21, tzinfo=timezone.utc))
    v = await value_verdict(now)
    o = v["overall"]
    assert v["start_source"] == "ALT_AGI_AGENT_VALUE_START_DATE" and v["trading_days"] >= 28
    assert o["confirmed_defects"] == 3 and o["findings"]["defects"] == {
        "open": 1, "escalated": 0, "confirmed": 3, "rejected": 0}
    assert o["findings"]["informational"] == 1 and o["verified_rate"] == 1.0
    # experiment lifecycle deployed (PR #8): no evaluated experiments → 0, not null
    assert o["experiments"]["experiments_evaluated"] == 0 and o["experiments"]["experiments_improved"] == 0
    assert v["verdict"] == "VALUE_SHOWN" and v["recommendation"] is None
    assert v["per_skill"]["pipeline-audit"]["verified"] == 1
    monkeypatch.setattr(settings, "AGENT_VALUE_MIN_CONFIRMED", 4)
    v = await value_verdict(now)
    assert v["verdict"] == "NO_VALUE_YET" and "ALT_AGI_AGENT_REQUIRED=false" in v["recommendation"]
    # rejected closures do not count; a low verified rate blocks VALUE_SHOWN
    monkeypatch.setattr(settings, "AGENT_VALUE_MIN_CONFIRMED", 3)
    runs = AgentRunRepo(db)
    for i in range(2):
        await runs.create(run_id=f"agr_failed00000{i}", skill="pipeline-audit", trigger="schedule", args={},
                          session_date=SESSION, requested_by="scheduler")
        await runs.finish(f"agr_failed00000{i}", status="failed", verified=False)
    v = await value_verdict(now)
    assert v["overall"]["verified_rate"] < 0.8 and v["verdict"] == "NO_VALUE_YET"


async def test_value_endpoint_carries_verdict_and_metrics(db, client, monkeypatch):
    from alt_agi import observability as obs
    await _defect_finding(db)
    r = await client.get("/v1/agent/value", headers=H(READ_TOK))
    assert r.status_code == 200 and r.json()["verdict"]["verdict"] in ("COLLECTING", "VALUE_SHOWN", "NO_VALUE_YET")
    monkeypatch.setattr(settings, "AGENT_VALUE_START_DATE", "not-a-date")
    assert "not YYYY-MM-DD" in (await client.get("/v1/agent/value", headers=H(READ_TOK))).json()["verdict"]["error"]
    monkeypatch.setattr(settings, "AGENT_VALUE_START_DATE", "")
    monkeypatch.setattr(service, "schedule_state", _raise_value_error)
    await refresh_metrics(datetime(2026, 12, 15, 17, 0, tzinfo=ET))
    assert obs.AGENT_ESCALATIONS_PENDING._value.get() == 1
    assert obs.AGENT_VALUE_VERDICT.labels(verdict="COLLECTING")._value.get() in (0, 1)


async def _raise_value_error(*_a, **_kw):
    raise ValueError("no schedule")


async def test_experiment_outcomes_hook_is_a_tolerant_import(db, monkeypatch):
    import sys
    import types
    # this branch: alt_agi.storage.experiments_eval does not exist → null, never inferred
    monkeypatch.setitem(sys.modules, "alt_agi.storage.experiments_eval", None)
    out = await experiment_outcomes(db)
    assert out["experiments_evaluated"] is None and out["experiments_improved"] is None
    # after PR #8 merges: the hook calls experiment_outcome_counts(db)
    fake = types.ModuleType("alt_agi.storage.experiments_eval")

    async def experiment_outcome_counts(_db):
        assert _db is db
        return {"evaluated": 4, "improved": 1, "provisional_improved": 2}
    fake.experiment_outcome_counts = experiment_outcome_counts
    monkeypatch.setitem(sys.modules, "alt_agi.storage.experiments_eval", fake)
    out = await experiment_outcomes(db)
    assert out["experiments_evaluated"] == 4 and out["experiments_improved"] == 1


async def test_only_human_reviews_confirm_issue_closures_never_do(db, client):
    """Spec 0021 (reverses the earlier rule): a GitHub close synced by the issue filer never confirms a
    defect; the owner's / an operator's review does."""
    fid = await _defect_finding(db, run_id="agr_admin0000001", statement="admin confirmed defect")
    await _defect_finding(db, run_id="agr_admin0000001", statement="admin actioned defect")
    await _issue_closed_defects(db, 1)                    # closed as completed: not a confirmation
    repo = AgentFindingsRepo(db)
    await repo.review(fid, verdict="confirmed", note="looks right", reviewer="admin", actioned_ref=None)
    other = [f for f in await repo.list(kind="defect") if f["statement"] == "admin actioned defect"][0]
    await repo.review(other["finding_id"], verdict="actioned", note="fixed", reviewer="admin",
                      actioned_ref="https://github.com/o/r/pull/1")
    v = await value_verdict(datetime.now(timezone.utc) + timedelta(days=1))
    f = v["overall"]["findings"]
    assert f["defects"]["confirmed"] == 2 and v["overall"]["confirmed_defects"] == 2
    assert f["admin_reviewed"]["confirmed"] == 1 and f["admin_reviewed"]["actioned"] == 1


async def test_record_issue_is_atomic(db, monkeypatch):
    from alt_agi.storage import agent_findings as af
    fid = await _defect_finding(db, statement="atomic defect")

    class Boom(Exception):
        pass

    def flaky_execute_wrapper(fn):
        def run(conn):
            class Proxy:
                def execute(self, sql, *a):
                    if sql.startswith("UPDATE agent_findings"):
                        raise Boom("update failed")
                    return conn.execute(sql, *a)
            return fn(Proxy())
        return run
    real_atomic = af._atomic
    monkeypatch.setattr(af, "_atomic", lambda conn, fn: real_atomic(conn, flaky_execute_wrapper(fn)))
    with pytest.raises(Boom):
        await AgentFindingsRepo(db).record_issue(fid, issue_url="https://github.com/o/r/issues/3", issue_number=3,
                                                 filed_by="issue-filer")
    assert await AgentFindingsRepo(db).get_issue(fid) is None          # INSERT rolled back
    assert (await AgentFindingsRepo(db).get(fid))["status"] == "open"


async def test_verdict_respects_token_environments(db, client):
    await _confirmed_defects(db, 1)
    await _defect_finding(db, run_id="agr_escal0000010", environment="live", statement="live defect")
    v = await value_verdict(datetime.now(timezone.utc) + timedelta(days=1), environments=frozenset({"paper"}))
    kinds = v["overall"]["findings"]["defects"]
    assert sum(kinds.values()) == 1     # the live finding is invisible to a paper-only token
