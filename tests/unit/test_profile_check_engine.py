"""The profile check engine: each rule and each idea check, with exact books and facts."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from alt_agi.analytics.profile_check import CheckInputs, evaluate
from alt_agi.analytics.profile_facts import Facts, MacroEvent, day_realized_pnl
from alt_agi.contracts import profile as p
from alt_agi.contracts.book import EquityBook
from alt_agi.contracts.journal import ProfileIdea

ON = date(2026, 12, 18)  # a Friday; the next session is Monday 2026-12-21
D = Decimal


def _book(**kw) -> EquityBook:
    return EquityBook.model_validate({"cash": "10000", "positions": [], "fills": [], **kw})


def _pos(symbol, qty, side="long", mark=None, contract=None):
    out = {"symbol": symbol, "quantity": str(qty), "side": side}
    if mark is not None:
        out["mark"] = str(mark)
    if contract is not None:
        out["contract"] = contract
    return out


def _fill(fid, symbol, side, qty, price, at="2026-12-18T15:00:00Z", contract=None):
    out = {"fill_id": fid, "symbol": symbol, "side": side, "quantity": str(qty), "price": str(price), "filled_at": at}
    if contract is not None:
        out["contract"] = contract
    return out


def _call(occ="MSFT270115C00400000", underlying="MSFT"):
    return {"occ_symbol": occ, "underlying": underlying, "expiry": "2027-01-15", "right": "call", "strike": "400"}


def _run(rules, book=None, ideas=(), facts=None, members=None):
    profile = p.profile_from_template("ME-1", "swing_trader", tuple(rules))
    return evaluate(CheckInputs(profile, ON, book, list(ideas), facts or Facts(), members or {}))


def _one(check, rule):
    [result] = [r for r in check["results"] if r["rule"] == rule]
    return result


def test_loss_limit_from_same_day_round_trips():
    book = _book(fills=[_fill("1", "AAPL", "buy", 100, 200), _fill("2", "AAPL", "sell", 100, 194, "2026-12-18T16:00:00Z")])
    check = _run([p.LossLimitRule(amount=D(500))], book)
    r = _one(check, "loss_limit")
    assert r["status"] == "breach" and r["values"]["realized_pnl"] == "-600.00"
    assert not check["clean"] and check["counts"]["breach"] == 1
    # an exit without its entry in the book is not computable — unknown, never "ok"
    partial = _book(fills=[_fill("3", "AAPL", "sell", 10, 190)])
    assert _one(_run([p.LossLimitRule(amount=D(500))], partial), "loss_limit")["status"] == "unknown"


def test_day_realized_pnl_shorts_and_option_multiplier():
    fills = [
        _fill("s1", "TSLA", "sell_short", 10, 300), _fill("s2", "TSLA", "buy_to_cover", 10, 290, "2026-12-18T16:00:00Z"),
        _fill("o1", "MSFT", "buy_to_open", 1, 5, contract=_call()),
        _fill("o2", "MSFT", "sell_to_close", 1, 7, "2026-12-18T16:00:00Z", contract=_call()),
    ]  # fmt: skip
    book = _book(fills=fills)
    pnl, unmatched = day_realized_pnl(list(book.fills))
    assert pnl == D(100) + D(200) and unmatched == []


def test_stand_down_names_on_halt_earnings_or_new_filing():
    facts = Facts(halted={"SPY": False, "NVDA": False}, filings={"SPY": [], "NVDA": [(ON, "8-K")]},
                  earnings={"SPY": [], "NVDA": [date(2027, 2, 20)]})  # fmt: skip
    r = _one(_run([p.StandDownNamesRule(symbols=("SPY", "NVDA"))], facts=facts), "stand_down_names")
    assert r["status"] == "breach" and "NVDA (new SEC filing)" in r["summary"]
    missing = Facts(halted={}, filings={})
    assert _one(_run([p.StandDownNamesRule(symbols=("SPY",))], facts=missing), "stand_down_names")["status"] == "unknown"


def test_flat_into_events_breach_when_holding_into_earnings():
    book = _book(positions=[_pos("MSFT", 10)])
    facts = Facts(earnings={"MSFT": [date(2026, 12, 19)]})
    rule = p.FlatIntoEventsRule(events=("earnings",), within_days=1)
    assert _one(_run([rule], book, facts=facts), "flat_into_events")["status"] == "breach"
    later = Facts(earnings={"MSFT": [date(2027, 1, 27)]})
    assert _one(_run([rule], book, facts=later), "flat_into_events")["status"] == "ok"
    assert _one(_run([rule], book, facts=Facts()), "flat_into_events")["status"] == "unknown"
    assert _one(_run([rule], _book(), facts=Facts()), "flat_into_events")["status"] == "ok"  # flat book


def test_macro_blackout_names_the_next_sessions_prints():
    facts = Facts(macro=[MacroEvent(date(2026, 12, 21), "08:30", "CPI")])
    r = _one(_run([p.MacroBlackoutRule(minutes=5)], facts=facts), "macro_blackout")
    assert r["status"] == "attention" and "CPI 08:30 ET" in r["summary"]
    assert _one(_run([p.MacroBlackoutRule(minutes=5)], facts=Facts(macro=[])), "macro_blackout")["status"] == "ok"
    assert _one(_run([p.MacroBlackoutRule(minutes=5)]), "macro_blackout")["status"] == "unknown"


def test_max_weight_marks_from_facts_or_the_book():
    book = _book(cash="0", positions=[_pos("MSFT", 10), _pos("KO", 100, mark=50)])
    facts = Facts(closes={"MSFT": [(ON, D(500))]})
    r = _one(_run([p.MaxWeightRule(max_pct=D(40))], book, facts=facts), "max_weight")
    assert r["status"] == "breach" and r["values"] == {"KO": "50.00", "MSFT": "50.00"}
    assert _one(_run([p.MaxWeightRule(max_pct=D(40))], book), "max_weight")["status"] == "unknown"  # no MSFT price


def test_max_weight_is_unknown_when_holdings_exist_and_book_value_is_not_positive():
    """A buy larger than the cash makes book value 0. That is not a pass."""
    book = _book(cash="-3456.70", positions=[_pos("AAPL", 10, mark="345.67")])
    r = _one(_run([p.MaxWeightRule(max_pct=D(15))], book), "max_weight")
    assert r["status"] == "unknown" and "AAPL" in r["symbols"]
    cash_only = _one(_run([p.MaxWeightRule(max_pct=D(15))], _book(cash="2000")), "max_weight")
    assert cash_only["status"] == "ok"


def test_target_allocation_band():
    book = _book(cash="0", positions=[_pos("VTI", 70, mark=100), _pos("BND", 30, mark=100)])
    rule = p.TargetAllocationRule(targets={"VTI": D(60), "BND": D(40)}, band_pct=D(5))
    r = _one(_run([rule], book), "target_allocation")
    assert r["status"] == "attention" and "VTI +10.00 pts" in r["summary"]
    ok = p.TargetAllocationRule(targets={"VTI": D(68), "BND": D(32)}, band_pct=D(5))
    assert _one(_run([ok], book), "target_allocation")["status"] == "ok"


def test_min_income_from_trailing_dividends():
    book = _book(positions=[_pos("KO", 1000)])
    facts = Facts(dividends={"KO": [(date(2026, 3, 15), D("0.51")), (date(2026, 12, 1), D("0.53")), (date(2025, 6, 1), D("9"))]})
    r = _one(_run([p.MinIncomeRule(annual_amount=D(1500))], book, facts=facts), "min_income")
    # 0.51 + 0.53 per share inside the trailing year (the 2025 payout is outside it) x 1000 shares
    assert r["values"]["trailing_income"] == "1040.00" and r["status"] == "attention"


def test_covered_calls_and_premium_budget():
    calls = _book(positions=[_pos("MSFT", 50), _pos("MSFT", 1, side="short", contract=_call())])
    r = _one(_run([p.CoveredCallsOnlyRule()], calls), "covered_calls_only")
    assert r["status"] == "breach" and "MSFT short 50" in r["summary"]
    longs = _book(positions=[_pos("MSFT", 2, contract=_call())], fills=[_fill("b", "MSFT", "buy_to_open", 2, 9, contract=_call())])
    assert _one(_run([p.PremiumBudgetRule(amount=D(2000))], longs), "premium_budget")["status"] == "attention"
    assert _one(_run([p.PremiumBudgetRule(amount=D(2000))], _book(positions=[_pos("MSFT", 2, contract=_call())])),
                "premium_budget")["status"] == "unknown"


def test_trend_filter_stay_or_rotate():
    rising = Facts(closes={"SPY": [(date(2026, 12, i), D(100 + i)) for i in range(1, 19)]})
    rule = p.TrendFilterRule(symbol="SPY", lookback_sessions=10, min_return_pct=D(0))
    assert _one(_run([rule], facts=rising), "trend_filter")["status"] == "ok"
    falling = Facts(closes={"SPY": [(date(2026, 12, i), D(200 - i)) for i in range(1, 19)]})
    assert _one(_run([rule], facts=falling), "trend_filter")["status"] == "attention"
    assert _one(_run([rule], facts=Facts(closes={"SPY": [(ON, D(1))]})), "trend_filter")["status"] == "unknown"


def test_contribution_plan_and_household():
    book = _book(cash_flows=[{"flow_id": "c1", "kind": "contribution", "amount": "400", "occurred_on": "2026-12-05"}])
    assert _one(_run([p.ContributionPlanRule(monthly_amount=D(1000))], book), "contribution_plan")["status"] == "attention"
    rule = p.HouseholdRule(members=("A", "B"))
    assert _one(_run([rule], members={"A": {"clean": True}, "B": {"clean": False}}), "household")["status"] == "attention"
    assert _one(_run([rule], members={"A": {"clean": True}}), "household")["status"] == "unknown"
    assert _one(_run([rule], members={"A": {"clean": True}, "B": {"clean": True}}), "household")["status"] == "ok"


def test_idea_checks_invalidation_earnings_filing_and_expired_hold():
    idea = ProfileIdea(symbol="MSFT", side="long", thesis="trend", opened_on=date(2026, 12, 1),
                       hold_until=date(2027, 1, 30), invalidation_price=D(400))  # fmt: skip
    facts = Facts(closes={"MSFT": [(ON, D(395))]}, earnings={"MSFT": [date(2027, 1, 27)]},
                  filings={"MSFT": [(date(2026, 12, 9), "8-K")]})  # fmt: skip
    check = _run([], ideas=[idea], facts=facts)
    statuses = {r["rule"]: r["status"] for r in check["results"]}
    assert statuses == {"idea:MSFT:invalidation": "breach", "idea:MSFT:earnings_in_hold": "attention",
                        "idea:MSFT:new_filing": "attention"}  # fmt: skip
    expired = idea.model_copy(update={"hold_until": date(2026, 12, 10)})
    check = _run([], book=_book(positions=[_pos("MSFT", 5)]), ideas=[expired], facts=facts)
    assert {r["rule"] for r in check["results"]} >= {"idea:MSFT:hold_expired"}
    closed = idea.model_copy(update={"status": "closed"})
    assert _run([], ideas=[closed], facts=facts)["results"] == []


def test_clean_only_when_every_result_is_ok_and_gaps_are_named():
    clean = _run([p.MaxWeightRule(max_pct=D(50))], _book(positions=[_pos("KO", 10, mark=10)]))
    assert clean["clean"] is True and clean["counts"] == {"ok": 1, "attention": 0, "breach": 0, "unknown": 0}
    gaps = Facts(gaps=["close:MSFT", "earnings:MSFT"])
    assert _run([], facts=gaps)["data_gaps"] == ["close:MSFT", "earnings:MSFT"]
    assert _one(_run([p.MaxWeightRule(max_pct=D(50))]), "max_weight")["status"] == "unknown"  # no book
