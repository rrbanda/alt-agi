"""Premarket check: a Hermes-cron-started run that audits the premarket records before the
open with the audit contract (checks / defects), as kind PREMARKET_CHECK."""

from __future__ import annotations

from alt_agi.agent_tier.skill_outputs import spec_for
from alt_agi.contracts.advisory import AUDIT_KINDS, AdvisoryKind
from alt_agi.ops.hermes_cron import load_jobs
from alt_agi.storage.agent_findings import AgentFindingsRepo
from tests.integration.test_agent_tier import (  # noqa: F401 — fixtures
    HERMES_TOK,
    READ_TOK,
    H,
    auth_on,
    client,
    db,
    mcp_session,
)
from tests.integration.test_pipeline_audit import REC, SESSION, _defect, _seed_regime


def test_spec_kind_and_cron_job():
    assert spec_for("premarket-check").kinds == ("PREMARKET_CHECK",) and spec_for("premarket-check").scope == "public"
    assert AdvisoryKind.PREMARKET_CHECK in AUDIT_KINDS
    [job] = [j for j in load_jobs() if j.skills[0] == "premarket-check"]
    assert job.schedule == "50 8 * * 1-5" and not job.event_only


async def test_premarket_run_publishes_defects_and_verifies(db, client):
    await _seed_regime(client)
    async with mcp_session(HERMES_TOK) as sess:
        begun = await sess.call_tool("begin_run", {"skill": "premarket-check", "session_date": SESSION})
        assert not begun.is_error, begun.content
        ev = (await sess.call_tool("get_intelligence", {"intelligence_id": REC})).structured_content["evidence_id"]
        res = await sess.call_tool("publish_advisory_analysis", {
            "analysis_kind": "PREMARKET_CHECK",
            "summary": "Check the regime's gap sign before 09:25 ET.",
            "checks": [{"check": "opening-gap sign", "record_ids": [REC], "outcome": "defect", "grounded_in": [ev]}],
            "defects": [_defect(statement="Opening gap -0.42% is negative although prior close 601.25 is "
                                          "below the open", expected="a positive gap", observed="-0.42%",
                                grounded_in=[ev])],
        })
        assert not res.is_error, res.content
        out = res.structured_content
        end = (await sess.call_tool("end_run", {})).structured_content
    assert end["verified"] is True and end["outcome"] == "published"
    rec = (await client.get(f"/v1/intelligence/{out['id']}", headers=H(READ_TOK))).json()
    assert rec["typed_output"]["analysis_kind"] == "PREMARKET_CHECK" and rec["typed_output"]["defects"]
    [finding] = await AgentFindingsRepo(db).list(kind="defect")
    assert finding["skill"] == "premarket-check" and finding["environment"] == "public"


async def test_premarket_check_requires_a_performed_check(db, client):
    await _seed_regime(client)
    async with mcp_session(HERMES_TOK) as sess:
        await sess.call_tool("begin_run", {"skill": "premarket-check", "session_date": SESSION})
        ev = (await sess.call_tool("get_intelligence", {"intelligence_id": REC})).structured_content["evidence_id"]
        res = await sess.call_tool("publish_advisory_analysis", {
            "analysis_kind": "PREMARKET_CHECK", "summary": "Nothing checked yet.",
            "checks": [{"check": "regime present", "record_ids": [REC], "outcome": "not_checked",
                        "note": "not due", "grounded_in": [ev]}],
        })
        assert res.is_error and "at least one performed check" in res.content[0].text


async def test_weekly_review_run_publishes_and_verifies(db, client):
    async with mcp_session(HERMES_TOK) as sess:
        begun = await sess.call_tool("begin_run", {"skill": "weekly-review", "session_date": "2026-12-18"})
        assert not begun.is_error, begun.content
        ev = (await sess.call_tool("get_lever_registry", {})).structured_content["evidence_id"]
        res = await sess.call_tool("publish_advisory_analysis", {
            "analysis_kind": "WEEKLY_REVIEW", "summary": "The levers are still collecting data.", "evidence_ids": [ev],
        })
        assert not res.is_error, res.content
        assert (await sess.call_tool("end_run", {})).structured_content["verified"] is True
    [job] = [j for j in load_jobs() if j.skills[0] == "weekly-review"]
    assert job.schedule == "45 17 * * 5" and job.profile is None
