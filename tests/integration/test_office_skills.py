"""The office skills (spec 0007): @chief's chief-brief (brief + wrap) and staff-review in the office slot,
@product's product-discovery and @coach's pot-preopen in the main slot — each grounded like every run,
with its own evidence check, no-op rule, schedule and deliverable."""

from __future__ import annotations

import dataclasses
import json
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

import pytest

from alt_agi.agent_tier import catalog, harness_runs, service
from alt_agi.config import settings
from alt_agi.market_calendar import ET
from alt_agi.ops.hermes_cron import Pot
from alt_agi.services import profile_facts
from alt_agi.services.principals import Principal
from alt_agi.services.profile_checks import check_strategy
from alt_agi.storage.agent_runs import AgentRunRepo
from alt_agi.storage.duckdb_database import get_duck
from tests.integration.test_agent_tier import (  # noqa: F401 — fixtures
    ADMIN_TOK,
    HERMES_TOK,
    TOKENS,
    H,
    auth_on,
    client,
    db,
    mcp_session,
)

CHIEF_TOK = "chief-token-0123456789abcdef"
UI_TOK = "alt-ui-token-0123456789abcdef"
BRIDGE_TOK = "altinfra-bridge-token-0123456789abcdef"
TUESDAY, OTHER_DAY = "2026-12-15", "2026-12-14"  # NYSE sessions, neither the month's first
MONTH_FIRST = "2026-12-01"  # the first trading day of December 2026
QUIET = "The office is quiet: no decision waits and every job is on track."
_REAL_REGISTRY = catalog.office_registry
_REAL_PROVIDERS = profile_facts.FactProviders


@pytest.fixture(autouse=True)
def office_principals(monkeypatch, auth_on):  # noqa: F811
    tokens = [
        *json.loads(TOKENS),
        {"name": "chief", "token": CHIEF_TOK, "scopes": ["read"], "environments": ["paper", "public"]},
        {"name": "alt-ui", "token": UI_TOK, "scopes": ["write"], "environments": ["paper"]},
        {"name": "altinfra-bridge", "token": BRIDGE_TOK, "scopes": ["read"]},
    ]
    monkeypatch.setattr(settings, "API_TOKENS", json.dumps(tokens))
    monkeypatch.setattr(settings, "CHIEF_PRINCIPALS", "chief")
    monkeypatch.setattr(settings, "COPILOT_PRINCIPALS", "alt-ui")
    monkeypatch.setattr(settings, "RUN_READER_PRINCIPALS", "altinfra-bridge")
    monkeypatch.setattr(settings, "AGENT_SCHEDULE_ENVIRONMENT", "paper")
    st = service.state()
    st.active = st.office = None
    yield
    st.active = st.office = None


def _text(res) -> str:
    return res.content[0].text


@pytest.fixture(autouse=True)
def _measures_unrestricted(monkeypatch):
    """These tests cover grounding, dedupe, environments and outcome mechanics, which are the same for every
    signal; they keep capability gaps as a convenient measure. Spec 0021's rule (agents' own signals can't be
    a success measure) is tested in tests/integration/test_value_evidence.py."""
    from alt_agi.services import proposals

    monkeypatch.setattr(proposals, "AGENT_WRITTEN_SIGNALS", frozenset())


async def _call(sess, tool: str, **args) -> dict:
    res = await sess.call_tool(tool, args)
    assert not res.is_error, res.content
    return res.structured_content


async def _begin(sess, skill: str, day: str, subject: str | None = None):
    args = {"skill": skill, "session_date": day, "label": "office-skills-test"}
    if subject is not None:
        args["subject"] = subject
    return await sess.call_tool("begin_run", args)


async def _publish(sess, kind: str, evidence: list[str], summary: str = QUIET, **extra):
    return await sess.call_tool(
        "publish_advisory_analysis", {"analysis_kind": kind, "summary": summary, "evidence_ids": evidence, **extra}
    )


def _quiet_office(monkeypatch) -> None:
    """The real chief role and its skills, every job firing on Saturday only and no other role's job: the
    Tuesday session owes nothing, so its whole-office briefing is quiet."""
    roles, jobs = _REAL_REGISTRY()
    roles = {name: dataclasses.replace(r, schedule=() if name != "chief" else r.schedule, pot_jobs=None)
             for name, r in roles.items()}  # fmt: skip
    jobs = {**jobs, **{s.job: dataclasses.replace(jobs[s.job], schedule="0 9 * * 6") for s in roles["chief"].schedule}}
    monkeypatch.setattr(catalog, "office_registry", lambda: (roles, jobs))


# ── @chief: chief-brief ─────────────────────────────────────────────────────


async def test_chief_brief_is_grounded_in_the_briefing_and_silent_when_empty(db, client, monkeypatch):  # noqa: F811
    _quiet_office(monkeypatch)
    async with mcp_session(CHIEF_TOK) as chief:
        begun = await _begin(chief, "chief-brief", TUESDAY, "brief")
        assert not begun.is_error, begun.content
        run_id = begun.structured_content["run_id"]
        assert begun.structured_content["environment"] == "paper"
        brief = (await _call(chief, "get_briefing", session_date=TUESDAY))["evidence_id"]
        other_session = (await _call(chief, "get_briefing", session_date=OTHER_DAY))["evidence_id"]
        snaps = (await _call(chief, "list_snapshots", snapshot_type="CANDIDATES"))["evidence_id"]
        # refused without a get_briefing read, citing another read beside it, or another session's briefing
        no_brief = await _publish(chief, "OFFICE_BRIEF", [snaps])
        assert no_brief.is_error and "must cite this run's get_briefing read" in _text(no_brief)
        mixed = await _publish(chief, "OFFICE_BRIEF", [brief, snaps])
        assert mixed.is_error and "cites only this run's get_briefing read" in _text(mixed)
        stale = await _publish(chief, "OFFICE_BRIEF", [other_session])
        assert stale.is_error and "must cite this run's get_briefing read" in _text(stale)
        # an OFFICE_BRIEF that reads as advice → 422
        advice = await _publish(chief, "OFFICE_BRIEF", [brief], summary="You should buy SPY before the open.")
        assert advice.is_error and "reads as personal advice" in _text(advice)
        # another kind is not this skill's output
        assert (await _publish(chief, "STAFF_REVIEW", [brief])).is_error
        # a quiet whole-office briefing → a justified no-op (the job replies [SILENT])
        noop = await chief.call_tool("report_no_op", {"reason": "nothing to report", "evidence_ids": [brief]})
        assert not noop.is_error, noop.content
        end = await _call(chief, "end_run")
        assert end["verified"] is True and end["outcome"] == "no_op", end
    row = await AgentRunRepo(get_duck()).get(run_id)
    assert row["requested_by"] == "chief" and row["args"]["subject"] == "brief"


async def test_chief_brief_and_wrap_are_two_deliverables(db, client):  # noqa: F811
    from alt_agi.api.briefing import office_schedule
    from alt_agi.services.deliverables import deliverables

    schedule = office_schedule()
    chief_jobs = {j.job: j for j in schedule.jobs if j.role == "chief"}
    # separate deadlines and subjects, from roles.yaml
    brief_job, wrap_job = chief_jobs["altagi-chief-brief"], chief_jobs["altagi-chief-wrap"]
    assert (brief_job.skill, brief_job.subject) == ("chief-brief", "brief")
    assert (wrap_job.skill, wrap_job.subject) == ("chief-brief", "wrap")
    assert chief_jobs["altagi-chief-brief"].deadline == time(8, 50)
    assert chief_jobs["altagi-chief-wrap"].deadline == time(18, 5)
    assert catalog.office_subjects("chief-brief") == {"brief", "wrap"}
    async with mcp_session(CHIEF_TOK) as chief:
        assert not (begun := await _begin(chief, "chief-brief", TUESDAY, "brief")).is_error, begun.content
        brief_run = begun.structured_content["run_id"]
        ev = (await _call(chief, "get_briefing", session_date=TUESDAY))["evidence_id"]
        summary = "Decisions and deliverables of the office for the session, as the briefing lists them."
        assert not (pub := await _publish(chief, "OFFICE_BRIEF", [ev], summary=summary)).is_error, pub.content
        assert (await _call(chief, "end_run"))["verified"] is True
        again = await _begin(chief, "chief-brief", TUESDAY, "brief")
        assert again.is_error and "duplicate" in _text(again)
    session = date.fromisoformat(TUESDAY)
    late = datetime.combine(session, time(23, 0), tzinfo=ET)
    rows = await deliverables(schedule, Principal("operator", frozenset({"admin"})), [session], now=late)
    by_job = {r["job"]: r for r in rows if r["role"] == "chief"}
    brief, wrap = by_job["altagi-chief-brief"], by_job["altagi-chief-wrap"]
    assert brief["deliverable_id"] != wrap["deliverable_id"] and brief["subject"] is None is wrap["subject"]
    assert brief["run_id"] == brief_run and brief["status"] in ("on_time", "late")
    assert wrap["status"] == "missed" and wrap["run_id"] is None  # the brief never counts for the wrap
    assert datetime.fromisoformat(brief["deadline"]).astimezone(ET).time() == time(8, 50)
    assert datetime.fromisoformat(wrap["deadline"]).astimezone(ET).time() == time(18, 5)
    assert "altagi-staff-review" not in by_job  # not the month's first session


# ── @chief: staff-review ────────────────────────────────────────────────────


async def test_staff_review_runs_only_on_the_months_first_session(db, client):  # noqa: F811
    from alt_agi.api.briefing import office_schedule
    from alt_agi.services.deliverables import deliverables

    assert catalog.office_first_session_only("staff-review") and not catalog.office_first_session_only("chief-brief")
    async with mcp_session(CHIEF_TOK) as chief:
        not_due = await _begin(chief, "staff-review", TUESDAY, "monthly")
        assert not_due.is_error and "not due" in _text(not_due)
        begun = await _begin(chief, "staff-review", MONTH_FIRST, "monthly")
        assert not begun.is_error, begun.content
        run_id = begun.structured_content["run_id"]
        snaps = (await _call(chief, "list_snapshots", snapshot_type="CANDIDATES"))["evidence_id"]
        cards = (await _call(chief, "get_role_scorecards", include_full=True))["evidence_id"]
        # no no-op: it always publishes
        noop = await chief.call_tool("report_no_op", {"reason": "nothing", "evidence_ids": [cards]})
        assert noop.is_error and "no no-op outcome" in _text(noop)
        uncited = await _publish(chief, "STAFF_REVIEW", [snaps], summary="Each role's scorecard for the window.")
        assert uncited.is_error and "get_role_scorecards" in _text(uncited)
        pub = await _publish(chief, "STAFF_REVIEW", [cards], summary="Each role's scorecard for the window.")
        assert not pub.is_error, pub.content
        end = await _call(chief, "end_run")
        assert end["verified"] is True and end["outcome"] == "published", end
    row = await AgentRunRepo(get_duck()).get(run_id)
    assert row["skill"] == "staff-review" and row["args"]["subject"] == "monthly"
    # the deliverable is owed only on the month's first session, by 12:30 ET
    first, other = date.fromisoformat(MONTH_FIRST), date.fromisoformat("2026-12-02")
    admin = Principal("operator", frozenset({"admin"}))
    rows = await deliverables(office_schedule(), admin, [first, other], now=datetime(2026, 12, 3, tzinfo=UTC))
    staff = [r for r in rows if r["job"] == "altagi-staff-review"]
    assert [r["session_date"] for r in staff] == [MONTH_FIRST]
    assert datetime.fromisoformat(staff[0]["deadline"]).astimezone(ET).time() == time(12, 30)
    assert staff[0]["run_id"] == run_id


# ── @product: product-discovery ─────────────────────────────────────────────


async def _gap(sess, what: str) -> str:
    ev = (await _call(sess, "list_snapshots", snapshot_type="CANDIDATES"))["evidence_id"]
    gap = await _call(sess, "report_capability_gap", what=what, why="Asked for it; no tool returns it.",
                      evidence_ids=[ev])  # fmt: skip
    return gap["gap_id"]


def _proposal(ids: list[str], grounded: list[str], *, title: str = "Let agents read order-book depth",
              signal: str = "capability_gaps", key: str | None = None) -> dict[str, Any]:  # fmt: skip
    measure: dict[str, Any] = {"signal": signal, "window_days": 14}
    if key is not None:
        measure["key"] = key
    return {
        "title": title,
        "problem": "Agents are asked for order-book depth and cannot answer.",
        "proposed_change": "A read tool for order-book depth from a public provider.",
        "success_measure": measure,
        "signal_record_ids": ids,
        "grounded_in": grounded,
    }


async def _propose(sess, proposal: dict[str, Any]):
    return await _publish(sess, "PRODUCT_PROPOSAL", proposal["grounded_in"],
                          summary="A product proposal from this week's signals.", product_proposal=proposal)  # fmt: skip


async def test_an_agent_product_proposal_must_cite_signals_it_read_in_its_run(db, client):  # noqa: F811
    from alt_agi.agent_tier.evidence import ledger

    async with mcp_session(HERMES_TOK) as pm:
        begun = await _begin(pm, "product-discovery", OTHER_DAY)
        assert not begun.is_error, begun.content
        run_id = begun.structured_content["run_id"]
        gap = await _gap(pm, "Read the Level 2 order book for a symbol")
        snaps = (await _call(pm, "list_snapshots", snapshot_type="CANDIDATES"))["evidence_id"]
        signals = await _call(pm, "get_product_signals", include_full=True)
        sig = signals["evidence_id"]
        key = signals["signals"]["capability_gaps"]["groups"][0]["key"]
        # without a get_product_signals read of this run
        unread = await _propose(pm, _proposal([gap], [snaps]))
        assert unread.is_error and "must cite this run's get_product_signals read" in _text(unread)
        # a signals read of ANOTHER run, even one holding the record
        foreign = await ledger().record(
            run_id="agr_someotherrun01", tool="get_product_signals", args={"window_days": 30, "include_full": True},
            payload=signals, source="alt-agi:product-signals", source_reference="product/signals",
            as_of=None, known_at=datetime.now(UTC),
        )  # fmt: skip
        other_run = await _propose(pm, _proposal([gap], [foreign["evidence_id"]]))
        assert other_run.is_error and "must cite this run's get_product_signals read" in _text(other_run)
        # record ids and the success measure must come from the cited read
        forged = await _propose(pm, _proposal([gap, "gap_forged0001"], [sig]))
        assert forged.is_error and "gap_forged0001" in _text(forged) and "not in the cited" in _text(forged)
        bad_signal = await _propose(pm, _proposal([gap], [sig], signal="refusals", key="no-such-key"))
        assert bad_signal.is_error and "success_measure.key" in _text(bad_signal)
        # numbers are checked like every agent write
        numbers = _proposal([gap], [sig], title="Cut order-book refusals by 73 percent")
        assert (res := await _propose(pm, numbers)).is_error and "73" in _text(res)
        ok = await _propose(pm, _proposal([gap], [sig], key=key))
        assert not ok.is_error, ok.content
        end = await _call(pm, "end_run")
        assert end["verified"] is True and end["outcome"] == "published", end
    record = (await client.get(f"/v1/intelligence/{ok.structured_content['id']}", headers=H(ADMIN_TOK))).json()
    assert record["producer_run_id"] == run_id and record["skill_name"] == "product-discovery"
    assert record["typed_output"]["product_proposal"]["signal_record_ids"] == [gap]
    # the proposals ledger keeps its own sync-time grounding: it is OPEN
    listed = (await client.get("/v1/product/proposals", headers=H(UI_TOK))).json()["proposals"]
    assert [p["status"] for p in listed if p["proposal_id"] == record["intelligence_id"]] == ["OPEN"]


async def test_product_discovery_cites_signals_and_skips_rejected_ideas(db, client):  # noqa: F811
    from tests.contract.test_skills import SKILLS_DIR

    text = (SKILLS_DIR / "product-discovery" / "SKILL.md").read_text()
    procedure = text[text.index("## Procedure") : text.index("## Rules")]
    assert procedure.index("get_product_signals") < procedure.index("list_product_proposals")
    assert "REJECTED" in procedure and "previously_rejected" in procedure and "new evidence" in procedure
    assert "signal_record_ids" in procedure and "grounded_in" in procedure
    async with mcp_session(HERMES_TOK) as pm:
        assert not (await _begin(pm, "product-discovery", OTHER_DAY)).is_error
        g1 = await _gap(pm, "Read the Level 2 order book for a symbol")
        sig = (await _call(pm, "get_product_signals", include_full=True))["evidence_id"]
        first = await _propose(pm, _proposal([g1], [sig]))
        assert not first.is_error, first.content
        assert (await _call(pm, "end_run"))["verified"] is True
    pid = first.structured_content["id"]
    r = await client.post(f"/v1/product/proposals/{pid}/decision", json={"decision": "reject", "reason": "costly"},
                          headers=H(UI_TOK))  # fmt: skip
    assert r.status_code == 200, r.text
    async with mcp_session(HERMES_TOK) as pm:
        assert not (await _begin(pm, "product-discovery", TUESDAY)).is_error
        sig = (await _call(pm, "get_product_signals", include_full=True))["evidence_id"]
        props = await _call(pm, "list_product_proposals")
        assert props["proposals"][0]["status"] == "REJECTED" and props["proposals"][0]["decision_reason"] == "costly"
        # the same idea without new evidence: a duplicate carrying the rejection
        same = await _propose(pm, _proposal([g1], [sig, props["evidence_id"]]))
        assert not same.is_error, same.content
        g2 = await _gap(pm, "Read the Level 2 order book for a symbol, again")
        sig2 = (await _call(pm, "get_product_signals", include_full=True))["evidence_id"]
        renewed = await _propose(pm, _proposal([g1, g2], [sig2, props["evidence_id"]]))
        assert not renewed.is_error, renewed.content
        assert (await _call(pm, "end_run"))["verified"] is True
    dup = (await client.get(f"/v1/product/proposals/{same.structured_content['id']}", headers=H(UI_TOK))).json()
    assert dup["status"] == "DUPLICATE" and dup["previously_rejected"]["reason"] == "costly"
    new = (await client.get(f"/v1/product/proposals/{renewed.structured_content['id']}", headers=H(UI_TOK))).json()
    assert new["status"] == "OPEN" and new["previously_rejected"]["proposal_id"] == pid


async def test_product_discovery_publishes_at_most_three_proposals(db, client):  # noqa: F811
    async with mcp_session(HERMES_TOK) as pm:
        assert not (await _begin(pm, "product-discovery", OTHER_DAY)).is_error
        gaps = [await _gap(pm, f"Missing capability number {n}") for n in ("one", "two", "three", "four")]
        sig = (await _call(pm, "get_product_signals", include_full=True))["evidence_id"]
        for n, gap in enumerate(gaps[:3]):
            res = await _propose(pm, _proposal([gap], [sig], title=f"Proposal {'abc'[n]}"))
            assert not res.is_error, res.content
        fourth = await _propose(pm, _proposal([gaps[3]], [sig], title="Proposal d"))
        assert fourth.is_error and "at most 3 PRODUCT_PROPOSALs per run" in _text(fourth)
        end = await _call(pm, "end_run")
        assert end["verified"] is True and end["outcome"] == "published", end  # three proposals verify


async def test_product_discovery_no_op_needs_no_uncited_signal(db, client):  # noqa: F811
    async with mcp_session(HERMES_TOK) as pm:  # a first run proposes from the one signal record
        assert not (await _begin(pm, "product-discovery", OTHER_DAY)).is_error
        gap = await _gap(pm, "Read the Level 2 order book for a symbol")
        sig = (await _call(pm, "get_product_signals", include_full=True))["evidence_id"]
        assert not (await _propose(pm, _proposal([gap], [sig]))).is_error
        assert (await _call(pm, "end_run"))["verified"] is True
    async with mcp_session(HERMES_TOK) as pm:
        begun = await _begin(pm, "product-discovery", TUESDAY)
        assert not begun.is_error, begun.content
        # every read first (a refused report_no_op is itself a tool-failure signal afterwards)
        compact = (await _call(pm, "get_product_signals"))["evidence_id"]
        short = (await _call(pm, "get_product_signals", include_full=True, window_days=7))["evidence_id"]
        full = (await _call(pm, "get_product_signals", include_full=True, window_days=30))["evidence_id"]
        props = (await _call(pm, "list_product_proposals"))["evidence_id"]
        for cited in ([compact, props], [short, props], [full]):  # compact, shorter window, missing read
            refused = await pm.call_tool("report_no_op", {"reason": "nothing new", "evidence_ids": cited})
            assert refused.is_error and "no-op not justified" in _text(refused), cited
        accepted = await pm.call_tool("report_no_op", {"reason": "nothing new", "evidence_ids": [full, props]})
        assert not accepted.is_error, accepted.content
        end = await _call(pm, "end_run")
        assert end["verified"] is True and end["outcome"] == "no_op", end
    async with mcp_session(HERMES_TOK) as pm:  # a new signal record nobody cited yet
        assert not (await _begin(pm, "product-discovery", "2026-12-16")).is_error
        new_gap = await _gap(pm, "Export the journal as a spreadsheet")
        full = (await _call(pm, "get_product_signals", include_full=True))["evidence_id"]
        props = (await _call(pm, "list_product_proposals"))["evidence_id"]
        refused = await pm.call_tool("report_no_op", {"reason": "nothing new", "evidence_ids": [full, props]})
        assert refused.is_error and new_gap in _text(refused)


# ── @coach: pot-preopen ─────────────────────────────────────────────────────

POT = "DAY-1"
FRIDAY, THURSDAY, WEDNESDAY = date(2026, 12, 18), date(2026, 12, 17), date(2026, 12, 16)


def _providers(on: date, earnings_today: tuple[str, ...] = ()) -> Any:
    """Recorded provider answers — no network."""

    async def closes(symbols: list[str], days: int, _on: date) -> dict[str, Any]:
        return {"symbols": {s: {"available": True, "dates": [on.isoformat()], "closes": [100.0]} for s in symbols}}

    async def filings(symbol: str) -> dict[str, Any]:
        return {"available": True, "filings": []}

    return _REAL_PROVIDERS(
        closes=closes,
        filings=filings,
        earnings=lambda s: {"available": True, "dates": [on.isoformat()] if s in earnings_today else []},
        dividends=lambda s: {"available": True, "dividends": []},
        halts=lambda: {"available": True, "halts": []},
        macro=lambda: [{"available": True, "events": []}],
    )


async def _day_pot(client, sid: str = POT, template: str = "day_trader") -> None:  # noqa: F811
    body = {"template": template, "rules": [{"kind": "stand_down_names", "symbols": ["SPY"]}]}
    r = await client.put(f"/v1/profiles/{sid}", json=body, headers=H(UI_TOK))
    assert r.status_code == 200, r.text


async def _check(on: date, phase: str, *, dirty: bool = False, sid: str = POT) -> dict:
    out = await check_strategy(sid, on, providers=_providers(on, ("SPY",) if dirty else ()), phase=phase)
    assert out["published"] is True and out["clean"] is (not dirty), out
    return out


async def _check_run(client, read: dict) -> str:  # noqa: F811
    """The producer_run_id of the check a get_profile read showed (its phase and session)."""
    r = await client.get(f"/v1/intelligence/{read['check']['intelligence_id']}", headers=H(ADMIN_TOK))
    assert r.status_code == 200, r.text
    return r.json()["producer_run_id"]


async def test_pot_preopen_waits_for_the_stored_pre_open_check(db, client):  # noqa: F811
    await _day_pot(client)
    day = FRIDAY.isoformat()
    async with mcp_session(HERMES_TOK) as coach:
        nothing = await _begin(coach, "pot-preopen", day, POT)
        assert nothing.is_error and "no stored pre-open check" in _text(nothing)
        await _check(FRIDAY, "post_close")  # only a post-close check: still no pre-open voice
        post_close = await _begin(coach, "pot-preopen", day, POT)
        assert post_close.is_error and "no stored pre-open check" in _text(post_close)
        await _check(FRIDAY, "pre_open")
        begun = await _begin(coach, "pot-preopen", day, POT)
        assert not begun.is_error, begun.content
        assert begun.structured_content["strategy_id"] == POT and begun.structured_content["environment"] == "paper"
        service.state().active = None
        await _check(THURSDAY, "event")  # an event re-check of the session counts too
        assert not (await _begin(coach, "pot-preopen", THURSDAY.isoformat(), POT)).is_error


async def test_pot_preopen_speaks_only_when_the_pre_open_check_is_not_clean(db, client):  # noqa: F811
    await _day_pot(client)
    for on, phase in ((FRIDAY, "pre_open"), (THURSDAY, "event")):  # a clean pre-open or event check
        await _check(on, phase)
        async with mcp_session(HERMES_TOK) as coach:
            assert not (begun := await _begin(coach, "pot-preopen", on.isoformat(), POT)).is_error, begun.content
            read = await _call(coach, "get_profile", session_date=on.isoformat())
            run = f"profile-check-{phase.replace('_', '-')}-{on.isoformat()}"
            assert await _check_run(client, read) == run
            noop = await coach.call_tool("report_no_op", {"reason": "clean", "evidence_ids": [read["evidence_id"]]})
            assert not noop.is_error, noop.content
            end = await _call(coach, "end_run")
            assert end["verified"] is True and end["outcome"] == "no_op", end
    # another session's clean check, or the session's post-close check, is not a justified no-op
    await _check(WEDNESDAY, "pre_open")
    async with mcp_session(HERMES_TOK) as coach:
        assert not (await _begin(coach, "pot-preopen", WEDNESDAY.isoformat(), POT)).is_error
        other = await _call(coach, "get_profile", session_date=FRIDAY.isoformat())
        refused = await coach.call_tool("report_no_op", {"reason": "clean", "evidence_ids": [other["evidence_id"]]})
        assert refused.is_error and "no-op not justified" in _text(refused)
        await _check(WEDNESDAY, "post_close")  # the post-close check supersedes the pre-open one
        post = await _call(coach, "get_profile", session_date=WEDNESDAY.isoformat())
        assert await _check_run(client, post) == f"profile-check-{WEDNESDAY.isoformat()}"
        assert post["check"]["typed_output"]["clean"] is True
        refused = await coach.call_tool("report_no_op", {"reason": "clean", "evidence_ids": [post["evidence_id"]]})
        assert refused.is_error and "pre-open" in _text(refused)
    service.state().active = None
    # a pre-open check that is not clean: it speaks (PROFILE_REVIEW)
    monday = date(2026, 12, 14)
    await _check(monday, "pre_open", dirty=True)
    async with mcp_session(HERMES_TOK) as coach:
        assert not (await _begin(coach, "pot-preopen", monday.isoformat(), POT)).is_error
        read = await _call(coach, "get_profile", session_date=monday.isoformat())
        ev = read["evidence_id"]
        noop = await coach.call_tool("report_no_op", {"reason": "clean", "evidence_ids": [ev]})
        assert noop.is_error
        pub = await _publish(coach, "PROFILE_REVIEW", [ev], summary="SPY reports earnings today; it is a stand-down name.",
                             observations=[{"statement": "SPY is on the stand-down list.", "grounded_in": [ev]}])  # fmt: skip
        assert not pub.is_error, pub.content
        advice = await _publish(coach, "PROFILE_REVIEW", [ev], summary="You should sell SPY before the open.")
        assert advice.is_error and "reads as personal advice" in _text(advice)
        end = await _call(coach, "end_run")
        assert end["verified"] is True and end["outcome"] == "published", end


async def test_pot_preopen_deliverable_owed_per_channelled_pre_open_pot(db, client):  # noqa: F811
    from alt_agi.api.briefing import office_schedule
    from alt_agi.services.deliverables import deliverables

    session = FRIDAY
    pots = {"DAY-A": "day_trader", "DAY-B": "day_trader", "SWING-C": "swing_trader", "DAY-D": "day_trader"}
    for sid, template in pots.items():
        await _day_pot(client, sid, template)
    channels = {"DAY-A": "a" * 26, "SWING-C": "c" * 26, "DAY-D": "d" * 26}  # DAY-B: no channel recorded
    for sid, channel in channels.items():
        r = await client.put(f"/v1/profiles/{sid}/channel", json={"channel_id": channel}, headers=H(BRIDGE_TOK))
        assert r.status_code == 200, r.text
    month_ago = datetime.combine(session - timedelta(days=30), time(8), tzinfo=ET)
    after_slot = datetime.combine(session, time(12), tzinfo=ET)  # DAY-D: created after the session's slot
    born = {"DAY-A": month_ago, "SWING-C": month_ago, "DAY-D": after_slot}
    db_ = get_duck()
    for sid, at in born.items():
        await db_.run_async(lambda s=sid, a=at: db_._db.execute(
            "UPDATE persona_profiles SET recorded_at=? WHERE strategy_id=?", [a, s]))  # fmt: skip
    schedule = office_schedule()
    assert schedule.pre_open_slot is not None and schedule.pre_open_slot.deadline == time(9, 28)
    admin = Principal("operator", frozenset({"admin"}))
    late = datetime.combine(session, time(23), tzinfo=ET)
    rows = [r for r in await deliverables(schedule, admin, [session], now=late) if r["skill"] == "pot-preopen"]
    assert [r["subject"] for r in rows] == ["DAY-A"]  # not B (no channel), C (no pre-open), D (created later)
    row = rows[0]
    assert row["job"] == Pot("DAY-A").preopen_name and row["role"] == "coach" and row["status"] == "missed"
    assert datetime.fromisoformat(row["deadline"]).astimezone(ET).time() == time(9, 28)
    # a justified no-op counts as delivered
    await _check(session, "pre_open", sid="DAY-A")
    async with mcp_session(HERMES_TOK) as coach:
        assert not (await _begin(coach, "pot-preopen", session.isoformat(), "DAY-A")).is_error
        ev = (await _call(coach, "get_profile", session_date=session.isoformat()))["evidence_id"]
        assert not (await coach.call_tool("report_no_op", {"reason": "clean", "evidence_ids": [ev]})).is_error
        assert (await _call(coach, "end_run"))["outcome"] == "no_op"
    rows = [r for r in await deliverables(schedule, admin, [session], now=late) if r["skill"] == "pot-preopen"]
    assert rows[0]["status"] in ("on_time", "late") and rows[0]["outcome"] == "no_op"
    # a weekend owes nothing
    assert not [r for r in await deliverables(schedule, admin, [date(2026, 12, 19)]) if r["skill"] == "pot-preopen"]


def _started(row: dict) -> datetime:
    started = row["started_at"]
    return started if isinstance(started, datetime) else datetime.fromisoformat(started)


async def test_a_pot_preopen_run_times_out_after_its_own_limit(db, client):  # noqa: F811
    await _day_pot(client)
    await _check(FRIDAY, "pre_open")
    assert harness_runs.run_timeout_seconds("pot-preopen") == 240
    assert harness_runs.run_timeout_seconds("profile-review") == settings.AGENT_RUN_TIMEOUT_SECONDS
    async with mcp_session(HERMES_TOK) as coach:
        begun = await _begin(coach, "pot-preopen", FRIDAY.isoformat(), POT)
        assert not begun.is_error, begun.content
    run_id = begun.structured_content["run_id"]
    row = await AgentRunRepo(get_duck()).get(run_id)
    started = _started(row)
    assert await harness_runs.expire_abandoned(started + timedelta(seconds=239)) is None
    assert await harness_runs.expire_abandoned(started + timedelta(seconds=241)) == run_id
    row = await AgentRunRepo(get_duck()).get(run_id)
    assert row["status"] == "timeout" and "240s" in row["error"] and service.state().active is None
    # other skills keep AGENT_RUN_TIMEOUT_SECONDS
    async with mcp_session(HERMES_TOK) as pm:
        other = await _begin(pm, "weekly-review", FRIDAY.isoformat())
        assert not other.is_error, other.content
    other_id = other.structured_content["run_id"]
    row = await AgentRunRepo(get_duck()).get(other_id)
    started = _started(row)
    assert await harness_runs.expire_abandoned(started + timedelta(seconds=241)) is None
    limit = settings.AGENT_RUN_TIMEOUT_SECONDS
    assert await harness_runs.expire_abandoned(started + timedelta(seconds=limit + 1)) == other_id
