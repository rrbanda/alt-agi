"""The readiness card: a strategy's recorded evidence against the person's own live criteria.

Pure and deterministic. Each criterion is ``met`` (true / false) or unknown (``None``: the evidence
is not there yet), with the observed value and the tear-sheet section it came from. ``all_met`` is a
fact for the person's decision — alt-agi never switches anything to live.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any


def _num(value: Any) -> Decimal | None:
    try:
        return None if value is None else Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _item(criterion: str, required: Any, observed: Any, met: bool | None, source: str) -> dict[str, Any]:
    return {"criterion": criterion, "required": required, "observed": observed, "met": met, "source": source}


def _forward_items(c: dict[str, Any], fwd: dict[str, Any]) -> list[dict[str, Any]]:
    stats = fwd.get("statistics") or {}
    trades = stats.get("closed_trade_count") or 0
    out = [
        _item(
            "min_forward_sessions",
            c["min_forward_sessions"],
            fwd.get("sessions", 0),
            fwd.get("sessions", 0) >= c["min_forward_sessions"],
            "forward",
        )
    ]
    if c.get("min_forward_trades") is not None:
        out.append(
            _item("min_forward_trades", c["min_forward_trades"], trades, trades >= c["min_forward_trades"], "forward")
        )
    if c.get("min_expectancy_gross") is not None:
        exp = _num(stats.get("expectancy_gross"))
        met = None if exp is None else exp >= Decimal(str(c["min_expectancy_gross"]))
        out.append(
            _item("min_expectancy_gross", c["min_expectancy_gross"], stats.get("expectancy_gross"), met, "forward")
        )
    if c.get("max_drawdown_gross") is not None:
        dd = _num(fwd.get("max_drawdown_gross"))
        met = None if dd is None or not fwd.get("sessions") else -dd <= Decimal(str(c["max_drawdown_gross"]))
        out.append(_item("max_drawdown_gross", c["max_drawdown_gross"], fwd.get("max_drawdown_gross"), met, "forward"))
    if c.get("min_win_rate") is not None:
        rate = _num(stats.get("win_rate"))
        met = None if rate is None else rate >= Decimal(str(c["min_win_rate"]))
        out.append(_item("min_win_rate", c["min_win_rate"], stats.get("win_rate"), met, "forward"))
    return out


def evaluate_readiness(criteria: dict[str, Any], sheet: dict[str, Any]) -> dict[str, Any]:
    """Per-criterion results and whether all are met (unknown counts as not met)."""
    items = _forward_items(criteria, sheet.get("forward") or {})
    backtest = sheet.get("backtest") or {}
    if criteria.get("require_replication"):
        has = "replication" in backtest
        items.append(_item("require_replication", True, has, has, "backtest"))
    if criteria.get("require_fidelity_matched"):
        status = ((sheet.get("configuration") or {}).get("fidelity") or {}).get("status")
        items.append(
            _item(
                "require_fidelity_matched",
                "matched",
                status,
                None if status is None else status == "matched",
                "configuration",
            )
        )
    unmet = [i["criterion"] for i in items if i["met"] is not True]
    return {
        "criteria": criteria,
        "results": items,
        "all_met": not unmet,
        "unmet": unmet,
        "note": "Your criteria checked against the recorded evidence. Trading real money is your decision.",
    }
