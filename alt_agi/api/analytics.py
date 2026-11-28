"""Analytics endpoints — deterministic calculations, no LLM required."""
from __future__ import annotations

from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from alt_agi.api.auth import require_token
from alt_agi.analytics import market as mkt
from alt_agi.analytics import ranking as rnk
from alt_agi.analytics import portfolio as pfl
from alt_agi.analytics import execution as exc_
from alt_agi.analytics import performance as perf
from alt_agi.analytics import technical as tech

router = APIRouter(prefix="/v1/analytics", tags=["analytics"])


def _d(x) -> Decimal:
    return Decimal(str(x))


@router.post("/market")
async def market_analytics(body: dict[str, Any], _auth=Depends(require_token)) -> dict:
    """Compute market regime features from supplied observations.

    Input: {spy_returns: [...], qqq_returns: [...], advance: int, decline: int,
            or_open: float, prev_close: float}
    """
    result: dict[str, Any] = {}

    spy_returns = [_d(r) for r in body.get("spy_returns", [])]
    if len(spy_returns) >= 2:
        result["spy_realized_vol_annualized"] = str(mkt.realized_volatility_annualized(spy_returns))

    qqq_returns = [_d(r) for r in body.get("qqq_returns", [])]
    if spy_returns and qqq_returns and len(spy_returns) == len(qqq_returns):
        result["qqq_relative_strength"] = str(mkt.relative_strength(qqq_returns, spy_returns))

    advance = body.get("advance")
    decline = body.get("decline")
    if advance is not None and decline is not None:
        result["breadth"] = mkt.market_breadth(int(advance), int(decline), int(body.get("unchanged", 0)))
        result["breadth"] = {k: str(v) if isinstance(v, Decimal) else v for k, v in result["breadth"].items()}

    if "or_open" in body and "prev_close" in body:
        result["opening_gap"] = str(mkt.opening_gap(_d(body["prev_close"]), _d(body["or_open"])))

    if body.get("bar_opens") and body.get("bar_closes"):
        opens = [_d(o) for o in body["bar_opens"]]
        closes = [_d(c) for c in body["bar_closes"]]
        result["intraday_trend"] = mkt.intraday_trend(opens, closes)
        result["intraday_trend"] = {
            k: str(v) if isinstance(v, Decimal) else v
            for k, v in result["intraday_trend"].items()
        }

    return result


@router.post("/ranking")
async def ranking_analytics(body: dict[str, Any], _auth=Depends(require_token)) -> dict:
    """Rank candidates deterministically.

    Input: {candidates: [...], weights: {feature: weight}}
    Default feature extractors: relative_volume, atr (inverted for sizing), or_volume.
    """
    candidates = body.get("candidates", [])
    if not candidates:
        raise HTTPException(status_code=422, detail="candidates list required")

    weight_input = body.get("weights", {
        "relative_volume": "1.0",
        "or_volume": "0.5",
        "atr_inverted": "0.3",
    })
    weights = {k: _d(v) for k, v in weight_input.items()}

    extractors = {
        "relative_volume": lambda c: float(c.get("relative_volume") or 0),
        "or_volume": lambda c: float(c.get("or_volume") or 0),
        "atr_inverted": lambda c: -float(c.get("atr") or 0),  # lower ATR = less risk
        # Agent-derived contextual feature: 0.15 for CONFIRMED catalyst, 0.05 for UNVERIFIED
        # Must be supported by CatalystAssessment evidence_id (see opportunity-ranking skill)
        "catalyst_boost": lambda c: float(c.get("catalyst_boost") or 0),
    }

    ranked = rnk.rank_candidates(candidates, weights, extractors)
    return {"rankings": ranked, "candidate_count": len(ranked)}


@router.post("/portfolio")
async def portfolio_analytics(body: dict[str, Any], _auth=Depends(require_token)) -> dict:
    """Compute portfolio exposure and concentration metrics."""
    positions = body.get("positions", [])
    equity = _d(body.get("equity") or 0)
    sectors = body.get("sectors", {})

    result: dict[str, Any] = {}
    if positions and equity > 0:
        result["gross_exposure"] = str(pfl.gross_exposure(positions))
        result["net_exposure"] = str(pfl.net_exposure(positions))
        weights = pfl.position_weights(positions, equity)
        result["position_weights"] = {k: str(v) for k, v in weights.items()}
        result["max_concentration"] = str(pfl.max_concentration(weights))
        s_weights = pfl.sector_weights(positions, sectors, equity)
        result["sector_weights"] = {k: str(v) for k, v in s_weights.items()}
    else:
        result["note"] = "No positions or zero equity — no metrics computed"

    return result


@router.post("/execution")
async def execution_analytics(body: dict[str, Any], _auth=Depends(require_token)) -> dict:
    """Compute execution quality metrics from order records."""
    orders = body.get("orders", [])
    summary = exc_.order_outcome_summary(orders)
    # Serialize Decimal
    return {
        k: str(v) if isinstance(v, Decimal) else v
        for k, v in summary.items()
    }


@router.post("/performance")
async def performance_analytics(body: dict[str, Any], _auth=Depends(require_token)) -> dict:
    """Compute performance statistics from closed trade records."""
    trades = body.get("trades", [])
    for t in trades:
        t.setdefault("gross_pnl", "0")
        t.setdefault("costs_known", False)

    stats = perf.trade_statistics(trades)

    equity_curve = [_d(e) for e in body.get("equity_curve", [])]
    if equity_curve:
        stats["max_drawdown"] = perf.maximum_drawdown(equity_curve)

    if body.get("equity_start") and body.get("equity_end"):
        mdr = perf.cash_flow_aware_return(
            _d(body["equity_start"]),
            _d(body["equity_end"]),
            _d(body.get("deposits", "0")),
            _d(body.get("withdrawals", "0")),
        )
        stats["modified_dietz_return"] = mdr

    # Serialize Decimal/None
    return {
        k: str(v) if isinstance(v, Decimal) else v
        for k, v in stats.items()
    }
