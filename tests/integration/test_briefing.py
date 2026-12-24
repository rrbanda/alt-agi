"""The agent office's accountability reads (spec 0003): GET /v1/briefing (decisions with a deadline and
a safe default, deliverables on time / late / missed, info per role), GET /v1/agent/roles/scorecard,
their MCP read tools, and the read principals @chief (read-only everywhere) and HolmesGPT (ops facts)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from alt_agi.config import settings
from alt_agi.config.roles import role_registry
from alt_agi.contracts.profile import PersonaProfile
from alt_agi.market_calendar import ET, previous_trading_day
from alt_agi.services.principals import Principal
from alt_agi.services.profile_checks import _body, _publish
from alt_agi.services.profiles import get_profile, save_profile
from alt_agi.storage.agent_findings import AgentFindingsRepo
from alt_agi.storage.agent_runs import AgentRunRepo
from alt_agi.storage.duckdb_database import get_duck
from tests.integration.test_agent_tier import (  # noqa: F401 — fixtures
    ADMIN_TOK,
    HERMES_TOK,
    PIPE_TOK,
    READ_TOK,
    RESEARCH_TOK,
    TOKENS,
    H,
    _activate,
    _gateway_up,
    auth_on,
    client,
    db,
    mcp_session,
)
from tests.integration.test_data_integrity import _ctx

CHIEF_TOK = "chief-token-0123456789abcdef"
HOLMES_TOK = "holmesgpt-token-0123456789abcdef"
BRIDGE_TOK = "altinfra-bridge-token-0123456789abcdef"
UI_TOK = "alt-ui-token-0123456789abcdef"
PUBLIC_TOK = "public-only-token-0123456789abcdef"
SID = "JANE-SWING"
SESSION = previous_trading_day(datetime.now(ET).date())  # every deadline of it has passed
DAY = SESSION.isoformat()


@pytest.fixture(autouse=True)
def office_principals(monkeypatch, auth_on):  # noqa: F811
    tokens = [
        *json.loads(TOKENS),
        {"name": "chief", "token": CHIEF_TOK, "scopes": ["read"]},
        {"name": "holmesgpt", "token": HOLMES_TOK, "scopes": ["read"], "environments": ["paper"]},
        {"name": "altinfra-bridge", "token": BRIDGE_TOK, "scopes": ["read"], "environments": ["paper"]},
        {"name": "alt-ui", "token": UI_TOK, "scopes": ["write"], "environments": ["paper"]},
        {"name": "public-reader", "token": PUBLIC_TOK, "scopes": ["read"], "environments": ["public"]},
    ]
    monkeypatch.setattr(settings, "API_TOKENS", json.dumps(tokens))
    monkeypatch.setattr(settings, "COPILOT_PRINCIPALS", "alt-ui")
    monkeypatch.setattr(settings, "AGENT_SCHEDULE_ENVIRONMENT", "paper")


def _et(hhmm: str, day=SESSION) -> str:
    hh, mm = (int(x) for x in hhmm.split(":"))
    return datetime(day.year, day.month, day.day, hh, mm, tzinfo=ET).astimezone(UTC).isoformat()


async def _run(run_id: str, skill: str, *, finished: str | None, verified: bool, status: str = "completed",
               trigger: str = "harness", day: str = DAY, error: str | None = None, **args) -> None:  # fmt: skip
    repo = AgentRunRepo(get_duck())
    await repo.create(run_id=run_id, skill=skill, trigger=trigger, args={"environment": "paper", **args},
                      session_date=day, requested_by="hermes")  # fmt: skip
    await repo.update(run_id, status=status, verified=verified, finished_at=finished, error=error,
                      usage={"total_tokens": 1000})  # fmt: skip


async def _pot(client, *, confirmed_days_ago: int = 120) -> None:  # noqa: F811
    body = {"template": "swing_trader", "rules": [{"kind": "max_weight", "max_pct": "30"}]}
    r = await client.put(f"/v1/profiles/{SID}", json=body, headers=H(UI_TOK))
    assert r.status_code == 200, r.text
    profile = await get_profile(SID)
    old = SESSION - timedelta(days=confirmed_days_ago)
    await save_profile(PersonaProfile.model_validate({**profile.model_dump(), "rules_confirmed_on": old}))
    typed = {
        "strategy_id": SID, "template": "swing_trader", "session_date": DAY, "clean": False,
        "results": [{"rule": "plan:drawdown", "status": "attention",
                     "summary": "Holdings are 12% below the window high; your trigger is 10%."}],
        "counts": {"ok": 0, "attention": 1, "breach": 0, "unknown": 0},
    }  # fmt: skip
    await _publish(_body(await get_profile(SID), SESSION, typed, []), Principal("pipeline", frozenset({"write"})))


async def _promotion_pr(client, exp_id: str = "exp-rvol") -> str:  # noqa: F811
    body = {"experiment_id": exp_id, "hypothesis": "Higher RVOL floor improves expectancy",
            "baseline_strategy_id": "ALT-ORB-01", "created_at": "2026-12-16T21:00:00Z",
            "variant": {"overrides": {"rvol_min": 1.5}}}  # fmt: skip
    assert (await client.post("/v1/experiments", json=body, headers=H(RESEARCH_TOK))).status_code in (200, 201)
    pr = "https://github.com/o/alt-backend/pull/42"
    db = get_duck()
    await db.run_async(lambda: db._db.execute(
        "UPDATE experiment_lifecycle SET status='PR_OPENED', pr_url=? WHERE experiment_id=?", [pr, exp_id]))  # fmt: skip
    return pr


async def _escalated_finding() -> str:
    await _run("agr_audit0001", "pipeline-audit", finished=_et("17:00"), verified=True)
    repo = AgentFindingsRepo(get_duck())
    typed = {"defects": [{"statement": "The eligibility record omits a halted symbol.", "severity": "high",
                          "check": "halt_status", "grounded_in": ["ev_x"]}]}  # fmt: skip
    await repo.record_from_advisory(intelligence_id="adv-audit-1", run_id="agr_audit0001", typed_output=typed,
                                    skill="pipeline-audit", session_date=DAY, strategy_id="ALT-ORB-01",
                                    environment="public")  # fmt: skip
    finding = (await repo.list(kind="defect"))[0]
    await repo.record_issue(finding["finding_id"], issue_url="https://github.com/o/alt-agi/issues/7",
                            issue_number=7, filed_by="issue-filer")  # fmt: skip
    return finding["finding_id"]


async def test_a_briefing_with_an_unfiled_escalation_and_an_old_open_defect_answers(client, db):  # noqa: F811
    """#140: the findings repo returns created_at as ISO text; the briefing compared it with a datetime and
    every GET /v1/briefing was a 500 as soon as an escalation candidate or an open defect existed."""
    await _run("agr_audit0002", "pipeline-audit", finished=_et("17:00"), verified=True)
    repo = AgentFindingsRepo(get_duck())
    typed = {"defects": [{"statement": "The event calendar misses an FOMC day.", "severity": "high",
                          "check": "events", "grounded_in": ["ev_y"]}]}  # fmt: skip
    await repo.record_from_advisory(intelligence_id="adv-audit-2", run_id="agr_audit0002", typed_output=typed,
                                    skill="pipeline-audit", session_date=DAY, strategy_id="ALT-ORB-01",
                                    environment="public")  # fmt: skip  — open, high, verified run: unfiled
    finding = (await repo.list(kind="defect"))[0]["finding_id"]
    old = datetime.now(UTC) - timedelta(days=10)
    duck = get_duck()
    await duck.run_async(lambda: duck._db.execute(
        "UPDATE agent_findings SET created_at=? WHERE finding_id=?", [old, finding]))  # fmt: skip
    chief = await _briefing(client)  # was a 500
    assert finding in chief["info"]["chief"]["findings"]["open_defects_older_than_7_days"]
    sre = await _briefing(client, HOLMES_TOK, role="sre")  # was a 500
    assert finding in sre["info"]["sre"]["escalations_unfiled_over_24h"]


async def test_a_pm_chat_actions_findings_count_on_pm_s_scorecard(client, db):  # noqa: F811
    """#147: a chat-action about the scheduled strategy is @pm's (role_of_run); its findings were credited to
    @coach (chat-action's owner in roles.yaml) while its run counted on @pm's card."""
    await _run("agr_pmchat0001", "chat-action", finished=_et("19:10"), verified=True, trigger="chat",
               strategy_id="ALT-ORB-01")  # fmt: skip
    await AgentFindingsRepo(get_duck()).record_from_advisory(
        intelligence_id="adv-chat-1", run_id="agr_pmchat0001", skill="chat-action", session_date=DAY,
        typed_output={"hypotheses": [{"statement": "A later freeze might keep more gappers.", "grounded_in": ["ev_z"]}]},
        strategy_id="ALT-ORB-01", environment="paper",
    )  # fmt: skip
    r = await client.get("/v1/agent/roles/scorecard", params={"window_days": 10}, headers=H(CHIEF_TOK))
    assert r.status_code == 200, r.text
    cards = r.json()["roles"]
    # chat runs stay out of the run counts by design; the finding goes where the run's role is
    assert cards["pm"]["findings"]["informational"] == 1
    assert cards["coach"]["findings"]["informational"] == 0


async def _briefing(client, tok: str = CHIEF_TOK, **params) -> dict:  # noqa: F811
    r = await client.get("/v1/briefing", params={"session_date": DAY, **params}, headers=H(tok))
    assert r.status_code == 200, r.text
    return r.json()


def _by_id(rows: list[dict], key: str) -> dict[str, dict]:
    return {r[key]: r for r in rows}


async def test_a_day_s_briefing_lists_decisions_with_deadline_and_safe_default(client, db):  # noqa: F811
    await _pot(client)
    pr = await _promotion_pr(client)
    finding = await _escalated_finding()
    # a chat action about the pot, as begin_run records it: the pot is the run's strategy_id (no subject)
    await _run("agr_chatcard01", "chat-action", finished=None, verified=False, status="running", trigger="chat",
               strategy_id=SID)  # fmt: skip
    await _run("agr_chatcard02", "chat-action", finished=None, verified=False, status="running", trigger="chat",
               strategy_id="ALT-ORB-01")  # fmt: skip

    brief = await _briefing(client)
    decisions = _by_id(brief["decisions"], "decision_id")
    reconfirm = next(d for k, d in decisions.items() if k.startswith(f"reconfirm:{SID}:"))
    expected = {f"drawdown:{SID}:{DAY}", "promotion-pr:exp-rvol", f"finding:{finding}", "card:agr_chatcard01"}
    assert expected <= set(decisions)
    for d in brief["decisions"]:
        assert d["what"] and d["why"] and d["role"] in ("chief", "pm", "coach")
        assert datetime.fromisoformat(d["deadline"]).tzinfo is not None
        assert d["safe_default"]["action"] == "do nothing" and d["safe_default"]["effect"]
    assert reconfirm["role"] == "coach" and reconfirm["kind"] == "pot_reconfirm"
    assert decisions["card:agr_chatcard01"]["role"] == "coach" and decisions["card:agr_chatcard02"]["role"] == "pm"
    assert brief["info"]["chief"]["findings"]["finding_issues_open"] == 1
    assert brief["info"]["chief"]["findings"]["finding_issues_not_listed"] == []
    assert decisions["promotion-pr:exp-rvol"]["links"][0] == {"rel": "pull_request", "href": pr}
    assert "rvol_min" in decisions["promotion-pr:exp-rvol"]["what"]
    assert any(link["href"].endswith("/issues/7") for link in decisions[f"finding:{finding}"]["links"])
    assert [d["deadline"] for d in brief["decisions"]] == sorted(d["deadline"] for d in brief["decisions"])
    assert brief["info"]["coach"]["pots"]["due"] == [SID] and brief["info"]["coach"]["pots"]["drawdown"] == [SID]
    # stable ids: the same state gives the same decisions
    assert [d["decision_id"] for d in (await _briefing(client))["decisions"]] == list(decisions)
    # a role sees its own decisions only
    pm = await _briefing(client, role="pm")
    assert {d["decision_id"] for d in pm["decisions"]} == {"promotion-pr:exp-rvol", "card:agr_chatcard02"}
    assert set(pm["info"]) == {"pm"}
    # the run-reader (alt-infra's bridge) renders the cards from the same briefing
    assert set(_by_id((await _briefing(client, BRIDGE_TOK))["decisions"], "decision_id")) == set(decisions)
    # a public-only token sees no pot, experiment, chat card or account data — only the public finding
    public = await _briefing(client, PUBLIC_TOK)
    assert [d["decision_id"] for d in public["decisions"]] == [f"finding:{finding}"]
    assert SID not in json.dumps(public) and "agr_chatcard" not in json.dumps(public)


async def test_a_missed_deliverable_is_reported(client, db):  # noqa: F811
    await _pot(client)  # its check is not clean and nobody reviewed it: the pot's review is owed
    await _run("agr_debrief001", "session-debrief", finished=_et("16:31"), verified=True)
    await _run("agr_audit00001", "pipeline-audit", finished=_et("17:50"), verified=True, trigger="schedule")
    await _run("agr_regime0001", "regime-review", finished=None, verified=False, status="error",
               error="orphaned: alt-agi restarted")  # fmt: skip
    await _run("agr_regime0002", "regime-review", finished=_et("16:50"), verified=True)  # the retry
    await _run("agr_catal00001", "catalyst-review", finished=_et("17:05"), verified=False)  # unverified
    await _run("agr_premkt0001", "premarket-check", finished=_et("09:02"), verified=True, outcome="no_op")
    await _run("agr_other00001", "session-debrief", finished=_et("16:20"), verified=True, trigger="on_demand",
               day=(SESSION - timedelta(days=1)).isoformat())  # fmt: skip
    await _run("agr_optim00001", "strategy-optimization", finished=None, verified=False, status="running")

    rows = _by_id((await _briefing(client))["deliverables"], "deliverable_id")
    assert rows[f"altagi-session-debrief:{DAY}"]["status"] == "on_time"
    assert rows[f"altagi-pipeline-audit:{DAY}"]["status"] == "late"
    regime = rows[f"altagi-regime-review:{DAY}"]
    assert regime["status"] == "on_time" and regime["attempts"] == 2 and regime["run_id"] == "agr_regime0002"
    assert rows[f"altagi-premarket-check:{DAY}"]["status"] == "on_time"
    catalyst = rows[f"altagi-catalyst-review:{DAY}"]
    assert catalyst["status"] == "missed" and catalyst["attempts"] == 1 and catalyst["last_status"] == "completed"
    running = rows[f"altagi-strategy-optimization:{DAY}"]  # still running past its deadline: not missed (yet)
    assert running["status"] == "late_in_progress" and running["in_progress"] and running["attempts"] == 1
    pot = next(r for r in rows.values() if r["subject"] == SID and r["skill"] == "profile-review")
    assert pot["role"] == "coach" and pot["status"] == "missed" and pot["job"].startswith("altagi-pot-")
    assert not any(r["job"] == "altagi-pot-reviews" for r in rows.values())  # replaced by the per-pot jobs
    assert all(r["deadline"] for r in rows.values())
    assert len(rows) == len({r["job"] + r["skill"] for r in rows.values()})  # one per job, retries included
    brief = await _briefing(client)
    missed = brief["info"]["sre"]["deliverables_missed"]
    assert {f"altagi-catalyst-review:{DAY}", f"altagi-strategy-optimization:{DAY}"} <= set(missed)
    # the analyst's missed catalyst review, plus its three Strategy Lab research slots (spec 0017) that never ran
    assert brief["info"]["analyst"]["deliverables"]["missed"] == 1 + 3 and brief["deliverables_summary"]["missed"] >= 2
    assert any(m.startswith("altagi-pot-") for m in missed)  # the whole office sees the pot's missed review
    # HolmesGPT (sre): the office jobs only — no pot row, no pot id, no run id
    sre = await _briefing(client, HOLMES_TOK)
    assert sre["deliverables"] and not any(r["subject"] or r["run_id"] for r in sre["deliverables"])
    assert SID not in json.dumps(sre) and not any("altagi-pot-" in m for m in sre["info"]["sre"]["deliverables_missed"])
    # a public-only token sees @analyst's public-scope jobs; account jobs only as not_visible, no pot
    public = _by_id((await _briefing(client, PUBLIC_TOK))["deliverables"], "deliverable_id")
    assert public[f"altagi-catalyst-review:{DAY}"]["status"] == "missed"
    assert public[f"altagi-session-debrief:{DAY}"]["status"] == "not_visible"
    assert public[f"altagi-session-debrief:{DAY}"]["run_id"] is None and not any(r["subject"] for r in public.values())


async def _created_on(day) -> None:
    """Backdate the pot's creation (persona_profiles.recorded_at is set once, on create)."""
    born = datetime(day.year, day.month, day.day, 8, 0, tzinfo=ET)
    db = get_duck()
    await db.run_async(lambda: db._db.execute(
        "UPDATE persona_profiles SET recorded_at=? WHERE strategy_id=?", [born, SID]))  # fmt: skip


def _month_firsts(days) -> list:
    return [d for d in days if previous_trading_day(d).month != d.month]


async def test_feedback_is_owed_only_from_the_pot_s_creation(client, db):  # noqa: F811
    from alt_agi.api.briefing import office_schedule
    from alt_agi.services.deliverables import deliverables, trading_days

    await _pot(client)
    days = trading_days(SESSION, 70)
    firsts = _month_firsts(days)
    assert len(firsts) >= 2
    await _created_on(firsts[1])  # the pot exists from the second month in the window on
    admin = Principal("operator", frozenset({"admin"}))
    rows = await deliverables(office_schedule(), admin, days)
    feedback = sorted(r["session_date"] for r in rows if r["skill"] == "profile-feedback")
    assert feedback == [d.isoformat() for d in firsts[1:]]  # every month since it exists, none before


async def test_a_pot_created_after_its_job_fired_owes_no_feedback_that_day(client, db):  # noqa: F811
    """#125: created on the month's first session after its slot fired (19:00 ET) — no run can serve that
    day, so nothing is owed (it was reported missed); created that morning, it is owed."""
    from alt_agi.api.briefing import office_schedule
    from alt_agi.services.deliverables import deliverables, trading_days

    await _pot(client)
    first = _month_firsts(trading_days(SESSION, 30))[-1]
    admin = Principal("operator", frozenset({"admin"}))
    late = datetime(first.year, first.month, first.day, 23, 0, tzinfo=ET)
    for hour, owed in ((19, 0), (8, 1)):
        born = datetime(first.year, first.month, first.day, hour, 0, tzinfo=ET)
        db = get_duck()
        await db.run_async(lambda b=born: db._db.execute(
            "UPDATE persona_profiles SET recorded_at=? WHERE strategy_id=?", [b, SID]))  # fmt: skip
        rows = await deliverables(office_schedule(), admin, [first], now=late)
        assert len([r for r in rows if r["skill"] == "profile-feedback"]) == owed, hour


async def test_an_old_pot_owes_feedback_before_that_day_s_check_is_stored(client, db):  # noqa: F811
    from alt_agi.api.briefing import office_schedule
    from alt_agi.services.deliverables import deliverables, trading_days

    body = {"template": "swing_trader", "rules": [{"kind": "max_weight", "max_pct": "30"}]}
    assert (await client.put(f"/v1/profiles/{SID}", json=body, headers=H(UI_TOK))).status_code == 200
    first = _month_firsts(trading_days(SESSION, 30))[-1]
    await _created_on(first - timedelta(days=200))  # an old pot with no check stored at all
    noon = datetime(first.year, first.month, first.day, 12, 0, tzinfo=ET)  # before the 16:05 checks
    admin = Principal("operator", frozenset({"admin"}))
    rows = await deliverables(office_schedule(), admin, [first], now=noon)
    feedback = [r for r in rows if r["skill"] == "profile-feedback"]
    assert len(feedback) == 1 and feedback[0]["subject"] == SID and feedback[0]["status"] == "pending"


async def test_role_scorecards_cover_timeliness_quality_and_spend(client, db):  # noqa: F811
    await _run("agr_debrief001", "session-debrief", finished=_et("16:55"), verified=True)  # late (16:40)
    await _run("agr_regime0001", "regime-review", finished=_et("16:50"), verified=True)
    await _run("agr_catal00001", "catalyst-review", finished=_et("17:05"), verified=False)
    await _run("agr_eval000001", "regime-review", finished=_et("19:00"), verified=False, trigger="eval")
    await _run("agr_chatok0001", "chat-action", finished=_et("19:10"), verified=True, trigger="chat", strategy_id=SID)
    await _run("agr_chatno0001", "chat-action", finished=_et("19:20"), verified=False, trigger="chat",
               strategy_id="ALT-ORB-01")  # fmt: skip
    finding = await _escalated_finding()  # its issue closes as completed: an automatic confirmation
    await AgentFindingsRepo(get_duck()).apply_issue_state(finding, state="closed", state_reason="completed",
                                                          updated_by="issue-filer")  # fmt: skip

    r = await client.get("/v1/agent/roles/scorecard", params={"window_days": 10}, headers=H(CHIEF_TOK))
    assert r.status_code == 200, r.text
    cards = r.json()["roles"]
    assert set(cards) == {"chief", "pm", "analyst", "coach", "product", "quant"}
    pm, analyst, coach = cards["pm"], cards["analyst"], cards["coach"]
    assert pm["deliverables"]["late"] >= 1 and pm["deliverables"]["on_time"] >= 1
    assert 0 < pm["deliverables"]["on_time_rate"] < 1
    assert pm["runs"]["verified"] == 2 and pm["runs"]["verified_rate"] == 1.0  # the debrief and the audit
    assert pm["findings"]["defects_confirmed"] == 1 and pm["findings"]["admin_reviewed"]["confirmed"] == 0
    assert analyst["runs"]["attempted"] == 2 and analyst["runs"]["verified_rate"] == 0.5  # eval replay excluded
    assert analyst["deliverables"]["missed"] >= 1  # the unverified catalyst review
    assert coach["approval_health"] == {"chat_actions": 1, "written": 1, "declined_or_not_written": 0,
                                        "unfinished": 0, "written_rate": 1.0}  # fmt: skip
    assert pm["approval_health"]["declined_or_not_written"] == 1
    assert pm["tokens"]["total"] == 3000 and pm["tokens"]["per_verified_run"] == 1500  # + its chat action
    assert analyst["tokens"]["total"] == 2000  # the eval replay is excluded, like from its runs
    # the window's Monday owed a product-discovery run (spec 0007): none ran, so it is missed
    assert cards["product"]["deliverables"]["missed"] >= 1 and cards["product"]["runs"]["attempted"] == 0
    # a public-only token counts no account run
    public = (await client.get("/v1/agent/roles/scorecard", headers=H(PUBLIC_TOK))).json()["roles"]
    assert public["pm"]["runs"]["runs"] == 0 and public["pm"]["tokens"]["total"] == 0


async def test_the_briefing_and_scorecards_are_mcp_read_tools(client, db):  # noqa: F811
    from alt_agi.agent_tier.evidence import ledger
    from alt_agi.mcp_server.server import TOOL_NAMES

    assert {"get_briefing", "get_role_scorecards"} <= set(TOOL_NAMES)
    await _run("agr_catal00001", "catalyst-review", finished=_et("17:05"), verified=False)
    await _run("agr_debrief001", "session-debrief", finished=_et("16:31"), verified=True)
    run_id = await _activate("agr_chiefbrief1", skill="weekly-review")
    async with mcp_session(HERMES_TOK) as sess:
        brief = await sess.call_tool("get_briefing", {"session_date": DAY})
        assert not brief.is_error, brief.content
        out = brief.structured_content
        assert out["evidence_id"].startswith(f"ev_{run_id.removeprefix('agr_')}_")
        assert out["deliverables_summary"]["on_time"] >= 1 and out["deliverables_omitted_on_time"] >= 1
        assert all(d["status"] != "on_time" for d in out["deliverables"])  # compact by default
        full = (await sess.call_tool("get_briefing", {"session_date": DAY, "include_full": True})).structured_content
        assert any(d["status"] == "on_time" for d in full["deliverables"])
        cards = await sess.call_tool("get_role_scorecards", {"window_days": 10})
        assert not cards.is_error, cards.content
        scored = cards.structured_content
        assert scored["evidence_id"].startswith(f"ev_{run_id.removeprefix('agr_')}_")
        assert set(scored["roles"]["analyst"]) == {"deliverables", "runs", "findings", "experiments",
                                                   "approval_health", "tokens"}  # fmt: skip
        assert "missed_ids" not in scored["roles"]["analyst"]["deliverables"]  # headline numbers only
    tools = [e["tool"] for e in await ledger().list_for_run(run_id)]
    assert tools.count("get_briefing") == 2 and tools.count("get_role_scorecards") == 1
    rest = (await client.get("/v1/briefing", params={"session_date": DAY}, headers=H(HERMES_TOK))).json()
    assert rest["deliverables_summary"] == out["deliverables_summary"]


async def test_chief_reads_everything_and_holmesgpt_only_ops_facts(client, db):  # noqa: F811
    await _run("agr_debrief001", "session-debrief", finished=_et("16:31"), verified=True)
    # @chief: every read, never a write — whatever its token's scopes
    for path in ("/v1/agent/runs", "/v1/agent/value", "/v1/intelligence?environment=paper", "/v1/briefing",
                 "/v1/agent/roles/scorecard", "/v1/ops/freshness", "/v1/profiles", "/v1/experiments"):  # fmt: skip
        assert (await client.get(path, headers=H(CHIEF_TOK))).status_code == 200, path
    perf = await client.post("/v1/analytics/performance", json={"trades": []}, headers=H(CHIEF_TOK))
    assert perf.status_code != 403  # pure computation
    for method, path in (("POST", "/v1/snapshots"), ("POST", "/v1/intelligence"), ("POST", "/v1/experiments"),
                         ("POST", "/v1/copilot/requests"), ("PUT", "/v1/profiles/X-1"),
                         ("POST", "/v1/analytics/levers/skip-replays")):  # fmt: skip
        r = await client.request(method, path, json={}, headers=H(CHIEF_TOK))
        assert r.status_code == 403 and r.json()["detail"]["error"] == "READ_ONLY_PRINCIPAL", (method, path)
    async with mcp_session(CHIEF_TOK) as sess:
        begun = await sess.call_tool("begin_run", {"skill": "session-debrief", "session_date": DAY})
        assert begun.is_error  # chief is no agent principal: it starts no run
        read = await sess.call_tool("get_briefing", {"session_date": DAY})
        assert not read.is_error and "evidence_id" not in read.structured_content  # never in a run's ledger
    # HolmesGPT: ops facts only
    for path in ("/v1/session/today?strategy_id=ALT-ORB-01", "/v1/ops/freshness", "/v1/ops/alerts", "/v1/pipeline/status",
                 "/v1/agent/status"):  # fmt: skip
        assert (await client.get(path, headers=H(HOLMES_TOK))).status_code == 200, path
    sre = await _briefing(client, HOLMES_TOK)
    assert sre["role"] == "sre" and sre["decisions"] == [] and set(sre["info"]) == {"sre"}
    facts = sre["info"]["sre"]
    assert facts["kill_switch"]["trading_allowed"] is True and facts["positions_at_risk"]["available"] is False
    assert facts["escalations_unfiled_over_24h"] == [] and "alerts_firing" in facts
    assert (await client.get("/v1/briefing", params={"role": "pm"}, headers=H(HOLMES_TOK))).status_code == 403
    for path in ("/v1/intelligence", "/v1/snapshots", "/v1/agent/runs", "/v1/agent/roles/scorecard",
                 "/v1/experiments", "/v1/profiles"):  # fmt: skip
        r = await client.get(path, headers=H(HOLMES_TOK))
        assert r.status_code == 403 and r.json()["detail"]["error"] == "ROLE_PRINCIPAL_FORBIDDEN", path
    # positions at risk come from the session's PORTFOLIO snapshot of the scheduled strategy
    payload = {"account_equity": "100000", "cash": "50000", "strategy_exposure": "8000", "unrelated_exposure": "0",
               "pending_commitments": "0", "protection_coverage": "1", "completeness": "COMPLETE", "positions": [
                   {"symbol": "NVDA", "quantity": 10, "side": "long", "unrealized_pnl": "-120.5", "strategy_owned": True},
                   {"symbol": "AMD", "quantity": 5, "side": "long", "unrealized_pnl": "40", "strategy_owned": True}]}  # fmt: skip
    snap = {"snapshot_id": "portfolio-1", "snapshot_type": "PORTFOLIO", "source_ref": "it", "quality": "COMPLETE",
            "context": _ctx("PAPER_ACTUAL", "paper", strategy_id="ALT-ORB-01", session_date=DAY),
            "observed_at": _et("15:00"), "available_at": _et("15:00"), "payload": payload}  # fmt: skip
    assert (await client.post("/v1/snapshots", json=snap, headers=H(PIPE_TOK))).status_code == 201
    risk = (await _briefing(client, HOLMES_TOK))["info"]["sre"]["positions_at_risk"]
    assert risk["available"] and risk["open_positions"] == 2 and [p["symbol"] for p in risk["losing"]] == ["NVDA"]
    # startup: chief is read-only and never an agent; holmesgpt holds exactly read
    tokens = [SimpleNamespace(name="chief", scopes=frozenset({"write"})),
              SimpleNamespace(name="holmesgpt", scopes=frozenset({"write"}))]  # fmt: skip
    problems = "\n".join(role_registry().problems(tokens))
    assert "ALT_AGI_CHIEF_PRINCIPALS ['chief'] must hold exactly the read scope" in problems
    assert "['holmesgpt'] must hold exactly their role's scope" in problems
    settings_agent = settings.AGENT_PRINCIPALS
    try:
        settings.AGENT_PRINCIPALS = "hermes,chief"
        assert any("ALT_AGI_CHIEF_PRINCIPALS ['chief'] overlap" in p for p in role_registry().problems())
    finally:
        settings.AGENT_PRINCIPALS = settings_agent


async def test_one_lab_run_satisfies_only_its_own_slot(client, db):  # noqa: F811
    """#182: the three same-skill Lab slots each owe their own run (matched by label / subject)."""
    await _run("agr_labres0001", "strategy-research", finished=_et("09:40"), verified=True,
               subject="altagi-strategy-research-am-09:38", label="altagi-strategy-research-am")  # fmt: skip
    rows = _by_id((await _briefing(client))["deliverables"], "deliverable_id")
    assert rows[f"altagi-strategy-research-am:{DAY}"]["status"] == "on_time"
    assert rows[f"altagi-strategy-research-mid:{DAY}"]["status"] == "missed"
    assert rows[f"altagi-strategy-research-pm:{DAY}"]["status"] == "missed"
