"""Deterministic analytics use cases behind ``POST /v1/analytics/{market,ranking}``.

Pure computations over the request body (no persistence). Shared by the HTTP router and
the pipeline's in-process transport so both produce exactly the same response.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from alt_agi.analytics import market as mkt
from alt_agi.analytics import ranking as rnk
from alt_agi.contracts.errors import ValidationFailed


def _d(x) -> Decimal:
    return Decimal(str(x))


def _stringify(values: dict[str, Any]) -> dict[str, Any]:
    return {k: str(v) if isinstance(v, Decimal) else v for k, v in values.items()}


def _return_features(body: dict[str, Any], result: dict[str, Any]) -> None:
    spy_returns = [_d(r) for r in body.get("spy_returns", [])]
    if len(spy_returns) >= 2:
        result["spy_realized_vol_annualized"] = str(mkt.realized_volatility_annualized(spy_returns))
    qqq_returns = [_d(r) for r in body.get("qqq_returns", [])]
    if spy_returns and qqq_returns and len(spy_returns) == len(qqq_returns):
        result["qqq_relative_strength"] = str(mkt.relative_strength(qqq_returns, spy_returns))


def _session_features(body: dict[str, Any], result: dict[str, Any]) -> None:
    advance = body.get("advance")
    decline = body.get("decline")
    if advance is not None and decline is not None:
        breadth = mkt.market_breadth(int(advance), int(decline), int(body.get("unchanged", 0)))
        result["breadth"] = _stringify(breadth)
    if "or_open" in body and "prev_close" in body:
        result["opening_gap"] = str(mkt.opening_gap(_d(body["prev_close"]), _d(body["or_open"])))
    if body.get("bar_opens") and body.get("bar_closes"):
        opens = [_d(o) for o in body["bar_opens"]]
        closes = [_d(c) for c in body["bar_closes"]]
        result["intraday_trend"] = _stringify(mkt.intraday_trend(opens, closes))


def _ftd_features(body: dict[str, Any], result: dict[str, Any]) -> None:
    """Follow-through day + distribution-day count: bar_closes, bar_highs, bar_lows and
    bar_volumes all present and the same length."""
    bar_highs_raw = body.get("bar_highs", [])
    bar_lows_raw = body.get("bar_lows", [])
    bar_volumes_raw = body.get("bar_volumes", [])
    bar_closes_raw = body.get("bar_closes", [])
    if not (bar_closes_raw and bar_highs_raw and bar_lows_raw and bar_volumes_raw):
        return
    c = [_d(x) for x in bar_closes_raw]
    h = [_d(x) for x in bar_highs_raw]
    lo = [_d(x) for x in bar_lows_raw]
    v = [int(x) for x in bar_volumes_raw]
    if len(c) == len(h) == len(lo) == len(v):
        result["follow_through_day"] = mkt.follow_through_day(c, h, lo, v)
        result["distribution_day_count"] = mkt.distribution_day_count(c, h, lo, v)


def market_features(body: dict[str, Any]) -> dict[str, Any]:
    """Market regime features from supplied observations (see the router docstring)."""
    result: dict[str, Any] = {}
    _return_features(body, result)
    _session_features(body, result)
    _ftd_features(body, result)
    return result


def rank(body: dict[str, Any]) -> dict[str, Any]:
    """Rank candidates deterministically (percentile or min-max normalisation)."""
    candidates = body.get("candidates", [])
    if not candidates:
        raise ValidationFailed(detail="candidates list required")

    weight_input = body.get(
        "weights",
        {
            "relative_volume": "1.0",
            "or_volume": "0.5",
            "atr_inverted": "0.3",
        },
    )
    weights = {k: _d(v) for k, v in weight_input.items()}

    def _num(c: dict, key: str) -> float | None:
        """Field as float, or None when absent — a missing value must earn no
        credit (rank_candidates scores NaN as 0), never be treated as a real 0."""
        v = c.get(key)
        if v is None or v == "":
            return None
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    def _price(c: dict) -> float | None:
        for key in ("or_open", "or_close", "prior_close", "close"):
            p = _num(c, key)
            if p is not None and p > 0:
                return p
        return None

    def _atr_pct(c: dict) -> float | None:
        atr, price = _num(c, "atr"), _price(c)
        return atr / price * 100.0 if atr is not None and price else None

    def _dollar_or_volume(c: dict) -> float | None:
        vol, price = _num(c, "or_volume"), _price(c)
        return vol * price if vol is not None and price else None

    def _neg(v: float | None) -> float | None:
        return -v if v is not None else None

    extractors = {
        "relative_volume": lambda c: _num(c, "relative_volume"),
        "or_volume": lambda c: _num(c, "or_volume"),
        # Dollar ATR (legacy): biased toward low-priced stocks — prefer atr_pct_inverted
        "atr_inverted": lambda c: _neg(_num(c, "atr")),
        # Scale-free: ATR as % of price, inverted (lower relative volatility scores higher)
        "atr_pct_inverted": lambda c: _neg(_atr_pct(c)),
        # Opening-range dollar volume — liquidity comparable across price levels
        "dollar_or_volume": _dollar_or_volume,
        "catalyst_boost": lambda c: float(c.get("catalyst_boost") or 0),
        # Off-market signal extractors — pre-computed scores where 0 means "no signal"
        "gap_quality": lambda c: float(c.get("gap_quality") or 0),
        "premarket_vol": lambda c: float(c.get("premarket_vol") or 0),
        "catalyst_gap_term": lambda c: float(c.get("catalyst_gap_term") or 0),
        "ah_confirmation": lambda c: float(c.get("ah_confirmation") or 0),
        "spy_gap_match": lambda c: float(c.get("spy_gap_match") or 0),
    }

    normalization = body.get("normalization", "percentile")
    if normalization not in ("percentile", "minmax"):
        raise ValidationFailed(detail="normalization must be 'percentile' or 'minmax'")
    ranked = rnk.rank_candidates(candidates, weights, extractors, normalization=normalization)
    return {"rankings": ranked, "candidate_count": len(ranked)}
