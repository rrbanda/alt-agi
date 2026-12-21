"""Persona cadence (spec 0004): every template says when its pots are looked at — an 08:45 ET pre-open
check for intraday pots, a re-check right after a holdings or idea change on trading pots (its result on
the change card), a review only when the post-close check is not clean, and periodic moments — and
``get_pot_reviews`` lists, per pot, what is due by cadence and the pot's chat channel, which only the
alt-infra bridge records."""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime
from typing import Any

import pytest

from alt_agi.api.auth import required_scope
from alt_agi.config import settings
from alt_agi.contracts.profile import DEFAULT_CADENCE, TEMPLATES, Cadence, ProfileTemplate
from alt_agi.market_calendar import session_date_et
from alt_agi.scheduler.jobs import build_scheduler, profile_pre_open_job
from alt_agi.services import profile_checks, profile_facts
from alt_agi.services.profile_checks import check_strategy, latest_check, publish_due_checks, publish_pre_open_checks
from tests.integration.test_agent_tier import (  # noqa: F401 — fixtures
    ADMIN_TOK,
    HERMES_TOK,
    READ_TOK,
    TOKENS,
    H,
    auth_on,
    client,
    db,
)
from tests.integration.test_profiles import ON, ON_S, SID, _providers, _setup_swing

UI_TOK = "alt-ui-token-0123456789abcdef"
OTHER_TOK = "other-ui-token-0123456789abcdef"
BRIDGE_TOK = "altinfra-bridge-token-0123456789abcdef"
TODAY = date.fromisoformat(session_date_et())
_REAL_PROVIDERS = profile_facts.FactProviders
DAY_RULES = [
    {"kind": "loss_limit", "amount": "500"},
    {"kind": "stand_down_names", "symbols": ["SPY"]},
    {"kind": "macro_blackout", "minutes": 5},
]


@pytest.fixture(autouse=True)
def principals(monkeypatch, auth_on):  # noqa: F811
    tokens = [
        *json.loads(TOKENS),
        {"name": "alt-ui", "token": UI_TOK, "scopes": ["write"], "environments": ["paper"]},
        {"name": "altinfra-bridge", "token": BRIDGE_TOK, "scopes": ["read"]},
        {"name": "other-ui", "token": OTHER_TOK, "scopes": ["write"], "environments": ["paper"]},
    ]
    monkeypatch.setattr(settings, "API_TOKENS", json.dumps(tokens))
    monkeypatch.setattr(settings, "COPILOT_PRINCIPALS", "alt-ui,other-ui")
    monkeypatch.setattr(settings, "RUN_READER_PRINCIPALS", "altinfra-bridge")


def _offline(
    on: date, earnings_today: tuple[str, ...] = (), macro: tuple[dict[str, Any], ...] = (), slow: Any = None
) -> Any:
    """Recorded provider answers — no network. ``slow``: an awaitable factory the closes fetch waits on."""

    async def closes(symbols: list[str], days: int, _on: date) -> dict[str, Any]:
        if slow is not None:
            await slow()
        return {"symbols": {s: {"available": True, "dates": [on.isoformat()], "closes": [100.0]} for s in symbols}}

    async def filings(symbol: str) -> dict[str, Any]:
        return {"available": True, "filings": []}

    return lambda: _REAL_PROVIDERS(
        closes=closes,
        filings=filings,
        earnings=lambda s: {"available": True, "dates": [on.isoformat()] if s in earnings_today else []},
        dividends=lambda s: {"available": True, "dividends": []},
        halts=lambda: {"available": True, "halts": []},
        macro=lambda: [{"available": True, "events": list(macro)}],
    )


async def _pot(client, sid: str, template: str, rules: list[dict[str, Any]], owner: str | None = None) -> None:  # noqa: F811
    body: dict[str, Any] = {"template": template, "rules": rules}
    if owner:
        body |= {"owner": owner, "label": sid.title()}
    r = await client.put(f"/v1/profiles/{sid}", json=body, headers=H(UI_TOK))
    assert r.status_code == 200, r.text


async def test_every_template_declares_a_cadence(client):  # noqa: F811
    assert ProfileTemplate.model_fields["cadence"].is_required()  # no template can leave it out
    # the default is what every pot got before cadences existed
    assert DEFAULT_CADENCE == Cadence(pre_open=False, event_recheck=False, post_close="review_if_not_clean",
                                      periodic=("weekly", "monthly", "quarterly"))  # fmt: skip
    for name, template in TEMPLATES.items():
        cadence = template.cadence
        assert isinstance(cadence, Cadence), name
        assert cadence.pre_open == (template.horizon == "intraday"), name  # pre-open: intraday only
        assert cadence.event_recheck == (template.category == "trader"), name  # re-check: trading pots
        assert cadence.post_close == "review_if_not_clean" and cadence.periodic, name
    assert TEMPLATES["day_trader"].cadence.periodic == ("monthly",)
    assert TEMPLATES["swing_trader"].cadence.periodic == ("weekly", "monthly")
    assert TEMPLATES["asset_allocator"].cadence.periodic == ("monthly", "quarterly")
    assert TEMPLATES["income_investor"].cadence.periodic == ("monthly",)
    listed = (await client.get("/v1/profiles/templates", headers=H(READ_TOK))).json()["templates"]
    assert len(listed) == len(TEMPLATES) and all({"pre_open", "event_recheck", "periodic"} <= set(t["cadence"])
                                                 for t in listed)  # fmt: skip


async def test_the_pre_open_check_covers_intraday_pots_only(client, db, monkeypatch):  # noqa: F811
    cpi = {"date": ON_S, "time_et": "08:30", "title": "CPI"}  # a print this morning
    monkeypatch.setattr(profile_facts, "FactProviders", _offline(ON, earnings_today=("SPY",), macro=(cpi,)))
    await _pot(client, "DAY-1", "day_trader", DAY_RULES)
    await _pot(client, "FUT-1", "futures_day_trader", [{"kind": "macro_blackout", "minutes": 10}])
    await _pot(client, "SWING-1", "swing_trader", [{"kind": "max_weight", "max_pct": "30"}])
    await _pot(client, "ALLOC-1", "asset_allocator", [])
    out = await publish_pre_open_checks(ON)
    assert sorted(r["strategy_id"] for r in out) == ["DAY-1", "FUT-1"] and all(r["published"] for r in out)
    row = await latest_check("DAY-1", "paper", ON)
    assert row["producer_run_id"] == f"profile-check-pre-open-{ON_S}" and "pre-open" in row["summary"]
    results = {r["rule"]: r for r in row["typed_output"]["results"]}
    assert {"stand_down_names", "macro_blackout", "loss_limit"} <= set(results)
    stand_down = results["stand_down_names"]
    assert stand_down["status"] == "breach" and "earnings today" in stand_down["summary"]
    # before the open, the macro blackout is about today's prints (the evening check warns about tomorrow's)
    blackout = results["macro_blackout"]
    assert blackout["status"] == "attention" and f"Stand aside on {ON_S}" in blackout["summary"], blackout
    counts = row["typed_output"]["counts"]
    assert counts["attention"] == sum(1 for r in results.values() if r["status"] == "attention")
    assert await latest_check("SWING-1", "paper", ON) is None and await latest_check("ALLOC-1", "paper", ON) is None
    # the 16:05 check covers every pot and supersedes the pre-open record
    await publish_due_checks(ON)
    after = await latest_check("DAY-1", "paper", ON)
    assert after["supersedes_id"] == row["intelligence_id"] and after["producer_run_id"] == f"profile-check-{ON_S}"
    evening = {r["rule"]: r for r in after["typed_output"]["results"]}
    assert evening["macro_blackout"]["status"] == "ok"  # no print on the next session (2026-12-21)
    assert evening["stand_down_names"] == stand_down  # other rules evaluate the same either way
    assert await latest_check("SWING-1", "paper", ON) is not None
    # the job: 08:45 ET on trading days, registered next to the 16:05 check
    job = profile_pre_open_job()
    assert job.name == "profile.pre_open_checks" and job.trigger.at_et() == "08:45"
    names = build_scheduler(lambda: None, file_db=False).job_names
    assert names.index("profile.pre_open_checks") < names.index("profile.checks")


async def test_a_reported_fill_that_breaks_the_loss_limit_says_so_on_the_card(client, db, monkeypatch):  # noqa: F811
    monkeypatch.setattr(profile_facts, "FactProviders", _offline(TODAY))
    me = {"person_id": "raghu", "display_name": "Raghu", "principals": ["alt-ui"], "strategies": []}
    assert (await client.put("/v1/persons/raghu", json=me, headers=H(ADMIN_TOK))).status_code == 200
    await _pot(client, "RAGHU-DAY", "day_trader", [{"kind": "loss_limit", "amount": "500"}], owner="raghu")
    await _pot(client, "RAGHU-LONG", "fundamental_investor", [{"kind": "max_weight", "max_pct": "30"}], owner="raghu")
    day = TODAY.isoformat()
    fills = [
        {"fill_id": "b1", "symbol": "AAPL", "side": "buy", "quantity": "100", "price": "200",
         "filled_at": f"{day}T15:00:00Z"},
        {"fill_id": "s1", "symbol": "AAPL", "side": "sell", "quantity": "100", "price": "194",
         "filled_at": f"{day}T15:30:00Z"},
    ]  # fmt: skip
    r = await client.post("/v1/persons/me/changes/holdings", json={"strategy_id": "RAGHU-DAY", "fills_added": fills},
                          headers=H(UI_TOK))  # fmt: skip
    assert r.status_code == 200, r.text
    card = r.json()
    check = next(d for d in card["diff"] if d["field"] == "check")
    assert check["old"] is None  # no check stored before the change today
    now = check["new"]
    assert now["clean"] is False and now["counts"]["breach"] == 1
    flag = next(f for f in now["flags"] if f["rule"] == "loss_limit")
    assert flag["status"] == "breach" and "past the" in flag["summary"] and "loss limit" in flag["summary"]
    assert flag["values"]["realized_pnl"] == "-600.00"
    stored = await latest_check("RAGHU-DAY", "paper", TODAY)
    assert stored["intelligence_id"] == now["check_id"]
    assert stored["producer_run_id"] == f"profile-check-event-{day}"
    assert now["status"] == "done"
    # the change was recorded before the re-check ran: the ledger keeps the line as pending, and the
    # result is the pot's stored ProfileCheck
    kept = (await client.get("/v1/persons/me/changes", headers=H(UI_TOK))).json()["changes"][0]
    assert kept["change_id"] == card["change_id"] and kept["diff"][-1]["new"]["status"] == "pending"
    # an idea change re-checks too, and the card shows the check before -> now
    idea = {"symbol": "MSFT", "side": "long", "thesis": "Opening drive.", "opened_on": day}
    r = await client.post("/v1/persons/me/changes/idea", json={"strategy_id": "RAGHU-DAY", "symbol": "MSFT",
                          "new": idea}, headers=H(UI_TOK))  # fmt: skip
    assert r.status_code == 200, r.text
    again = next(d for d in r.json()["diff"] if d["field"] == "check")
    assert again["old"]["check_id"] == now["check_id"] and again["new"]["check_id"] != now["check_id"]
    # an investor pot has no event re-check: no check line on its card
    buy = {"strategy_id": "RAGHU-LONG", "positions": [{"symbol": "MSFT", "new": {"quantity": "5", "side": "long"}}]}
    r = await client.post("/v1/persons/me/changes/holdings", json=buy, headers=H(UI_TOK))
    assert r.status_code == 200, r.text
    assert [d["field"] for d in r.json()["diff"]] == ["position:MSFT"]
    assert await latest_check("RAGHU-LONG", "paper", TODAY) is None


async def _two_people(client) -> None:  # noqa: F811
    for pid, principal in (("raghu", "alt-ui"), ("sam", "other-ui")):
        me = {"person_id": pid, "display_name": pid.title(), "principals": [principal], "strategies": []}
        assert (await client.put(f"/v1/persons/{pid}", json=me, headers=H(ADMIN_TOK))).status_code == 200
        await _pot(client, f"{pid.upper()}-DAY", "day_trader", [{"kind": "loss_limit", "amount": "500"}], owner=pid)


async def _changes(client, tok: str) -> list[str]:  # noqa: F811
    return [c["change_id"] for c in (await client.get("/v1/persons/me/changes", headers=H(tok))).json()["changes"]]


async def test_a_slow_re_check_does_not_hold_up_another_persons_change(client, db, monkeypatch):  # noqa: F811
    entered, release = asyncio.Event(), asyncio.Event()

    async def slow() -> None:  # the held name's closes fetch hangs until released
        entered.set()
        await release.wait()

    monkeypatch.setattr(profile_facts, "FactProviders", _offline(TODAY, slow=slow))
    await _two_people(client)
    hold = {"strategy_id": "RAGHU-DAY", "positions": [{"symbol": "SLOW", "new": {"quantity": "10", "side": "long"}}]}
    first = asyncio.create_task(client.post("/v1/persons/me/changes/holdings", json=hold, headers=H(UI_TOK)))
    await asyncio.wait_for(entered.wait(), 5)  # raghu's re-check is fetching facts now
    assert len(await _changes(client, UI_TOK)) == 1  # ... and his change is already recorded
    fill = {"fill_id": "s1", "symbol": "AAPL", "side": "buy", "quantity": "1", "price": "10",
            "filled_at": f"{TODAY.isoformat()}T15:00:00Z"}  # fmt: skip
    other = client.post("/v1/persons/me/changes/holdings", json={"strategy_id": "SAM-DAY", "fills_added": [fill]},
                        headers=H(OTHER_TOK))  # fmt: skip
    r = await asyncio.wait_for(other, 5)  # not blocked by the pot-change lock
    assert r.status_code == 200, r.text
    assert next(d for d in r.json()["diff"] if d["field"] == "check")["new"]["status"] == "done"
    release.set()
    r = await asyncio.wait_for(first, 5)
    assert r.status_code == 200, r.text
    assert next(d for d in r.json()["diff"] if d["field"] == "check")["new"]["status"] == "done"


async def test_the_change_is_recorded_when_the_re_check_times_out_or_fails(client, db, monkeypatch):  # noqa: F811
    async def slow() -> None:
        await asyncio.sleep(2)

    monkeypatch.setattr(profile_facts, "FactProviders", _offline(TODAY, slow=slow))
    monkeypatch.setattr(profile_checks, "RECHECK_TIMEOUT_SECONDS", 0.05)
    await _two_people(client)
    hold = {"strategy_id": "RAGHU-DAY", "positions": [{"symbol": "SLOW", "new": {"quantity": "10", "side": "long"}}]}
    r = await client.post("/v1/persons/me/changes/holdings", json=hold, headers=H(UI_TOK))
    assert r.status_code == 200, r.text
    check = next(d for d in r.json()["diff"] if d["field"] == "check")["new"]
    assert check["status"] == "timeout" and check["check_id"] is None
    assert await _changes(client, UI_TOK) == [r.json()["change_id"]]
    book = await client.get(f"/v1/snapshots/{r.json()['applied_ref']}", headers=H(UI_TOK))
    assert book.status_code == 200 and book.json()["payload"]["positions"][0]["symbol"] == "SLOW"

    async def broken(*a: Any, **k: Any) -> None:  # the "before" read fails too
        raise RuntimeError("db down")

    monkeypatch.setattr(profile_checks, "latest_check", broken)
    idea = {"symbol": "SLOW", "side": "long", "thesis": "Opening drive.", "opened_on": TODAY.isoformat()}
    r = await client.post("/v1/persons/me/changes/idea", json={"strategy_id": "RAGHU-DAY", "symbol": "SLOW",
                          "new": idea}, headers=H(UI_TOK))  # fmt: skip
    assert r.status_code == 200, r.text
    line = next(d for d in r.json()["diff"] if d["field"] == "check")
    assert line["new"]["status"] == "failed" and line["old"]["status"] == "unknown"  # not "no earlier check"
    assert len(await _changes(client, UI_TOK)) == 2


async def test_an_overtaken_re_check_never_becomes_the_current_check(client, db, monkeypatch):  # noqa: F811
    entered, release, calls = asyncio.Event(), asyncio.Event(), []

    async def slow_first() -> None:  # the first re-check's fact fetch hangs; later ones do not
        calls.append(1)
        if len(calls) == 1:
            entered.set()
            await release.wait()

    monkeypatch.setattr(profile_facts, "FactProviders", _offline(TODAY, slow=slow_first))
    await _two_people(client)
    day = TODAY.isoformat()
    buy = {"strategy_id": "RAGHU-DAY", "positions": [{"symbol": "SLOW", "new": {"quantity": "10", "side": "long"}}],
           "fills_added": [{"fill_id": "b1", "symbol": "AAPL", "side": "buy", "quantity": "100", "price": "200",
                            "filled_at": f"{day}T15:00:00Z"}]}  # fmt: skip
    sell = {"strategy_id": "RAGHU-DAY",
            "fills_added": [{"fill_id": "s1", "symbol": "AAPL", "side": "sell", "quantity": "100", "price": "194",
                             "filled_at": f"{day}T15:30:00Z"}]}  # fmt: skip
    older = asyncio.create_task(client.post("/v1/persons/me/changes/holdings", json=buy, headers=H(UI_TOK)))
    await asyncio.wait_for(entered.wait(), 5)  # the older change's re-check read fill 1 only and is slow
    newer = asyncio.create_task(client.post("/v1/persons/me/changes/holdings", json=sell, headers=H(UI_TOK)))
    for _ in range(200):  # the newer change is recorded (its re-check waits for the pot's re-check lock)
        if len(await _changes(client, UI_TOK)) == 2:
            break
        await asyncio.sleep(0.01)
    assert len(await _changes(client, UI_TOK)) == 2
    release.set()
    old_card, new_card = (await asyncio.wait_for(older, 5)).json(), (await asyncio.wait_for(newer, 5)).json()
    old_check = next(d for d in old_card["diff"] if d["field"] == "check")["new"]
    new_check = next(d for d in new_card["diff"] if d["field"] == "check")["new"]
    assert old_check["status"] == "superseded" and "newer change" in old_check["error"]
    assert new_check["status"] == "done" and new_check["clean"] is False
    current = await latest_check("RAGHU-DAY", "paper", TODAY)
    assert current["intelligence_id"] == new_check["check_id"]
    loss = next(r for r in current["typed_output"]["results"] if r["rule"] == "loss_limit")
    assert loss["status"] == "breach"  # the current check reflects the newer change


async def test_a_scheduled_check_overtaken_by_a_change_does_not_become_current(client, db, monkeypatch):  # noqa: F811
    gate: dict[str, asyncio.Event] = {}

    async def maybe_slow() -> None:  # once armed, the next closes fetch hangs until released
        if "entered" in gate and not gate["entered"].is_set():
            gate["entered"].set()
            await gate["release"].wait()

    monkeypatch.setattr(profile_facts, "FactProviders", _offline(TODAY, slow=maybe_slow))
    await _two_people(client)
    day = TODAY.isoformat()
    buy = {"strategy_id": "RAGHU-DAY", "positions": [{"symbol": "SLOW", "new": {"quantity": "10", "side": "long"}}],
           "fills_added": [{"fill_id": "b1", "symbol": "AAPL", "side": "buy", "quantity": "100", "price": "200",
                            "filled_at": f"{day}T15:00:00Z"}]}  # fmt: skip
    assert (await client.post("/v1/persons/me/changes/holdings", json=buy, headers=H(UI_TOK))).status_code == 200
    gate.update(entered=asyncio.Event(), release=asyncio.Event())
    scheduled = asyncio.create_task(publish_due_checks(TODAY))  # the 16:05 job reads the book (fill 1 only)
    await asyncio.wait_for(gate["entered"].wait(), 5)
    sell = {"strategy_id": "RAGHU-DAY",
            "fills_added": [{"fill_id": "s1", "symbol": "AAPL", "side": "sell", "quantity": "100", "price": "194",
                             "filled_at": f"{day}T15:30:00Z"}]}  # fmt: skip
    newer = asyncio.create_task(client.post("/v1/persons/me/changes/holdings", json=sell, headers=H(UI_TOK)))
    for _ in range(200):  # the fill is recorded while the scheduled check is still running
        if len(await _changes(client, UI_TOK)) == 2:
            break
        await asyncio.sleep(0.01)
    gate["release"].set()
    results = {r["strategy_id"]: r for r in await asyncio.wait_for(scheduled, 5)}
    assert results["RAGHU-DAY"] == {"strategy_id": "RAGHU-DAY", "published": False, "reason": "superseded"}
    assert results["SAM-DAY"]["published"] is True  # the job goes on with the other pots
    card = (await asyncio.wait_for(newer, 5)).json()
    check = next(d for d in card["diff"] if d["field"] == "check")["new"]
    assert check["status"] == "done" and check["clean"] is False
    current = await latest_check("RAGHU-DAY", "paper", TODAY)
    assert current["intelligence_id"] == check["check_id"]
    assert next(r for r in current["typed_output"]["results"] if r["rule"] == "loss_limit")["status"] == "breach"


async def test_a_morning_re_check_keeps_todays_macro_warning(client, db, monkeypatch):  # noqa: F811
    cpi = {"date": ON_S, "time_et": "08:30", "title": "CPI"}
    monkeypatch.setattr(profile_facts, "FactProviders", _offline(ON, macro=(cpi,)))
    me = {"person_id": "raghu", "display_name": "Raghu", "principals": ["alt-ui"], "strategies": []}
    assert (await client.put("/v1/persons/raghu", json=me, headers=H(ADMIN_TOK))).status_code == 200
    await _pot(client, "RAGHU-DAY", "day_trader", [{"kind": "macro_blackout", "minutes": 5}], owner="raghu")
    await publish_pre_open_checks(ON)
    fill = {"fill_id": "b1", "symbol": "AAPL", "side": "buy", "quantity": "1", "price": "10",
            "filled_at": f"{ON_S}T14:10:00Z"}  # fmt: skip

    async def fill_at(utc: str, fill_id: str) -> dict[str, Any]:
        monkeypatch.setattr(profile_checks, "_now", lambda: datetime.fromisoformat(utc))
        body = {"strategy_id": "RAGHU-DAY", "fills_added": [{**fill, "fill_id": fill_id}]}
        r = await client.post("/v1/persons/me/changes/holdings", json=body, headers=H(UI_TOK))
        assert r.status_code == 200, r.text
        return next(d for d in r.json()["diff"] if d["field"] == "check")["new"]

    morning = await fill_at(f"{ON_S}T14:10:00+00:00", "b1")  # 09:10 ET, before the close
    blackout = next(f for f in morning["flags"] if f["rule"] == "macro_blackout")
    assert f"Stand aside on {ON_S}" in blackout["summary"]
    current = await latest_check("RAGHU-DAY", "paper", ON)
    assert current["intelligence_id"] == morning["check_id"]  # the pre-open warning was not lost
    evening = await fill_at(f"{ON_S}T21:30:00+00:00", "b2")  # 16:30 ET, after the close: tomorrow's prints
    assert evening["clean"] is True and evening["flags"] == []


async def test_pot_reviews_list_what_is_due_by_cadence(client, db):  # noqa: F811
    await _setup_swing(client)  # JANE-SWING, swing_trader
    await _pot(client, "DAY-1", "day_trader", DAY_RULES)
    await _pot(client, "ALLOC-1", "asset_allocator", [])
    await _pot(client, "ADV-1", "advisor", [])  # the default cadence
    await check_strategy(SID, ON, providers=_providers())  # not clean: a breach

    async def reviews(day: str) -> dict[str, Any]:
        r = await client.get("/v1/profiles/reviews", params={"session_date": day}, headers=H(ADMIN_TOK))
        assert r.status_code == 200, r.text
        return r.json()

    friday = await reviews(ON_S)  # 2026-12-18: the week's last trading day
    due = friday["due_by_cadence"]
    assert due["pre_open"] == ["DAY-1"]
    assert due["daily"] == [SID] == friday["due"]  # not clean and not reviewed
    assert sorted(due["weekly"]) == sorted([SID, "ADV-1"])  # the day trader and allocator have no weekly
    assert due["monthly"] == [] and due["quarterly"] == []
    pots = {p["strategy_id"]: p for p in friday["pots"]}
    assert pots["DAY-1"]["cadence"]["pre_open"] is True and pots["DAY-1"]["template"] == "day_trader"
    assert pots[SID]["due_by_cadence"] == {"pre_open": False, "daily": True, "weekly": True, "monthly": False,
                                           "quarterly": False}  # fmt: skip
    assert all(p["channel_id"] is None for p in pots.values())
    assert friday["heartbeat_due"] is True and friday["feedback_due"] is False  # unchanged top-level gates

    quarter = await reviews("2027-01-04")  # the quarter's (and month's) first trading day
    due = quarter["due_by_cadence"]
    assert sorted(due["monthly"]) == sorted([SID, "DAY-1", "ALLOC-1", "ADV-1"])
    assert sorted(due["quarterly"]) == ["ADV-1", "ALLOC-1"]
    assert due["weekly"] == [] and due["daily"] == [] and due["pre_open"] == ["DAY-1"]
    assert quarter["feedback_due"] is True

    weekend = await reviews("2026-12-19")  # Saturday: no pre-open check runs
    assert weekend["due_by_cadence"]["pre_open"] == []


async def test_the_bridge_records_a_pot_channel_and_nobody_else_can(client, db):  # noqa: F811
    assert required_scope("PUT", "/v1/profiles/JANE-SWING/channel") == "read"
    assert required_scope("PUT", "/v1/profiles/JANE-SWING") == "write"
    await _setup_swing(client)
    url = f"/v1/profiles/{SID}/channel"
    channel = {"channel_id": "p7r1zq8j3fbxmk5wq9ahh4yd1e"}
    r = await client.put(url, json=channel, headers=H(BRIDGE_TOK))
    assert r.status_code == 200, r.text
    assert r.json() == {"strategy_id": SID, "channel_id": channel["channel_id"], "previous": None, "changed": True}
    assert (await client.put(url, json=channel, headers=H(BRIDGE_TOK))).json()["changed"] is False
    reviews = (await client.get("/v1/profiles/reviews", params={"session_date": ON_S}, headers=H(ADMIN_TOK))).json()
    assert reviews["pots"][0]["channel_id"] == channel["channel_id"]
    # nobody else: admin, the UI principal, the agent, another read principal
    for tok in (ADMIN_TOK, UI_TOK, HERMES_TOK, READ_TOK):
        r = await client.put(url, json={"channel_id": "x1"}, headers=H(tok))
        assert r.status_code == 403 and r.json()["detail"]["error"] == "PRINCIPAL_NOT_ALLOWED", (tok, r.text)
    assert (await client.put(url, json={"channel_id": "x1"})).status_code == 401
    # the bridge stays confined: no other profile write, no builtin, no unknown pot, a well-formed id only
    r = await client.put(f"/v1/profiles/{SID}", json={"template": "swing_trader"}, headers=H(BRIDGE_TOK))
    assert r.status_code == 403 and r.json()["detail"]["error"] == "ROLE_PRINCIPAL_FORBIDDEN"
    assert (await client.put("/v1/profiles/ALT-ORB-01/channel", json=channel, headers=H(BRIDGE_TOK))).status_code == 422
    assert (await client.put("/v1/profiles/NOPE/channel", json=channel, headers=H(BRIDGE_TOK))).status_code == 404
    bad = await client.put(url, json={"channel_id": "../etc"}, headers=H(BRIDGE_TOK))
    assert bad.status_code == 422
    # a UI rewrite of the profile keeps the bridge's channel; the bridge may clear it
    body = {"template": "swing_trader", "rules": [{"kind": "max_weight", "max_pct": "25"}]}
    r = await client.put(f"/v1/profiles/{SID}", json=body, headers=H(UI_TOK))
    assert r.status_code == 200 and r.json()["profile"]["channel_id"] == channel["channel_id"]
    cleared = await client.put(url, json={"channel_id": None}, headers=H(BRIDGE_TOK))
    assert cleared.status_code == 200 and cleared.json()["previous"] == channel["channel_id"]
    profile = (await client.get(f"/v1/profiles/{SID}", headers=H(ADMIN_TOK))).json()["profile"]
    assert profile["channel_id"] is None
