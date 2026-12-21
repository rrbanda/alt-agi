"""The office run slot (spec 0009): @chief begins its office skills in a slot of their own, bound to the
chief principal that began it; its reads land only in its run's ledger and its only write is that
skill's advisory output (or a justified ``nothing_to_report`` no-op). Every other non-agent principal
(HolmesGPT, the run reader, chief without a run) resolves to no run; HolmesGPT reaches only its two
ops read tools over /mcp.

No chief skill exists yet (spec 0007 adds them), so the tests register a fixture office skill in the
role registry, AGENT_SKILLS and SKILL_SPECS."""

from __future__ import annotations

import dataclasses
import json
from datetime import UTC, datetime, timedelta

import pytest

from alt_agi.agent_tier import catalog, harness_runs, service, skill_outputs
from alt_agi.agent_tier.roles import Slot
from alt_agi.agent_tier.skill_outputs import SkillSpec
from alt_agi.config import settings
from alt_agi.ops.hermes_cron import DesiredJob
from alt_agi.storage.agent_runs import ORPHANED_PREFIX, AgentRunRepo
from alt_agi.storage.duckdb_database import get_duck
from tests.integration.test_agent_tier import (  # noqa: F401 — fixtures
    ADMIN_TOK,
    HERMES_TOK,
    TOKENS,
    H,
    _advisory,
    _gateway_up,
    _seed_exec_snapshot,
    auth_on,
    client,
    db,
    mcp_session,
)
from tests.integration.test_ops_alerts import am_payload

SKILL = "office-fixture"
DAY = "2026-12-15"  # a Tuesday, an NYSE session
OTHER_DAY = "2026-12-14"
CHIEF_TOK = "chief-token-0123456789abcdef"
CHIEF2_TOK = "chief-two-token-0123456789abcdef"
HOLMES_TOK = "holmesgpt-token-0123456789abcdef"
BRIDGE_TOK = "altinfra-bridge-token-0123456789abcdef"
MON_TOK = "monitoring-token-0123456789abcdef"
_REAL_REGISTRY = catalog.office_registry
QUIET_SUMMARY = "The office is quiet: no decision waits and every job is on track."


def _tokens(chief_envs: list[str] | None = ["paper", "public"]) -> str:  # noqa: B006 — read-only default
    chief = {"name": "chief", "token": CHIEF_TOK, "scopes": ["read"]}
    if chief_envs is not None:
        chief["environments"] = chief_envs
    return json.dumps([
        *json.loads(TOKENS),
        chief,
        {"name": "chief-2", "token": CHIEF2_TOK, "scopes": ["read"], "environments": ["paper", "public"]},
        {"name": "holmesgpt", "token": HOLMES_TOK, "scopes": ["read"]},
        {"name": "altinfra-bridge", "token": BRIDGE_TOK, "scopes": ["read"], "environments": ["paper"]},
        {"name": "monitoring", "token": MON_TOK, "scopes": ["write"]},
    ])  # fmt: skip


def _patch_registry(monkeypatch, *, chief_days: str = "6", pm_job: bool = False) -> None:
    """The fixture office skill in the role registry: two chief jobs (subjects ``am`` / ``pm``) that run
    it. Other roles carry no job (a quiet briefing), unless ``pm_job`` keeps the session debrief; chief
    jobs fire on ``chief_days`` (default Saturday: no deliverable is owed on the Tuesday session)."""
    roles, jobs = _REAL_REGISTRY()  # this release's registry (cached, never mutated here)
    pm = roles["pm"]
    roles = {name: dataclasses.replace(r, schedule=(), pot_jobs=None) for name, r in roles.items()}
    roles["chief"] = dataclasses.replace(
        roles["chief"], skills=(SKILL,),
        schedule=(Slot("altagi-office-am", "08:50", "am"), Slot("altagi-office-pm", "18:05", "pm")),
    )  # fmt: skip
    if pm_job:
        roles["pm"] = dataclasses.replace(roles["pm"], schedule=pm.schedule[:1])
    jobs = {
        **jobs,
        "altagi-office-am": DesiredJob("altagi-office-am", f"30 8 * * {chief_days}", (SKILL,), "p", "America/New_York"),
        "altagi-office-pm": DesiredJob("altagi-office-pm", f"45 17 * * {chief_days}", (SKILL,), "p", "America/New_York"),
    }  # fmt: skip
    monkeypatch.setattr(catalog, "office_registry", lambda: (roles, jobs))


@pytest.fixture(autouse=True)
def office_on(monkeypatch, auth_on):  # noqa: F811 — the shared fixture first
    monkeypatch.setattr(settings, "API_TOKENS", _tokens())
    monkeypatch.setattr(settings, "CHIEF_PRINCIPALS", "chief,chief-2")
    monkeypatch.setattr(settings, "HOLMESGPT_PRINCIPALS", "holmesgpt")
    monkeypatch.setattr(settings, "RUN_READER_PRINCIPALS", "altinfra-bridge")
    monkeypatch.setattr(settings, "MONITORING_PRINCIPALS", "monitoring")
    _patch_registry(monkeypatch)
    for module in (catalog, service, harness_runs):
        monkeypatch.setattr(module, "AGENT_SKILLS", frozenset({*catalog.AGENT_SKILLS, SKILL}))
    spec = SkillSpec(kinds=("RESEARCH",), no_op_rule="nothing_to_report")
    monkeypatch.setitem(skill_outputs.SKILL_SPECS, SKILL, spec)
    real_text = harness_runs.load_skill_text
    monkeypatch.setattr(harness_runs, "load_skill_text", lambda s: "fixture skill" if s == SKILL else real_text(s))
    service.state().office = None
    yield
    service.state().office = None


async def _begin(sess, skill: str = SKILL, subject: str | None = "am", day: str = DAY):
    args = {"skill": skill, "session_date": day, "label": "office-test"}
    if subject is not None:
        args["subject"] = subject
    return await sess.call_tool("begin_run", args)


async def _brief(sess, **args) -> dict:
    res = await sess.call_tool("get_briefing", {"session_date": DAY, **args})
    assert not res.is_error, res.content
    return res.structured_content


async def _publish(sess, ev: str, kind: str = "RESEARCH"):
    return await sess.call_tool(
        "publish_advisory_analysis", {"analysis_kind": kind, "summary": QUIET_SUMMARY, "evidence_ids": [ev]}
    )


async def _verified_office_run(sess, subject: str = "am") -> str:
    begun = await _begin(sess, subject=subject)
    assert not begun.is_error, begun.content
    ev = (await _brief(sess))["evidence_id"]
    assert not (pub := await _publish(sess, ev)).is_error, pub.content
    end = (await sess.call_tool("end_run", {})).structured_content
    assert end["verified"] is True and end["outcome"] == "published", end
    return begun.structured_content["run_id"]


async def _ledger_tools(run_id: str) -> list[str]:
    from alt_agi.agent_tier.evidence import ledger

    return [e["tool"] for e in await ledger().list_for_run(run_id)]


def _text(res) -> str:
    return res.content[0].text


async def test_chief_runs_in_its_own_slot_and_never_touches_the_main_run(db, client, monkeypatch):  # noqa: F811
    from alt_agi.services.provenance import provenance_errors

    await _seed_exec_snapshot(client)
    async with mcp_session(HERMES_TOK) as pm, mcp_session(CHIEF_TOK) as chief:
        main = (await _begin(pm, "session-debrief", subject=None)).structured_content  # a pm run is active
        begun = await _begin(chief)
        assert not begun.is_error, begun.content  # not "busy": the office slot
        office = begun.structured_content
        assert office["skill"] == SKILL and office["environment"] == "paper" and office["strategy_id"] == "ALT-ORB-01"
        assert service.state().active.run_id == main["run_id"] and service.state().office.run_id == office["run_id"]
        brief_ev = (await _brief(chief))["evidence_id"]
        assert brief_ev.startswith(f"ev_{office['run_id'].removeprefix('agr_')[:12]}_")
        snap_ev = (await pm.call_tool("get_snapshot", {"snapshot_id": "snap-exec-1"})).structured_content["evidence_id"]
        assert await _ledger_tools(office["run_id"]) == ["get_briefing"]
        assert await _ledger_tools(main["run_id"]) == ["get_snapshot"]
        # neither cites the other's evidence
        assert (await _publish(chief, snap_ev)).is_error
        # citing the other slot's run → 422 both ways
        errs = await provenance_errors(producer="chief", model_id="agent:hermes", producer_run_id=main["run_id"])
        assert any("another agent principal's active run" in e for e in errs)
        errs = await provenance_errors(producer="hermes", model_id="agent:hermes", producer_run_id=office["run_id"])
        assert any("another agent principal's active run" in e for e in errs)
        body = _advisory("adv-chief-cites-main", main["run_id"])
        r = await client.post("/v1/intelligence", json=body, headers=H(CHIEF_TOK))
        assert r.status_code == 422 and "another agent principal's active run" in r.text
        r = await client.post("/v1/intelligence", json=_advisory("adv-pm-cites-office", office["run_id"]),
                              headers=H(HERMES_TOK))  # fmt: skip
        assert r.status_code == 422 and "another agent principal's active run" in r.text
        status = (await client.get("/v1/agent/status", headers=H(ADMIN_TOK))).json()
        assert status["office_run"] == {"run_id": office["run_id"], "skill": SKILL}
        assert status["active_run"]["run_id"] == main["run_id"]
        # both publish and verify, each in its own slot
        assert not (pub := await _publish(chief, brief_ev)).is_error, pub.content
        debrief_args = {"summary": "No fills to review.", "evidence_ids": [snap_ev]}
        debrief = await pm.call_tool("publish_session_debrief", debrief_args)
        assert not debrief.is_error, debrief.content
        end_pm = (await pm.call_tool("end_run", {})).structured_content
        assert end_pm["run_id"] == main["run_id"] and end_pm["verified"] is True
        assert service.state().office.run_id == office["run_id"]  # untouched by the main run's end
        # pm's begin_run still succeeds while the office run is active
        again = await _begin(pm, "weekly-review", subject=None)
        assert not again.is_error, again.content
        assert (await pm.call_tool("end_run", {})).structured_content["run_id"] == again.structured_content["run_id"]
        end_office = (await chief.call_tool("end_run", {})).structured_content
        assert end_office["run_id"] == office["run_id"] and end_office["verified"] is True
    row = await AgentRunRepo(get_duck()).get(office["run_id"])
    assert row["trigger"] == "harness" and row["requested_by"] == "chief" and row["args"]["subject"] == "am"
    assert service.state().office is None and service.state().active is None
    # in production mode chief connects to /mcp
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    async with mcp_session(CHIEF_TOK) as chief:
        assert not (await chief.call_tool("get_briefing", {"session_date": DAY})).is_error


async def test_office_run_is_bound_to_the_chief_that_began_it(db, client):  # noqa: F811
    async with mcp_session(CHIEF_TOK) as chief, mcp_session(CHIEF2_TOK) as other:
        run_id = (await _begin(chief)).structured_content["run_id"]
        read = await _brief(other)
        assert "evidence_id" not in read  # another chief's reads are not recorded
        assert await _ledger_tools(run_id) == []
        ev = (await _brief(chief))["evidence_id"]
        pub = await _publish(other, ev)
        assert pub.is_error and "No active alt-agi agent run" in _text(pub)
        assert "no active alt-agi run" in _text(await other.call_tool("end_run", {}))
        noop = await other.call_tool("report_no_op", {"reason": "x", "evidence_ids": [ev]})
        assert noop.is_error and "No active alt-agi agent run" in _text(noop)
        r = await client.post("/v1/intelligence", json=_advisory("adv-other-chief", run_id), headers=H(CHIEF2_TOK))
        assert r.status_code == 403 and r.json()["detail"]["error"] == "READ_ONLY_PRINCIPAL"
        assert "busy" in _text(await _begin(other, subject="pm"))  # one office run at a time
        assert service.state().office.run_id == run_id and await _ledger_tools(run_id) == ["get_briefing"]
        assert (await chief.call_tool("end_run", {})).structured_content["run_id"] == run_id


async def test_chief_writes_only_its_own_skills_advisory_output(db, client):  # noqa: F811
    async with mcp_session(CHIEF_TOK) as chief:
        run_id = (await _begin(chief)).structured_content["run_id"]
        ev = (await _brief(chief))["evidence_id"]
        other_kind = await _publish(chief, ev, kind="INCIDENT_NOTE")
        assert other_kind.is_error and "is not an output of skill 'office-fixture'" in _text(other_kind)
        r = await client.post("/v1/intelligence", json=_advisory("adv-other-kind", run_id), headers=H(CHIEF_TOK))
        assert r.status_code == 422, r.text  # a SESSION_DEBRIEF of skill session-debrief: not this run's output
        exp = await chief.call_tool("create_experiment", {
            "hypothesis": "h", "observed_problem": "p", "proposed_change": "c", "evaluation_metrics": ["m"],
            "acceptance_criteria": ["a"], "supporting_evidence": [ev], "invalidation_conditions": ["i"],
            "devils_advocate": "d", "challenge_evidence": [ev], "pre_mortem": "m", "prior_evidence": "e"})  # fmt: skip
        assert exp.is_error and "READ_ONLY_PRINCIPAL" in _text(exp)
        for path, body in (("/v1/snapshots", {}), ("/v1/experiments", {}), ("/v1/persons/me/changes/note", {}),
                           ("/v1/persons/me/changes/profile", {})):  # fmt: skip
            r = await client.post(path, json=body, headers=H(CHIEF_TOK))
            assert r.status_code == 403 and r.json()["detail"]["error"] == "READ_ONLY_PRINCIPAL", path
        missing = _advisory("adv-no-run-id", None)
        r = await client.post("/v1/intelligence", json=missing, headers=H(CHIEF_TOK))
        assert r.status_code == 422 and "producer_run_id is required" in r.text, r.text
        deterministic = _advisory("adv-deterministic", None, model_id="deterministic")
        r = await client.post("/v1/intelligence", json=deterministic, headers=H(CHIEF_TOK))
        assert r.status_code in (403, 422), r.text  # never a deterministic claim, never without its run
        assert not (pub := await _publish(chief, ev)).is_error, pub.content  # its skill's expected kind
        assert (await chief.call_tool("end_run", {})).structured_content["verified"] is True
        # outside its run: every POST /v1/intelligence is refused again
        r = await client.post("/v1/intelligence", json=_advisory("adv-after", run_id), headers=H(CHIEF_TOK))
        assert r.status_code == 403 and r.json()["detail"]["error"] == "READ_ONLY_PRINCIPAL"
        assert (await _publish(chief, ev)).is_error
        # a justified report_no_op inside its run verifies
        second = (await _begin(chief, subject="pm")).structured_content["run_id"]
        quiet = (await _brief(chief))["evidence_id"]
        noop = await chief.call_tool("report_no_op", {"reason": "nothing to report", "evidence_ids": [quiet]})
        assert not noop.is_error, noop.content
        end = (await chief.call_tool("end_run", {})).structured_content
        assert end["run_id"] == second and end["verified"] is True and end["outcome"] == "no_op"
    findings = (await client.get("/v1/agent/findings", headers=H(ADMIN_TOK))).json()
    assert not [f for f in findings.get("items", []) if f.get("run_id") in (run_id, second)]  # no agent_findings


async def test_chief_is_refused_a_capability_gap_in_its_own_run(db):  # noqa: F811
    async with mcp_session(CHIEF_TOK) as chief:
        assert not (await _begin(chief)).is_error
        ev = (await _brief(chief))["evidence_id"]
        res = await chief.call_tool("report_capability_gap", {"what": "x", "why": "y", "evidence_ids": [ev]})
        assert res.is_error and "chief principal does not report capability gaps" in _text(res)
        await chief.call_tool("end_run", {})


async def test_non_run_principals_resolve_to_no_run(db, client):  # noqa: F811
    from alt_agi.services.agent_runs import current_run

    await _seed_exec_snapshot(client)
    async with (
        mcp_session(HERMES_TOK) as pm,
        mcp_session(HOLMES_TOK) as sre,
        mcp_session(BRIDGE_TOK) as bridge,
        mcp_session(CHIEF_TOK) as chief,
    ):
        main = (await _begin(pm, "session-debrief", subject=None)).structured_content
        ev = (await pm.call_tool("get_snapshot", {"snapshot_id": "snap-exec-1"})).structured_content["evidence_id"]
        for who, sess in (("holmesgpt", sre), ("run-reader", bridge), ("chief without a run", chief)):
            for tool, args in (("report_no_op", {"reason": "x", "evidence_ids": [ev]}), ("end_run", {}),
                               ("report_capability_gap", {"what": "x", "why": "y", "evidence_ids": [ev]})):  # fmt: skip
                res = await sess.call_tool(tool, args)
                assert res.is_error, (who, tool, res.content)
        assert "evidence_id" not in (await _brief(chief))  # chief's reads never enter the main run's ledger
        assert await _ledger_tools(main["run_id"]) == ["get_snapshot"]
        row = await AgentRunRepo(get_duck()).get(main["run_id"])
        assert row["outcome"] is None and row["status"] == "running"
        # fail closed: only run principals and principal-less calls resolve to a run
        for name in ("holmesgpt", "altinfra-bridge", "chief", "monitoring", "dashboard", "operator"):
            assert current_run(name) is None, name
        assert current_run("hermes").run_id == main["run_id"]
        assert current_run().run_id == main["run_id"] and service.current_run().run_id == main["run_id"]
        status = (await client.get("/v1/agent/status", headers=H(ADMIN_TOK))).json()
        assert status["active_run"]["run_id"] == main["run_id"]
        await pm.call_tool("end_run", {})


async def test_holmesgpt_reaches_only_its_ops_read_tools_over_mcp(db, monkeypatch):  # noqa: F811
    from alt_agi.mcp_server.server import TOOL_NAMES

    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    async with mcp_session(HOLMES_TOK) as sre:
        ops = await sre.call_tool("get_ops_status", {})
        assert not ops.is_error, ops.content
        brief = await sre.call_tool("get_briefing", {"role": "sre"})
        assert not brief.is_error and brief.structured_content["role"] == "sre", brief.content
        default = await sre.call_tool("get_briefing", {})
        assert not default.is_error and default.structured_content["role"] == "sre"
        assert (await sre.call_tool("get_briefing", {"role": "pm"})).is_error
        for tool in sorted(set(TOOL_NAMES) - {"get_ops_status", "get_briefing"}):
            res = await sre.call_tool(tool, {})
            assert res.is_error and "is not available to principal 'holmesgpt'" in _text(res), tool
        calc = await sre.call_tool("calc", {"expression": "1 + 1", "inputs": {}})
        assert calc.is_error and "not available" in _text(calc)
    assert service.state().active is None and service.state().office is None  # it never runs


async def test_office_skills_are_begun_only_by_chief(db, client):  # noqa: F811
    from alt_agi.agent_tier.schedule import parse_schedule
    from alt_agi.services.profiles import ProfileSkillRefused, require_skill

    async with mcp_session(HERMES_TOK) as pm:
        assert "office skill, begun only by @chief" in _text(await _begin(pm))
    with pytest.raises(service.InvalidRunArgs, match="office skill"):
        await service.start_run(SKILL, {}, trigger="on_demand", requested_by="operator")
    r = await client.post("/v1/agent/runs", json={"skill": SKILL, "args": {}}, headers=H(ADMIN_TOK))
    assert r.status_code == 422 and "office skill" in r.text
    with pytest.raises(ValueError, match="office skill"):
        parse_schedule(f"{SKILL}@16:50")
    with pytest.raises(ProfileSkillRefused):
        await require_skill("ALT-ORB-01", SKILL)  # never on the ALT-ORB-01 profile …
    async with mcp_session(CHIEF_TOK) as chief:
        assert "may begin only the office skills" in _text(await _begin(chief, "session-debrief", subject=None))
        begun = await _begin(chief)
        assert not begun.is_error, begun.content  # … and begun all the same
        await chief.call_tool("end_run", {})
    assert service.state().active is None


async def test_office_run_takes_the_chief_tokens_account_environment(db, client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "API_TOKENS", _tokens(["live"]))
    async with mcp_session(CHIEF_TOK) as chief:
        begun = (await _begin(chief)).structured_content
        assert begun["environment"] == "live" and service.state().office.environment == "live"
        ev = (await _brief(chief))["evidence_id"]
        pub = await _publish(chief, ev)
        assert not pub.is_error, pub.content
        assert (await chief.call_tool("end_run", {})).structured_content["verified"] is True
    record = (await AgentRunRepo(get_duck()).get(begun["run_id"]))["produced_record_ids"][0]
    row = (await client.get(f"/v1/intelligence/{record}", headers=H(ADMIN_TOK))).json()
    assert row["context"]["environment"] == "live" and row["context"]["source_type"] == "LIVE_ACTUAL", row
    for envs in (None, ["paper", "live"], ["public"], ["paper", "staging"]):
        monkeypatch.setattr(settings, "API_TOKENS", _tokens(envs))
        async with mcp_session(CHIEF_TOK) as chief:
            res = await _begin(chief, subject="pm")
            assert res.is_error and "exactly one account environment" in _text(res), envs
    assert service.state().office is None


async def test_an_abandoned_office_run_times_out_and_is_swept_at_startup(db):  # noqa: F811
    async with mcp_session(CHIEF_TOK) as chief:
        run_id = (await _begin(chief)).structured_content["run_id"]
    later = datetime.now(UTC) + timedelta(seconds=settings.AGENT_RUN_TIMEOUT_SECONDS + 5)
    assert await harness_runs.expire_abandoned(later) == run_id
    row = await AgentRunRepo(get_duck()).get(run_id)
    assert row["status"] == "timeout" and "never called end_run" in row["error"]
    assert service.state().office is None
    async with mcp_session(CHIEF_TOK) as chief:
        orphan = (await _begin(chief, subject="pm")).structured_content["run_id"]
    service.state().office = None  # a restart: the in-memory slot is gone, the row is still running
    await service.startup_sweep()
    row = await AgentRunRepo(get_duck()).get(orphan)
    assert row["status"] == "error" and row["error"].startswith(ORPHANED_PREFIX)


async def test_a_chief_job_runs_twice_a_day_by_subject(db, client, monkeypatch):  # noqa: F811
    _patch_registry(monkeypatch, chief_days="1-5")
    async with mcp_session(CHIEF_TOK) as chief:
        am = await _verified_office_run(chief, "am")
        pm = await _verified_office_run(chief, "pm")
        assert am != pm
        assert "duplicate" in _text(await _begin(chief, subject="am"))
    brief = (await client.get("/v1/briefing", params={"session_date": DAY, "role": "chief"},
                              headers=H(ADMIN_TOK))).json()  # fmt: skip
    rows = {d["job"]: d for d in brief["deliverables"]}
    assert rows["altagi-office-am"]["run_id"] == am and rows["altagi-office-pm"]["run_id"] == pm
    assert rows["altagi-office-am"]["attempts"] == 1 and rows["altagi-office-pm"]["attempts"] == 1
    assert rows["altagi-office-am"]["subject"] is None and rows["altagi-office-pm"]["subject"] is None
    assert rows["altagi-office-am"]["status"] in ("on_time", "late") and rows["altagi-office-am"]["role"] == "chief"


async def test_a_chief_job_needs_a_declared_subject(db):  # noqa: F811
    async with mcp_session(CHIEF_TOK) as chief:
        assert "needs the job's declared subject" in _text(await _begin(chief, subject=None))
        assert "needs the job's declared subject" in _text(await _begin(chief, subject="midday"))
    assert service.state().office is None


async def test_nothing_to_report_is_refused_unless_the_whole_briefing_is_quiet(db, client, monkeypatch):  # noqa: F811
    from tests.integration.test_briefing import _escalated_finding

    async with mcp_session(CHIEF_TOK) as chief:
        run_id = (await _begin(chief)).structured_content["run_id"]
        quiet = (await _brief(chief))["evidence_id"]
        bad: dict[str, str] = {}
        bad["role=sre"] = (await _brief(chief, role="sre"))["evidence_id"]
        other = await chief.call_tool("get_briefing", {"session_date": OTHER_DAY})
        bad["another session"] = other.structured_content["evidence_id"]
        monkeypatch.setattr(settings, "EVIDENCE_MAX_PAYLOAD_BYTES", 10)
        digest_only = await _brief(chief)
        assert digest_only["evidence_payload_kept"] is False
        bad["digest-only"] = digest_only["evidence_id"]
        monkeypatch.setattr(settings, "EVIDENCE_MAX_PAYLOAD_BYTES", 262_144)
        r = await client.post("/v1/risk/halt", json={"halt": True, "reason": "test"}, headers=H(ADMIN_TOK))
        assert r.status_code == 200, r.text
        bad["halted"] = (await _brief(chief))["evidence_id"]
        assert (await client.post("/v1/risk/reinstate", json={}, headers=H(ADMIN_TOK))).status_code == 200
        assert (await client.post("/v1/ops/alerts/webhook", json=am_payload(), headers=H(MON_TOK))).status_code == 200
        firing = await _brief(chief)
        assert firing["info"]["sre"]["alerts_firing"] == 1
        bad["firing alert"] = firing["evidence_id"]
        resolved = am_payload(status="resolved", ends="2026-12-17T14:00:00Z")
        assert (await client.post("/v1/ops/alerts/webhook", json=resolved, headers=H(MON_TOK))).status_code == 200
        _patch_registry(monkeypatch, pm_job=True)  # the session debrief's deliverable: no run → missed
        missed = await _brief(chief)
        assert any(d["status"] == "missed" for d in missed["deliverables"]) and not missed["decisions"]
        assert missed["info"]["sre"]["alerts_firing"] == 0 and missed["info"]["sre"]["kill_switch"]["trading_allowed"]
        bad["missed deliverable"] = missed["evidence_id"]
        _patch_registry(monkeypatch)
        await _escalated_finding()  # an escalated finding issue: a decision for the owner
        decision = await _brief(chief)
        assert decision["decisions"] and not [d for d in decision["deliverables"] if d["status"] == "missed"]
        bad["decision"] = decision["evidence_id"]
        from alt_agi.agent_tier.clean_no_op import briefing_is_quiet
        from alt_agi.agent_tier.evidence import ledger

        quiet_payload = (await ledger().get_many([quiet]))[quiet]["payload"]
        assert briefing_is_quiet(quiet_payload)
        for what in ("role=sre", "another session"):  # quiet payloads, refused for their scope alone
            entry = (await ledger().get_many([bad[what]]))[bad[what]]
            assert briefing_is_quiet(entry["payload"]), what
        for what, ev in bad.items():
            res = await chief.call_tool("report_no_op", {"reason": "nothing to report", "evidence_ids": [ev]})
            assert res.is_error and "no-op refused" in _text(res), what
        ok = await chief.call_tool("report_no_op", {"reason": "nothing to report", "evidence_ids": [quiet]})
        assert not ok.is_error, ok.content
        end = (await chief.call_tool("end_run", {})).structured_content
        assert end["run_id"] == run_id and end["verified"] is True and end["outcome"] == "no_op"


async def test_office_runs_count_in_value_and_the_chief_scorecard(db, client):  # noqa: F811
    async with mcp_session(CHIEF_TOK) as chief:
        run_id = await _verified_office_run(chief)
    value = (await client.get("/v1/agent/value", headers=H(ADMIN_TOK))).json()
    assert value["runs"]["total"] == 1 and value["runs"]["verified"] == 1, value["runs"]
    cards = (await client.get("/v1/agent/roles/scorecard", params={"window_days": 10}, headers=H(ADMIN_TOK))).json()
    runs = cards["roles"]["chief"]["runs"]
    assert runs["runs"] == 1 and runs["verified"] == 1, runs
    assert cards["roles"]["pm"]["runs"]["runs"] == 0
    assert (await AgentRunRepo(get_duck()).get(run_id))["trigger"] == "harness"


async def test_nothing_to_report_fails_closed_on_a_deliverable_chief_cannot_see(db, monkeypatch):  # noqa: F811
    """Review case: chief's account environment (live) differs from the schedule's (paper). A missed
    session debrief is not_visible to chief — never quiet; office jobs are visible in chief's environment."""
    from alt_agi.agent_tier.clean_no_op import briefing_is_quiet

    monkeypatch.setattr(settings, "API_TOKENS", _tokens(["live", "public"]))
    monkeypatch.setattr(settings, "AGENT_SCHEDULE_ENVIRONMENT", "paper")
    _patch_registry(monkeypatch, chief_days="1-5", pm_job=True)
    async with mcp_session(CHIEF_TOK) as chief:
        assert (await _begin(chief)).structured_content["environment"] == "live"
        brief = await _brief(chief, include_full=True)
        rows = {d["job"]: d for d in brief["deliverables"]}
        assert rows["altagi-session-debrief"]["status"] == "not_visible"  # paper: hidden from a live token
        assert rows["altagi-office-am"]["status"] != "not_visible" and rows["altagi-office-am"]["run_id"]
        assert rows["altagi-office-pm"]["status"] == "missed"  # visible in live: judged, not hidden
        res = await chief.call_tool("report_no_op", {"reason": "quiet", "evidence_ids": [brief["evidence_id"]]})
        assert res.is_error and "no-op refused" in _text(res)
        # the reviewer's exact case: the hidden missed debrief is the only thing not quiet
        _patch_registry(monkeypatch, pm_job=True)  # chief jobs on Saturdays: none owed this Tuesday
        only_hidden = await _brief(chief, include_full=True)
        assert [d["status"] for d in only_hidden["deliverables"]] == ["not_visible"] and not only_hidden["decisions"]
        assert only_hidden["info"]["sre"]["alerts_firing"] == 0
        res = await chief.call_tool("report_no_op", {"reason": "quiet", "evidence_ids": [only_hidden["evidence_id"]]})
        assert res.is_error and "no-op refused" in _text(res)
        await chief.call_tool("end_run", {})
    quiet = {"decisions": [], "info": {"sre": {"alerts_firing": 0, "kill_switch": {"trading_allowed": True}}}}
    assert briefing_is_quiet({**quiet, "deliverables": [{"status": "pending"}, {"status": "late"}]})
    for status in ("not_visible", "missed", "late_in_progress", "unknown", None):
        assert not briefing_is_quiet({**quiet, "deliverables": [{"status": status}]}), status


async def test_two_office_jobs_of_one_skill_never_mask_each_other_in_the_run_alerts(db, monkeypatch):  # noqa: F811
    """harness_schedule_state matches an office job's attempts by its subject; the scheduled-run gauges
    label office jobs by job name (the label set stays `skill`, so the alert rules are unchanged)."""
    from alt_agi import observability as obs
    from alt_agi.agent_tier.value import refresh_metrics
    from alt_agi.market_calendar import ET
    from tests.integration.test_agent_value import _gauge

    _patch_registry(monkeypatch, chief_days="1-5")
    async with mcp_session(CHIEF_TOK) as chief:
        am = await _verified_office_run(chief, "am")
    now = datetime(2026, 12, 15, 19, 0, tzinfo=ET)  # both jobs' slots + grace have passed
    entries = {e["job"]: e for e in await service.harness_schedule_state(now) if e.get("subject")}
    assert entries["altagi-office-am"]["run_id"] == am and entries["altagi-office-am"]["verified"] is True
    assert entries["altagi-office-pm"]["run_id"] is None  # the brief's run does not satisfy the wrap
    assert entries["altagi-office-pm"]["metric_label"] == "altagi-office-pm"
    plain = [e for e in await service.harness_schedule_state(now) if not e.get("subject")]
    assert plain and all(e["metric_label"] == e["skill"] for e in plain)  # non-office labels unchanged
    await refresh_metrics(now)
    assert _gauge(obs.AGENT_SCHEDULED_MISSING, skill="altagi-office-am") == 0
    assert _gauge(obs.AGENT_SCHEDULED_FAILED, skill="altagi-office-am") == 0
    assert _gauge(obs.AGENT_SCHEDULED_MISSING, skill="altagi-office-pm") == 1
