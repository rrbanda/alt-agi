"""The readiness card checks the person's own criteria against the record; unknown is not met."""

from __future__ import annotations

from alt_agi.analytics.readiness import evaluate_readiness

SHEET = {
    "forward": {"sessions": 70, "statistics": {"closed_trade_count": 140, "expectancy_gross": "4.5", "win_rate": "0.52"},
                "max_drawdown_gross": "-900.0"},
    "backtest": {"available": True, "primary": {}, "replication": {}},
    "configuration": {"fidelity": {"status": "partial"}},
}  # fmt: skip


def test_all_criteria_met():
    c = {"min_forward_sessions": 60, "min_forward_trades": 100, "min_expectancy_gross": 1.0,
         "max_drawdown_gross": 1000, "min_win_rate": 0.5, "require_replication": True, "require_fidelity_matched": False}
    card = evaluate_readiness(c, SHEET)
    assert card["all_met"] is True and card["unmet"] == []
    assert {r["criterion"] for r in card["results"]} == {
        "min_forward_sessions", "min_forward_trades", "min_expectancy_gross", "max_drawdown_gross",
        "min_win_rate", "require_replication"}  # fmt: skip


def test_unmet_and_unknown_are_named():
    c = {"min_forward_sessions": 100, "max_drawdown_gross": 500, "require_replication": True,
         "require_fidelity_matched": True, "min_expectancy_gross": 1.0}
    sheet = {**SHEET, "backtest": {"available": True}, "forward": {**SHEET["forward"], "statistics": {}}}
    card = evaluate_readiness(c, sheet)
    by = {r["criterion"]: r["met"] for r in card["results"]}
    assert by == {"min_forward_sessions": False, "max_drawdown_gross": False, "min_expectancy_gross": None,
                  "require_replication": False, "require_fidelity_matched": False}  # fmt: skip
    assert card["all_met"] is False and set(card["unmet"]) == set(by)
