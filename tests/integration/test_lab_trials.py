"""Strategy Lab P3–P4 (spec 0017): the codegen handoff and the sandboxed trial queue, driven by the
alt-backend runner (experiment-runner principal) only; verdicts reported by @quant."""

from __future__ import annotations

from typing import Any

from tests.integration.test_agent_tier import H, client, db, mcp_session  # noqa: F401 — fixtures
from tests.integration.test_lab import (  # noqa: F401 — fixtures
    ADMIN_TOK,
    CHAT_TOK,
    DAY,
    HERMES_TOK,
    PUBLIC_TOK,
    READ_TOK,
    RUNNER_TOK,
    auth_on,
    lab_principals,
)
from tests.integration.test_lab_specs import idea_in_feedback, spec_for, submit

SHA = "b" * 40
PR = "https://github.com/rrbanda/alt-backend/pull/200"


async def approved(client) -> tuple[str, str]:  # noqa: F811
    idea_id = await idea_in_feedback(client)
    res, _ = await submit(CHAT_TOK, spec_for(idea_id))
    assert not res.is_error, res.content
    return idea_id, res.structured_content["spec"]["spec_id"]


async def claim(client, tok: str = RUNNER_TOK):  # noqa: F811
    return await client.post("/v1/lab/trials/claim", headers=H(tok))


def done(passed: bool, commit: str = SHA) -> dict[str, Any]:
    return {"status": "completed", "commit": commit, "result": {"pass": passed, "checks": {"cagr_vs_bil": passed}}}


async def post(client, trial: dict[str, Any], doc: dict[str, Any], lease: str | None = None):  # noqa: F811
    body = {"lease_id": lease or trial["lease_id"], "result": doc}
    return await client.post(f"/v1/lab/trials/{trial['trial_id']}/results", json=body, headers=H(RUNNER_TOK))


async def test_runner_claims_only_approved_specs_with_a_pinned_commit(client, db):  # noqa: F811
    idea_id, spec_id = await approved(client)
    assert (await claim(client)).status_code == 204                      # approved, but no build yet
    issue = {"issue_url": "https://github.com/rrbanda/alt-backend/issues/77"}
    assert (await client.post(f"/v1/lab/specs/{spec_id}/issue", json=issue, headers=H(RUNNER_TOK))).status_code == 200
    short = {"commit": "abc123", "pr_url": PR}
    assert (await client.post(f"/v1/lab/specs/{spec_id}/build", json=short, headers=H(RUNNER_TOK))).status_code == 422
    build = {"commit": SHA, "pr_url": PR}
    r = await client.post(f"/v1/lab/specs/{spec_id}/build", json=build, headers=H(RUNNER_TOK))
    assert r.status_code == 200 and r.json()["commit_sha"] == SHA
    other = {"commit": "c" * 40, "pr_url": PR}
    assert (await client.post(f"/v1/lab/specs/{spec_id}/build", json=other, headers=H(RUNNER_TOK))).status_code == 409
    t = (await claim(client)).json()
    assert t["step"] == "development" and t["commit"] == SHA and t["package"] == "spy_trend"
    assert t["template"] == "beat-cash-v1" and t["pass_overrides"] == {"max_drawdown": -0.12}
    assert t["global_trials"]["n_trials"] == 56
    assert (await claim(client)).status_code == 204                      # leased
    state = (await client.get(f"/v1/lab/ideas/{idea_id}", headers=H(READ_TOK))).json()["state"]
    assert state == "TESTING"


async def test_holdout_is_queued_only_after_development_passed(client, db):  # noqa: F811
    _, spec_id = await approved(client)
    await client.post(f"/v1/lab/specs/{spec_id}/build", json={"commit": SHA, "pr_url": PR}, headers=H(RUNNER_TOK))
    dev = (await claim(client)).json()
    assert (await post(client, dev, done(True), lease="lease_wrong")).status_code == 409
    # a runner error (no result) puts the same step back in the queue
    r = await post(client, dev, {"status": "error", "reason": "podman failed"})
    assert r.status_code == 200 and r.json()["requeued"] is True
    dev = (await claim(client)).json()
    assert dev["step"] == "development" and dev["attempt"] == 2
    r = await post(client, dev, done(True))
    assert r.status_code == 200 and r.json()["passed"] is True
    hold = (await claim(client)).json()
    assert hold["step"] == "holdout" and hold["commit"] == SHA


async def test_result_moves_the_idea_and_is_reported_in_its_thread(client, db):  # noqa: F811
    idea_id, spec_id = await approved(client)
    await client.post(f"/v1/lab/specs/{spec_id}/build", json={"commit": SHA, "pr_url": PR}, headers=H(RUNNER_TOK))
    dev = (await claim(client)).json()
    r = await post(client, dev, done(False))
    assert r.json()["passed"] is False and r.json()["idea"]["state"] == "FAILED"
    assert (await claim(client)).status_code == 204                      # no holdout after a failed development
    pending = (await client.get("/v1/lab/reports/pending", headers=H(READ_TOK))).json()["ideas"]
    assert idea_id in [p["idea_id"] for p in pending]
    async with mcp_session(HERMES_TOK) as cron:
        run = await cron.call_tool("begin_run", {"skill": "strategy-report", "session_date": DAY, "subject": "s",
                                                 "label": "t"})
        assert not run.is_error, run.content
        await cron.call_tool("list_lab_pending_reports", {})
        await cron.call_tool("get_lab_idea", {"idea_id": idea_id})
        rep = await cron.call_tool("lab_report", {"idea_id": idea_id, "state": "FAILED",
                                                  "summary": "Failed development: CAGR below BIL + 3 points."})
        assert not rep.is_error, rep.content
        end = (await cron.call_tool("end_run", {})).structured_content
    assert end["verified"] is True and end["outcome"] == "published"
    pending = (await client.get("/v1/lab/reports/pending", headers=H(READ_TOK))).json()["ideas"]
    assert idea_id not in [p["idea_id"] for p in pending]


async def test_a_conformance_failure_fails_the_idea(client, db):  # noqa: F811
    idea_id, spec_id = await approved(client)
    await client.post(f"/v1/lab/specs/{spec_id}/build", json={"commit": SHA, "pr_url": PR}, headers=H(RUNNER_TOK))
    dev = (await claim(client)).json()
    r = await post(client, dev, {"status": "invalid", "reason": "conformance failed"})
    assert r.json()["passed"] is False and r.json()["idea"]["state"] == "FAILED"


async def test_trial_endpoints_are_runner_only(client, db):  # noqa: F811
    _, spec_id = await approved(client)
    build = {"commit": SHA, "pr_url": PR}
    await client.post(f"/v1/lab/specs/{spec_id}/build", json=build, headers=H(RUNNER_TOK))
    trial = (await claim(client)).json()
    issue = {"issue_url": "https://github.com/rrbanda/alt-backend/issues/1"}
    for tok in (HERMES_TOK, CHAT_TOK, PUBLIC_TOK, ADMIN_TOK, READ_TOK):
        assert (await claim(client, tok)).status_code == 403, tok
        r = await client.post(f"/v1/lab/trials/{trial['trial_id']}/results",
                              json={"lease_id": trial["lease_id"], "result": done(True)}, headers=H(tok))
        assert r.status_code == 403, tok
        r = await client.post(f"/v1/lab/specs/{spec_id}/issue", json=issue, headers=H(tok))
        assert r.status_code == 403, tok
        r = await client.post(f"/v1/lab/specs/{spec_id}/build", json=build, headers=H(tok))
        assert r.status_code == 403, tok
        assert (await client.get("/v1/lab/specs", headers=H(tok))).status_code == 403, tok
    # the runner itself is confined: no agent or idea writes
    r = await client.post("/v1/lab/ideas", json={}, headers=H(RUNNER_TOK))
    assert r.status_code == 403


async def test_results_are_tied_to_the_pinned_commit_and_repo(client, db):  # noqa: F811
    _, spec_id = await approved(client)
    other_repo = {"commit": SHA, "pr_url": "https://github.com/someone/elsewhere/pull/1"}
    r = await client.post(f"/v1/lab/specs/{spec_id}/build", json=other_repo, headers=H(RUNNER_TOK))
    assert r.status_code == 422
    await client.post(f"/v1/lab/specs/{spec_id}/build", json={"commit": SHA, "pr_url": PR}, headers=H(RUNNER_TOK))
    dev = (await claim(client)).json()
    assert (await post(client, dev, done(True, commit="c" * 40))).status_code == 409   # another commit's result
    no_commit = {"status": "completed", "result": {"pass": True}}
    r = await post(client, dev, no_commit)
    assert r.json()["passed"] is False                                                # a pass must name the pin
    assert (await claim(client)).status_code == 204                                   # no holdout queued


async def test_a_trial_whose_claims_run_out_fails_the_idea(client, db, monkeypatch):  # noqa: F811
    from datetime import timedelta

    from alt_agi.services import lab as lab_svc

    idea_id, spec_id = await approved(client)
    await client.post(f"/v1/lab/specs/{spec_id}/build", json={"commit": SHA, "pr_url": PR}, headers=H(RUNNER_TOK))
    real_now = lab_svc._now
    for hours in (0, 7, 14):                                     # three claims, each lease left to expire
        monkeypatch.setattr(lab_svc, "_now", lambda h=hours: real_now() + timedelta(hours=h))
        assert (await claim(client)).status_code == 200
    monkeypatch.setattr(lab_svc, "_now", lambda: real_now() + timedelta(hours=21))
    assert (await claim(client)).status_code == 204
    idea = (await client.get(f"/v1/lab/ideas/{idea_id}", headers=H(READ_TOK))).json()
    assert idea["state"] == "FAILED" and idea["trials"][0]["result"]["status"] == "error"
