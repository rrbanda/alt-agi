"""Spec 0020: research and reports run now, in their role profiles, when there is work."""

from __future__ import annotations

import json

import httpx
import pytest
from pydantic import SecretStr

from alt_agi.config import settings
from alt_agi.ops import lab_bridge
from tests.integration.test_agent_tier import H, client, db, mcp_session  # noqa: F401 — fixtures
from tests.integration.test_lab import (  # noqa: F401 — fixtures
    CHAT_TOK,
    READ_TOK,
    RUNNER_TOK,
    auth_on,
    intake,
    lab_principals,
    publish_knowledge,
    report_for,
    research,
)
from tests.integration.test_lab_specs import spec_for, submit

JOBS = {"analyst": [{"id": "r1", "name": "altagi-strategy-research-am"}],
        "quant": [{"id": "q1", "name": "altagi-strategy-report-am"}]}


class FakeHermes(httpx.AsyncBaseTransport):
    def __init__(self, fail: bool = False) -> None:
        self.calls: list[tuple[str, str, str]] = []
        self.fail = fail

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.calls.append((request.method, request.url.path, request.headers.get("authorization", "")))
        if self.fail:
            raise httpx.ConnectError("hermes down")
        profile = request.url.path.split("/")[2]
        if request.method == "GET":
            return httpx.Response(200, json={"jobs": JOBS.get(profile, [])})
        return httpx.Response(200, json={"job": {"id": request.url.path.split("/")[-2]}})


@pytest.fixture
def hermes(monkeypatch, lab_principals):  # noqa: F811
    monkeypatch.setattr(settings, "AGENT_URL", "http://hermes.test:8642")
    monkeypatch.setattr(settings, "AGENT_API_KEY", SecretStr("k"))
    monkeypatch.setattr(lab_bridge, "is_trading_day", lambda d: True)   # the suite runs on any day
    fake = FakeHermes()
    st = lab_bridge.state()
    st.day, st.fired, st.outcomes, st.transport = "", set(), [], fake
    yield fake
    st.transport = None


def runs(fake: FakeHermes) -> list[str]:
    return [p for m, p, _ in fake.calls if m == "POST"]


async def test_saving_or_refining_an_idea_runs_research_now_in_the_analyst_profile(client, db, hermes):  # noqa: F811
    await publish_knowledge(client)
    idea = await intake()
    await lab_bridge.drain()
    assert runs(hermes) == ["/p/analyst/api/jobs/r1/run"]
    assert all(auth == "Bearer k" for _, _, auth in hermes.calls)
    res, _ = await research(report_for(idea["idea_id"]))
    assert not res.is_error
    await lab_bridge.drain()
    assert runs(hermes)[-1] == "/p/quant/api/jobs/q1/run"          # research landed: the report runs
    async with mcp_session(CHAT_TOK) as chat:                        # the owner refines: research again
        await chat.call_tool("begin_run", {"skill": "strategy-intake", "session_date": "2026-12-15", "label": "t"})
        from tests.integration.test_lab import IDEA

        r = await chat.call_tool("lab_refine_idea", {"idea_id": idea["idea_id"], "idea": {**IDEA, "exits": "10% stop"}})
        assert not r.is_error, r.content
        await chat.call_tool("end_run", {})
    await lab_bridge.drain()
    assert runs(hermes)[-1] == "/p/analyst/api/jobs/r1/run" and runs(hermes).count("/p/analyst/api/jobs/r1/run") == 2


async def test_research_a_spec_a_build_or_a_trial_result_runs_the_report_now(client, db, hermes):  # noqa: F811
    await publish_knowledge(client)
    idea = await intake()
    await research(report_for(idea["idea_id"], verdict="doubtful", record_matches=[]))
    res, _ = await submit(CHAT_TOK, spec_for(idea["idea_id"]))
    assert not res.is_error, res.content
    spec_id = res.structured_content["spec"]["spec_id"]
    sha, pr = "b" * 40, "https://github.com/rrbanda/alt-backend/pull/9"
    await client.post(f"/v1/lab/specs/{spec_id}/build", json={"commit": sha, "pr_url": pr}, headers=H(RUNNER_TOK))
    for passed in (True, True):                                      # development passes, then the holdout
        trial = (await client.post("/v1/lab/trials/claim", headers=H(RUNNER_TOK))).json()
        body = {"lease_id": trial["lease_id"], "result": {"status": "completed", "commit": sha, "result": {"pass": passed}}}
        await client.post(f"/v1/lab/trials/{trial['trial_id']}/results", json=body, headers=H(RUNNER_TOK))
    await lab_bridge.drain()
    reports = [k for k, job, _ in lab_bridge.state().outcomes if job == "altagi-strategy-report-am"]
    # no report for TESTING (holdout queued after the development pass): nothing to tell the owner yet
    assert [k.split(":")[2].split("@")[0] for k in reports] == ["FEEDBACK", "APPROVED", "BUILDING", "PASSED"]


async def test_a_trial_whose_claims_run_out_reports_its_failure_now(client, db, hermes, monkeypatch):  # noqa: F811
    from datetime import timedelta

    from alt_agi.services import lab as lab_svc

    await publish_knowledge(client)
    idea = await intake()
    await research(report_for(idea["idea_id"], verdict="doubtful", record_matches=[]))
    res, _ = await submit(CHAT_TOK, spec_for(idea["idea_id"]))
    spec_id = res.structured_content["spec"]["spec_id"]
    pr = "https://github.com/rrbanda/alt-backend/pull/9"
    await client.post(f"/v1/lab/specs/{spec_id}/build", json={"commit": "b" * 40, "pr_url": pr}, headers=H(RUNNER_TOK))
    real_now = lab_svc._now
    for hours in (0, 7, 14, 21):
        monkeypatch.setattr(lab_svc, "_now", lambda h=hours: real_now() + timedelta(hours=h))
        await client.post("/v1/lab/trials/claim", headers=H(RUNNER_TOK))
    await lab_bridge.drain()
    reports = [k for k, job, _ in lab_bridge.state().outcomes if job == "altagi-strategy-report-am"]
    assert reports[-1].split(":")[2].startswith("FAILED@")


async def test_no_run_now_on_a_non_trading_day(client, db, hermes, monkeypatch):  # noqa: F811
    monkeypatch.setattr(lab_bridge, "is_trading_day", lambda d: False)
    assert lab_bridge.research("idea_w", "RESEARCHING@t") is False
    assert "research:idea_w:RESEARCHING@t" not in lab_bridge.state().fired   # the key is not spent


async def test_run_now_is_deduplicated_capped_and_never_blocks_the_write(client, db, hermes, monkeypatch):  # noqa: F811
    assert lab_bridge.research("idea_x", "RESEARCHING@t1") is True
    assert lab_bridge.research("idea_x", "RESEARCHING@t1") is False                  # same event: once
    monkeypatch.setattr(lab_bridge, "DAILY_CAP", 1)
    assert lab_bridge.research("idea_y", "RESEARCHING@t1") is False                  # capped
    monkeypatch.setattr(lab_bridge, "DAILY_CAP", 40)
    await lab_bridge.drain()
    hermes.fail = True                                                                 # Hermes down: the write still succeeds
    await publish_knowledge(client)
    idea = await intake()
    await lab_bridge.drain()
    assert idea["state"] == "RESEARCHING"
    assert lab_bridge.state().outcomes[-1][2] == "failed"
    monkeypatch.setattr(settings, "AGENT_URL", "")                                    # off without the gateway
    assert lab_bridge.report("idea_z", "FEEDBACK@t") is False
    assert json.dumps(lab_bridge.state().outcomes)                                     # recorded for ops
