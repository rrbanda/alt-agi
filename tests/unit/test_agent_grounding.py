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
    assert resolve_session_date({"context": {"session_date": "2026-12-14"},
                                 "payload": {"session_date": "2026-12-15"}}) == ("2026-12-14", False)
    assert resolve_session_date({"context": {}, "payload": {"session_date": "2026-12-15"}}) == ("2026-12-15", True)
    assert resolve_session_date({"context": {}, "payload": {"session_date": "2026-02-30"}}) == (None, False)
    assert resolve_session_date({"context": {}, "payload": []}) == (None, False)
