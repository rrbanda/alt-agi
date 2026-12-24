"""Spec 0021: agent value is measured like a strategy — owner-confirmed, one root cause once, fixes proven."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from alt_agi.agent_tier.value import value_verdict
from alt_agi.storage.agent_findings import AgentFindingsRepo
from tests.integration.test_agent_tier import client, db  # noqa: F401 — fixtures
from tests.integration.test_pipeline_audit import _defect_finding, _issue_closed_defects


async def _repeat(db, run_id: str, statement: str) -> None:  # noqa: F811
    """Record the same defect again (it merges into the existing finding: the helper's lookup by text misses)."""
    try:
        await _defect_finding(db, run_id=run_id, statement=statement)
    except IndexError:
        pass


def _later() -> datetime:
    return datetime.now(timezone.utc) + timedelta(days=1)


async def test_a_defect_counts_only_when_the_owner_confirms_it_not_when_the_agents_fix_merges(db):  # noqa: F811
    # the agents' fix PR merged: its "Refs/Fixes" closed the auto-filed issue as completed
    await _issue_closed_defects(db, 2, run_id="agr_ev00000001")
    v = await value_verdict(_later())
    assert v["overall"]["confirmed_defects"] == 0 and v["overall"]["findings"]["defects"]["confirmed"] == 0
    # an agent principal "reviewing" its own finding does not count either
    fid = await _defect_finding(db, run_id="agr_ev00000001", statement="agent self review")
    await AgentFindingsRepo(db).review(fid, verdict="confirmed", note="me", reviewer="hermes", actioned_ref=None)
    assert (await value_verdict(_later()))["overall"]["confirmed_defects"] == 0
    # the owner reviews one and confirms it: that counts
    repo = AgentFindingsRepo(db)
    fid = await _defect_finding(db, run_id="agr_ev00000001", statement="owner checked this")
    await repo.review(fid, verdict="confirmed", note="real", reviewer="operator", actioned_ref=None)
    assert (await value_verdict(_later()))["overall"]["confirmed_defects"] == 1
    # a later GitHub sync never overwrites the person's review
    await repo.record_issue(fid, issue_url="https://github.com/o/r/issues/9", issue_number=9, filed_by="issue-filer")
    await repo.apply_issue_state(fid, state="closed", state_reason="completed", updated_by="issue-filer")
    assert (await value_verdict(_later()))["overall"]["confirmed_defects"] == 1
    # an admin running the GitHub sync is not a person's review of the defect
    sid = await _defect_finding(db, run_id="agr_ev00000001", statement="synced by an admin")
    await repo.record_issue(sid, issue_url="https://github.com/o/r/issues/10", issue_number=10, filed_by="issue-filer")
    await repo.apply_issue_state(sid, state="closed", state_reason="completed", updated_by="operator")
    assert (await value_verdict(_later()))["overall"]["confirmed_defects"] == 1


async def test_one_root_cause_counts_once_and_a_fix_must_change_the_record(db):  # noqa: F811
    repo = AgentFindingsRepo(db)
    # the same defect found on two days (dates normalised away): one row, one root cause
    a = await _defect_finding(db, run_id="agr_ev00000002", statement="Gap sign wrong on 2026-12-15")
    await _repeat(db, "agr_ev00000003", "Gap sign wrong on 2026-12-16")
    rows = [f for f in await repo.list(kind="defect") if f["statement"].startswith("Gap sign wrong")]
    assert len(rows) == 1 and rows[0]["occurrences"] == 2
    await repo.review(a, verdict="confirmed", note="real", reviewer="operator", actioned_ref=None)
    v = await value_verdict(_later())
    assert v["overall"]["confirmed_defects"] == 1
    # after the review the defect is found again: the fix did not change the record, nothing counts
    await _repeat(db, "agr_ev00000004", "Gap sign wrong on 2026-12-17")
    v = await value_verdict(_later())
    f = v["overall"]["findings"]
    assert v["overall"]["confirmed_defects"] == 0 and f["recurred_after_fix"] == 1


async def test_a_proposal_cannot_be_measured_by_a_signal_agents_create(client, db):  # noqa: F811
    from tests.integration.test_agent_tier import H
    from tests.integration.test_discovery_signals import RESEARCH_TOK, _proposal

    for pid, signal in (("p-gaps", "capability_gaps"), ("p-findings", "findings"), ("p-runs", "unverified_runs")):
        r = await client.post("/v1/intelligence", json=_proposal(pid, f"Measure by {signal}", ["x"], signal=signal),
                              headers=H(RESEARCH_TOK))
        assert r.status_code in (200, 201), r.text
        got = (await client.get(f"/v1/product/proposals/{pid}", headers=H(RESEARCH_TOK))).json()
        assert got["status"] == "UNGROUNDED"
        assert any("written by agents themselves" in p for p in got["problems"]), got["problems"]
    r = await client.post("/v1/intelligence", json=_proposal("p-tf", "Fewer tool failures", ["x"], signal="tool_failures"),
                          headers=H(RESEARCH_TOK))
    got = (await client.get("/v1/product/proposals/p-tf", headers=H(RESEARCH_TOK))).json()
    assert not any("written by agents themselves" in p for p in got["problems"])


async def test_the_agent_sees_a_replication_verdict_not_its_details(db, monkeypatch):  # noqa: F811
    from types import SimpleNamespace

    from alt_agi.config import settings
    from alt_agi.services.experiments import queries

    monkeypatch.setattr(settings, "AGENT_PRINCIPALS", "hermes")
    spec = {"experiment_id": "e1", "status": "QUEUED", "phase": "replication", "verdict": "IMPROVED",
            "replication_verdict": None}
    # real stored rows: the phase lives in the result document
    results = [{"result_id": "p", "result": {"phase": "primary"}, "source_type": "PUBLIC_OBSERVATION"},
               {"result_id": "r", "result": {"phase": "replication"}, "source_type": "PUBLIC_OBSERVATION"}]

    class FakeLoop:
        async def get(self, _id):
            return dict(spec)

    class FakeRepo:
        async def list_results(self, _id):
            return list(results)

    monkeypatch.setattr(queries, "loop", lambda: FakeLoop())
    monkeypatch.setattr(queries, "repo", lambda: FakeRepo())
    monkeypatch.setattr(queries, "result_visible", lambda p, s: True)
    agent = await queries.get_experiment("e1", SimpleNamespace(name="hermes"))
    owner = await queries.get_experiment("e1", SimpleNamespace(name="operator"))
    assert [r["result_id"] for r in agent["results"]] == ["p"]                     # no replication details
    assert [r["result_id"] for r in owner["results"]] == ["p", "r"]
    for status in ("NOT_REPLICATED", "PROMOTABLE", "EVALUATED"):                    # the agent could iterate: hidden
        spec["status"] = status
        still = await queries.get_experiment("e1", SimpleNamespace(name="hermes"))
        assert [r["result_id"] for r in still["results"]] == ["p"], status
    spec["status"] = "PR_OPENED"                                                    # decided by people: visible
    done = await queries.get_experiment("e1", SimpleNamespace(name="hermes"))
    assert [r["result_id"] for r in done["results"]] == ["p", "r"]


async def test_a_stored_report_is_reused_until_the_evidence_or_the_method_changes(db, monkeypatch):  # noqa: F811
    from alt_agi.analytics import lever_value
    from alt_agi.api import analytics
    from alt_agi.storage.duckdb_database import get_duck

    calls: list[int] = []

    async def compute():
        calls.append(1)
        return {"n": len(calls)}

    def rows() -> int:
        return get_duck()._db.execute("SELECT count(*) FROM value_evidence").fetchone()[0]

    params = {"environment": "paper", "strategy_id": "ALT-ORB-01", "days": 30}
    assert await analytics._stored("levers", params, compute) == {"n": 1}
    assert await analytics._stored("levers", params, compute) == {"n": 1}        # same evidence: stored
    monkeypatch.setattr(lever_value, "METHOD_VERSION", "lever-value-test")
    assert await analytics._stored("levers", params, compute) == {"n": 2}        # a new method recomputes
    assert rows() == 1                                                            # one report kept per query
    assert await analytics._stored("levers", {**params, "days": 60}, compute) == {"n": 3}
    assert rows() == 2                                                            # another query keeps its own
