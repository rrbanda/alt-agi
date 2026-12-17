"""Unit tests: numeric grounding, evidence publicness, as-of marking, session_date inference."""
from __future__ import annotations

from decimal import Decimal

import pytest

from alt_agi.agent_tier.evidence import (
    entry_is_public, execution_number_errors, number_supported, payload_numbers, text_numbers,
)
from alt_agi.api.snapshots import resolve_session_date
from alt_agi.mcp_server.server import mark_after_session


def _tokens(text: str) -> list[str]:
    return [n.token for n in text_numbers(text)]


def test_text_numbers_skip_dates_times_identifiers_and_unit_constants():
    text = ("On 2026-12-15 at 09:35 ALT-ORB-01 filed an 8-K (ev_ab12_3_ff); S&P 500 and Nasdaq-100 fell; "
            "2 trades, 100% of 1 order.")
    assert _tokens(text) == []


def test_text_numbers_extract_values_with_sign_currency_and_percent():
    assert _tokens("P&L -$1,234.50 (-0.52%), VIX 27.4, 3 of 4 trades") == [
        "-$1,234.50", "-0.52%", "27.4", "3", "4"]


@pytest.mark.parametrize("text,ok", [("52%", True), ("52.3%", True), ("0.52", True), ("27.4", True),
                                     ("27", True), ("1,234.50", True), ("61%", False), ("27.5", False)])
def test_number_supported_by_rounding(text, ok):
    values = payload_numbers({"win_rate": "0.5234", "vix": 27.43, "pnl": "-1234.5", "trades": [1, 2]})
    assert number_supported(text_numbers(text)[0], values) is ok


def test_payload_numbers_include_list_lengths_and_numbers_in_strings():
    vals = payload_numbers({"items": [{"a": 1}, {"a": 2}, {"a": 3}], "note": "closed at 31.2 after 5 bars"})
    assert {Decimal(3), Decimal("31.2"), Decimal(5)} <= vals


def _entry(tool, payload, **kw):
    return {"tool": tool, "payload": payload, "payload_kept": True, "inputs": [], **kw}


def test_entry_is_public():
    pub_rec = _entry("get_intelligence", {"context": {"source_type": "PUBLIC_OBSERVATION"}})
    paper_rec = _entry("get_intelligence", {"context": {"source_type": "PAPER_ACTUAL"}})
    lst = _entry("list_intelligence", {"items": [{"source_type": "PUBLIC_OBSERVATION"}]})
    mixed = _entry("list_intelligence", {"items": [{"source_type": "PUBLIC_OBSERVATION"},
                                                   {"source_type": "PAPER_ACTUAL"}]})
    entries = {"ev_p": pub_rec, "ev_x": paper_rec}
    calc_pub = _entry("calc", {"result": 1}, inputs=[{"from": "ref", "ref": "ev_p"}])
    calc_mix = _entry("calc", {"result": 1}, inputs=[{"from": "ref", "ref": "ev_p"}, {"from": "ref", "ref": "ev_x"}])
    assert entry_is_public(_entry("get_market_data", None), entries)
    assert entry_is_public(pub_rec, entries) and not entry_is_public(paper_rec, entries)
    assert entry_is_public(lst, entries) and not entry_is_public(mixed, entries)
    assert entry_is_public(calc_pub, entries) and not entry_is_public(calc_mix, entries)
    assert not entry_is_public(_entry("get_session_summary", {}), entries)
    assert not entry_is_public({**pub_rec, "payload_kept": False}, entries)


def test_execution_numbers_must_match_cited_analytics():
    analytics = {"total_orders": 2, "filled": 1, "rejected": 1, "fill_ratio_mean": "0.5", "orders": []}
    entries = {"ev_a": _entry("get_execution_analytics", {"analytics": analytics})}
    assert execution_number_errors({**analytics, "fill_ratio_mean": "0.50"}, entries, ["ev_a"]) == []
    assert "differ" in execution_number_errors({**analytics, "filled": 2}, entries, ["ev_a"])[0]
    assert "must cite" in execution_number_errors(analytics, entries, [])[0]


def test_mark_after_session_uses_et_dates():
    data = {"articles": [{"title": "a", "published_at": "2026-12-16T03:00:00Z"},     # 22:00 ET on the 15th
                         {"title": "b", "published_at": "2026-12-16T15:00:00Z"}]}
    out = mark_after_session(data, "2026-12-15")
    assert [a["after_session_date"] for a in out["articles"]] == [False, True]
    assert out["as_of_session_date"] == "2026-12-15" and "no upper date bound" in out["as_of_note"]
    filings = mark_after_session({"filings": [{"filed_at": "2026-12-14"}, {"filed_at": "2026-12-17"}]}, "2026-12-15")
    assert [f["after_session_date"] for f in filings["filings"]] == [False, True]


def test_resolve_session_date():
    to = {"snapshot_type": "TRADE_OUTCOME"}
    assert resolve_session_date({**to, "context": {"session_date": "2026-12-14"},
                                 "payload": {"session_date": "2026-12-15"}}) == ("2026-12-14", False)
    assert resolve_session_date({**to, "context": {}, "payload": {"session_date": "2026-12-15"}}) == ("2026-12-15", True)
    assert resolve_session_date({**to, "context": {}, "payload": {"session_date": "2026-02-30"}}) == (None, False)
    assert resolve_session_date({**to, "context": {}, "payload": []}) == (None, False)


@pytest.mark.parametrize("stype,inferred", [
    ("TRADE_OUTCOME", True), ("EXECUTIONS", True), ("PERFORMANCE", True),
    ("CANDIDATES", False), ("MARKET", False), ("UNIVERSE", False), ("PORTFOLIO", False), (None, False),
])
def test_session_date_inference_only_for_post_session_types(stype, inferred):
    body = {"snapshot_type": stype, "context": {}, "payload": {"session_date": "2026-12-15"}}
    assert resolve_session_date(body) == (("2026-12-15", True) if inferred else (None, False))


# ── A1: calc crediting (no laundering of agent-given numbers) ────────────────

from alt_agi.agent_tier.evidence import _values_for, calc_tainted  # noqa: E402


def _calc(result, inputs, expression="x"):
    return _entry("calc", {"expression": expression, "result": result, "inputs": inputs,
                           "given_inputs": []}, inputs=inputs)


def _supported(text, ids, entries, args=None):
    vals, _ = _values_for(ids, entries)
    extra = payload_numbers(args) if args else None
    return all(number_supported(n, vals, extra) for n in text_numbers(text))


def test_calc_credits_result_and_ref_operands_only():
    src = _entry("get_snapshot", {"payload": {"net_pnl": "-412.5", "gross": "433.25"}})
    clean = _calc(-20.75, [{"name": "a", "ref": "ev_s", "path": "payload.net_pnl", "from": "ref", "value": "-412.5"},
                           {"name": "b", "ref": "ev_s", "path": "payload.gross", "from": "ref", "value": "433.25"}],
                  expression="a + b")
    entries = {"ev_s": src, "ev_c": clean}
    assert _supported("net -20.75 = -412.5 + 433.25", ["ev_c"], entries)


def test_calc_never_credits_given_inputs_or_expression_literals():
    given = _calc(1234.5, [{"name": "x", "value": 1234.5, "from": "given", "flag": "agent-supplied"}])
    literal = _calc(3.7, [{"name": "expression constants", "value": [3.7], "from": "given", "flag": "f"}],
                    expression="3.7 * 1")
    entries = {"ev_g": given, "ev_l": literal}
    assert calc_tainted(given, entries) and calc_tainted(literal, entries)
    assert not _supported("pnl 1234.5", ["ev_g"], entries)
    assert not _supported("ratio 3.7", ["ev_l"], entries)


def test_calc_over_a_tainted_calc_is_tainted():
    given = _calc(1234.5, [{"name": "x", "value": 1234.5, "from": "given", "flag": "f"}])
    wrap = _calc(1234.5, [{"name": "y", "ref": "ev_g", "path": "result", "from": "ref", "value": 1234.5}])
    entries = {"ev_g": given, "ev_w": wrap}
    assert calc_tainted(wrap, entries)
    assert not _supported("pnl 1234.5", ["ev_w"], entries)
    assert calc_tainted(wrap, {"ev_w": wrap})                 # unresolvable ref → not shown clean


def test_given_input_values_of_other_tools_are_not_credited():
    perf = _entry("get_performance", {"analytics": {"sortino": "1.84"},
                                      "inputs": [{"name": "returns", "value": [0.0731], "from": "given"}]},
                  inputs=[{"name": "returns", "value": [0.0731], "from": "given"}])
    entries = {"ev_p": perf}
    assert _supported("sortino 1.84", ["ev_p"], entries)
    assert not _supported("return 0.0731", ["ev_p"], entries)


# ── A2: lenient formats, strict small counts, durations ──────────────────────

@pytest.mark.parametrize("text,payload,ok", [
    ("52 %", {"w": "0.5234"}, True),                    # space before %
    ("12 bps", {"s": "0.0012"}, True),                  # fraction → bps
    ("12.5 basis points", {"s": 0.00125}, True),
    ("0.0012", {"s_bps": 12}, True),                    # bps → fraction (≥4 places)
    ("1.2 million", {"v": 1_234_567}, True),
    ("$1.2M", {"v": "1234567"}, True),
    ("3.4B", {"v": 3_412_000_000}, True),
    ("45k", {"v": 45_210}, True),
    ("1,234,567", {"v": 1234567}, True),
    ("-0.61%", {"g": "-0.0061"}, True),
    ("1.3 million", {"v": 1_234_567}, False),
    ("3 trades", {"trades": [{}, {}, {}]}, True),       # list length
    ("3 trades", {"filled": 3}, True),
    ("3 trades", {"pnl": "2.7"}, False),                # rounding is not a count
    ("4 trades", {"id": "ev_ab_4_ff", "date": "2026-12-04"}, False),   # digit inside id/date
    ("27", {"vix": 27.43}, True),                       # >10 still rounds
])
def test_matcher_formats(text, payload, ok):
    assert _supported(text, ["ev"], {"ev": _entry("get_snapshot", payload)}) is ok


def test_durations_match_run_args_or_evidence():
    ev = {"ev": _entry("get_snapshot", {"pnl": "12.5"})}
    assert not _supported("in the first 15 minutes", ["ev"], ev)
    assert _supported("in the first 15 minutes", ["ev"], ev, args={"opening_range_minutes": 15})
    assert _supported("over 5 sessions", ["ev"], ev, args={"lookback_sessions": 5})
    assert not _supported("5 trades", ["ev"], ev, args={"lookback_sessions": 5})   # not a duration
    assert [n.time_unit for n in text_numbers("15-minute range, 20 trading days, 7 orders")] == [True, False]
