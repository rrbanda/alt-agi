"""Shared, pure building blocks of the value checks (analytics/intel_gate_value.py and
analytics/lever_value.py): row normalisation, realized-trade extraction, the session
window filter and the seeded bootstrap."""

from __future__ import annotations

import json
import random
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any


def _dec(v: Any) -> Decimal | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        d = Decimal(str(v))
    except (InvalidOperation, ValueError):
        return None
    return d if d.is_finite() else None


def _int(v: Any) -> int | None:
    d = _dec(v)
    if d is None or d != d.to_integral_value():
        return None
    return int(d)


def _payload(row: dict[str, Any]) -> dict[str, Any]:
    p = row.get("payload")
    if isinstance(p, str):
        try:
            p = json.loads(p)
        except ValueError:
            return {}
    return p if isinstance(p, dict) else {}


def _session_date(row: dict[str, Any], payload: dict[str, Any]) -> str | None:
    sd = row.get("session_date") or payload.get("session_date")
    return str(sd)[:10] if sd else None


def _latest_per_session(rows: Iterable[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
    """Latest row (recorded_at, then snapshot_id) per (environment, session_date)."""
    best: dict[tuple[str, str], tuple[tuple[str, str], dict[str, Any]]] = {}
    for row in rows:
        payload = _payload(row)
        sd = _session_date(row, payload)
        if not sd:
            continue
        key = (str(row.get("environment") or ""), sd)
        rank = (str(row.get("recorded_at") or ""), str(row.get("snapshot_id") or row.get("intelligence_id") or ""))
        if key not in best or rank > best[key][0]:
            best[key] = (rank, {**row, "payload": payload, "session_date": sd})
    return {k: v for k, (_, v) in best.items()}


@dataclass
class TradeRow:
    environment: str
    session_date: str
    symbol: str
    gross_pnl: Decimal
    quantity: int
    snapshot_id: str
    avg_entry: Decimal | None = None  # entry price: costs are bps of it (spec 0021)


def net_per_share(t: TradeRow, cost_bps_per_side: float) -> Decimal:
    """P&L per share after a round trip's costs (2 sides x bps of the entry price; no price → gross; spec 0021)."""
    gross = t.gross_pnl / Decimal(t.quantity)
    if t.avg_entry is None or t.avg_entry <= 0:
        return gross
    return gross - Decimal(2) * Decimal(str(cost_bps_per_side)) / Decimal(10_000) * t.avg_entry


def normalize_trades(snapshots: Iterable[dict[str, Any]]) -> tuple[list[TradeRow], list[str]]:
    """Realized trades from TRADE_OUTCOME snapshots. Returns (trades, skipped-reasons)."""
    out: dict[tuple[str, str, str], TradeRow] = {}
    skipped: list[str] = []
    for (env, sd), snap in sorted(_latest_per_session(snapshots).items()):
        for t in snap["payload"].get("closed_trades") or []:
            if not isinstance(t, dict):
                continue
            sym = str(t.get("symbol") or "").upper()
            pnl, qty = _dec(t.get("gross_pnl")), _int(t.get("quantity"))
            if not sym or pnl is None or qty is None or qty <= 0:
                skipped.append(f"{sd} {sym or '?'}: trade without symbol / gross_pnl / positive quantity")
                continue
            key = (env, sd, sym)
            if key in out:
                out[key].gross_pnl += pnl
                out[key].quantity += qty
            else:
                out[key] = TradeRow(
                    env, sd, sym, pnl, qty, str(snap.get("snapshot_id") or ""), _dec(t.get("avg_entry"))
                )
    return [out[k] for k in sorted(out)], skipped


def _money(x: Decimal | None) -> float | None:
    return None if x is None else float(x.quantize(Decimal("0.01")))


def in_window(rows: Iterable[dict[str, Any]], start: str | None, end: str | None) -> list[dict[str, Any]]:
    """Rows whose session date lies in [start, end] (rows without a session date dropped)."""
    out = []
    for r in rows:
        sd = _session_date(r, _payload(r))
        if sd and (start is None or sd >= start) and (end is None or sd <= end):
            out.append(r)
    return out


def bootstrap_mean_ci(values: list[float], *, resamples: int, confidence: float, seed: int) -> dict[str, Any]:
    """Percentile bootstrap CI of the mean. Deterministic for a given seed and input order."""
    n = len(values)
    out: dict[str, Any] = {
        "method": "percentile bootstrap of the mean session effect",
        "n": n,
        "resamples": resamples,
        "confidence": confidence,
        "seed": seed,
        "mean": None,
        "ci_low": None,
        "ci_high": None,
    }
    if n == 0:
        return out
    out["mean"] = round(sum(values) / n, 4)
    if n < 2 or resamples < 1:
        return out
    rng = random.Random(seed)
    means = sorted(sum(rng.choices(values, k=n)) / n for _ in range(resamples))
    alpha = (1.0 - confidence) / 2.0
    lo_i = min(resamples - 1, max(0, int(alpha * resamples)))
    hi_i = min(resamples - 1, max(0, int((1.0 - alpha) * resamples) - 1))
    out["ci_low"], out["ci_high"] = round(means[lo_i], 4), round(means[hi_i], 4)
    return out
