"""The strategy shelf and each strategy's tear sheet — assembled only from evidence alt-agi holds.

A tear sheet answers "is this strategy any good, and how do we know?" in sections, each with the
records it came from (ids + times) so every number is citable:

* identity and stage (``contracts.strategy``),
* configuration — the experiment catalog's current parameters, bounds, data window and engine
  fidelity (gaps that make backtests provisional),
* backtest — the baseline arm of the latest primary result on the current catalog (full,
  in-sample, out-of-sample) and of the replication result, with the result's limitations,
* forward record — the account's realized trades (TRADE_OUTCOME, trusted producers only):
  sessions, trades, win rate, expectancy, profit factor, max drawdown, worst sessions,
* the AI layer — the intelligence-gate value verdict and each lever's verdict,
* the improvement loop — experiments by status and promotions,
* evidence status — what is still missing before a paper → live decision (minimums from config).

Deterministic; no LLM; read-only. Nothing is "recommended".
"""

from __future__ import annotations

import json
from collections import defaultdict
from decimal import Decimal
from typing import Any

from alt_agi.analytics.performance import trade_statistics
from alt_agi.config import settings
from alt_agi.contracts.errors import NotFound
from alt_agi.analytics.readiness import evaluate_readiness
from alt_agi.contracts.strategy import STAGE_MEANING, STRATEGIES, LiveCriteria, StrategyEntry
from alt_agi.services.value_analytics import intelligence_gate_value, lever_registry, load_inputs
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.experiment_loop import ExperimentLoopRepo
from alt_agi.storage.repos.strategy_criteria import StrategyCriteriaRepo

_SEGMENTS = ("full", "in_sample", "out_of_sample")
_WORST = 3


def shelf() -> list[dict[str, Any]]:
    """Every strategy with its stage and plain summary."""
    return [
        {
            **s.model_dump(include={"strategy_id", "name", "stage", "mode", "executed_by", "summary"}),
            "stage_meaning": STAGE_MEANING[s.stage],
        }
        for s in STRATEGIES.values()
    ]


async def _catalog_section() -> tuple[dict[str, Any] | None, str | None]:
    row = await ExperimentLoopRepo(get_duck()).latest_catalog()
    if row is None:
        return None, None
    cat = row["catalog"]
    params = [
        {k: p.get(k) for k in ("name", "type", "current", "min", "max", "choices", "description", "fidelity_ok")}
        for p in cat.get("params", [])
    ]
    fidelity = cat.get("fidelity") or {"status": "partial", "gaps": []}
    return {
        "catalog_version": row["catalog_version"],
        "published_at": row.get("published_at") or row.get("recorded_at"),
        "engine": cat.get("engine"),
        "data_window": cat.get("data_window"),
        "parameters": params,
        "not_backtestable": cat.get("not_backtestable", []),
        "fidelity": fidelity,
    }, row["catalog_version"]


def _arm(result: dict[str, Any]) -> dict[str, Any]:
    arms = (result.get("arms") or {}).get("baseline") or {}
    return {seg: arms.get(seg) for seg in _SEGMENTS if arms.get(seg)}


async def _backtest_section(catalog_version: str | None) -> dict[str, Any]:
    """The current configuration's own backtest: the baseline arm of the latest results."""
    if catalog_version is None:
        return {"available": False, "reason": "no experiment catalog has been published"}
    loop = ExperimentLoopRepo(get_duck())
    latest: dict[str, dict[str, Any]] = {}
    for exp in await loop.list(limit=200):
        if exp.get("catalog_version") != catalog_version:
            continue
        for phase, key in (("primary", "primary_result_id"), ("replication", "replication_result_id")):
            rid = exp.get(key)
            if rid and phase not in latest:
                latest[phase] = {"result_id": rid}
    results = await loop.results([v["result_id"] for v in latest.values()])
    out: dict[str, Any] = {"available": bool(results), "catalog_version": catalog_version}
    for phase, ref in latest.items():
        row = results.get(ref["result_id"])
        if row is None:
            continue
        body = row  # the stored result body, with recorded_at
        out[phase] = {
            "result_id": ref["result_id"],
            "recorded_at": row.get("recorded_at"),
            "window": body.get("window"),
            "baseline": _arm(body),
            "provisional": body.get("provisional"),
            "limitations": body.get("limitations", []),
        }
    if not results:
        out["reason"] = "no backtest result on the current configuration yet"
    return out


def _latest_per_session(snapshots: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    latest: dict[str, dict[str, Any]] = {}
    for snap in snapshots:  # oldest first: the last one per session wins
        day = snap.get("session_date")
        if day:
            latest[str(day)] = snap
    return latest


def _forward_section(snapshots: list[dict[str, Any]], environment: str) -> dict[str, Any]:
    sessions = _latest_per_session(snapshots)
    trades: list[dict[str, Any]] = []
    daily: dict[str, Decimal] = defaultdict(Decimal)
    for day, snap in sorted(sessions.items()):
        payload = snap.get("payload")
        payload = json.loads(payload) if isinstance(payload, str) else (payload or {})
        for t in payload.get("closed_trades") or []:
            pnl = Decimal(str(t.get("gross_pnl", 0)))
            trades.append({"gross_pnl": pnl, "net_pnl": None, "costs_known": False})
            daily[day] += pnl
        daily.setdefault(day, Decimal(0))
    equity, peak, drawdown = Decimal(0), Decimal(0), Decimal(0)
    for day in sorted(daily):
        equity += daily[day]
        peak = max(peak, equity)
        drawdown = min(drawdown, equity - peak)
    stats = trade_statistics(trades)
    worst = sorted(daily.items(), key=lambda kv: kv[1])[:_WORST]
    return {
        "environment": environment,
        "sessions": len(daily),
        "first_session": min(daily) if daily else None,
        "last_session": max(daily) if daily else None,
        "statistics": {k: (str(v) if isinstance(v, Decimal) else v) for k, v in stats.items()},
        "cumulative_gross_pnl": str(equity),
        "max_drawdown_gross": str(drawdown),
        "worst_sessions": [{"session_date": d, "gross_pnl": str(v)} for d, v in worst if v < 0],
        "source_snapshot_ids": [sessions[d]["snapshot_id"] for d in sorted(sessions)][-60:],
        "note": "Gross P&L from the worker's recorded closed trades; costs are not included.",
    }


async def _ai_layer_section(environment: str, strategy_id: str) -> dict[str, Any]:
    db = get_duck()
    gate = await intelligence_gate_value(db, environment=environment, strategy_id=strategy_id)
    levers = await lever_registry(db, environment=environment, strategy_id=strategy_id)
    return {
        "intelligence_gate": {"verdict": gate.get("verdict")},
        "levers": [
            {
                "lever_id": lv.get("lever_id"),
                "observed_mode": lv.get("observed_mode"),
                "verdict": (lv.get("value") or {}).get("verdict"),
                "total_effect": lv.get("total_effect"),
            }
            for lv in levers.get("levers", [])
        ],
    }


async def _experiments_section() -> dict[str, Any]:
    loop = ExperimentLoopRepo(get_duck())
    rows = await loop.list(limit=500)
    by_status: dict[str, int] = defaultdict(int)
    for row in rows:
        by_status[str(row.get("status") or "UNKNOWN")] += 1
    promoted = [
        {"experiment_id": r["experiment_id"], "status": r.get("status"), "pr_url": r.get("pr_url")}
        for r in rows
        if r.get("status") in ("MONITORING", "FORWARD_CONFIRMED", "PR_OPENED", "REVERTED")
    ]
    return {"total": len(rows), "by_status": dict(by_status), "promotions": promoted[:20]}


def _evidence_status(
    backtest: dict[str, Any], forward: dict[str, Any], catalog: dict[str, Any] | None
) -> dict[str, Any]:
    """What is still missing before a paper → live decision (facts; the person decides)."""
    missing: list[str] = []
    oos = (((backtest.get("primary") or {}).get("baseline") or {}).get("out_of_sample") or {}).get("n_trades", 0)
    if not backtest.get("available"):
        missing.append("no backtest of the current configuration")
    elif oos < settings.EXPERIMENT_MIN_OOS_TRADES:
        missing.append(f"out-of-sample trades {oos} < {settings.EXPERIMENT_MIN_OOS_TRADES}")
    if "replication" not in backtest:
        missing.append("no replication on a separate historical window")
    if forward["sessions"] < settings.EXPERIMENT_FORWARD_MIN_DAYS:
        missing.append(f"forward record {forward['sessions']} sessions < {settings.EXPERIMENT_FORWARD_MIN_DAYS}")
    if catalog is None or (catalog.get("fidelity") or {}).get("status") != "matched":
        missing.append("the backtest engine does not fully match the live rules (fidelity gaps)")
    return {
        "missing": missing,
        "complete": not missing,
        "note": "Facts only. Whether and when to trade real money is the person's decision.",
    }


async def readiness_section(strategy_id: str, sheet: dict[str, Any]) -> dict[str, Any] | None:
    """The person's live criteria checked against this tear sheet (None when none are set)."""
    stored = await StrategyCriteriaRepo(get_duck()).get(strategy_id)
    if stored is None:
        return None
    return {
        **evaluate_readiness(stored["criteria"], sheet),
        "set_by": stored["set_by"],
        "updated_at": stored["updated_at"],
    }


async def set_live_criteria(strategy_id: str, criteria: LiveCriteria, set_by: str) -> bool:
    if strategy_id not in STRATEGIES:
        raise NotFound(detail=f"No strategy {strategy_id!r}; known: {sorted(STRATEGIES)}")
    return await StrategyCriteriaRepo(get_duck()).put(strategy_id, criteria.model_dump(mode="json"), set_by)


async def tear_sheet(strategy_id: str, environment: str = "paper") -> dict[str, Any]:
    entry: StrategyEntry | None = STRATEGIES.get(strategy_id)
    if entry is None:
        raise NotFound(detail=f"No strategy {strategy_id!r}; known: {sorted(STRATEGIES)}")
    catalog, version = await _catalog_section() if entry.uses_experiment_catalog else (None, None)
    backtest = await _backtest_section(version) if entry.uses_experiment_catalog else {"available": False}
    inputs = await load_inputs(get_duck(), environment=environment, strategy_id=strategy_id)
    forward = _forward_section(inputs.trade_snapshots, environment)
    sheet = {
        "strategy": entry.model_dump(mode="json"),
        "stage_meaning": STAGE_MEANING[entry.stage],
        "configuration": catalog,
        "backtest": backtest,
        "forward": forward,
        "ai_layer": await _ai_layer_section(environment, strategy_id),
        "experiments": await _experiments_section() if entry.uses_experiment_catalog else None,
        "evidence_status": _evidence_status(backtest, forward, catalog),
        "readiness": None,
        "disclaimer": "Information about a strategy's recorded evidence, not a recommendation.",
    }
    sheet["readiness"] = await readiness_section(strategy_id, sheet)
    return sheet
