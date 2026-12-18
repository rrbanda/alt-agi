"""Opportunity-ranking features (pure): off-market signal scores, ATR projections, regime
and catalyst inputs, degraded-input limitations."""

from __future__ import annotations

import math
from typing import Any

from alt_agi.pipeline.skills.catalyst_classify import CATALYST_BOOST_BY_TYPE
from alt_agi.pipeline.skills.common import typed_output


def _gap_quality_score(
    gap_pct: float | None,
    regime_volatility: str,
    regime_direction: str,
    regime_structure: str,
) -> float:
    """Gap quality: [0,1]. Linear scale — any gap > 0% scores positively; cap at 8% to discount extreme gaps.
    HIGH volatility: effective cap 4% (gaps reverse in vol spikes).
    BULLISH+TRENDING: 1.1× multiplier (index tailwind amplifies follow-through).
    """
    if gap_pct is None or gap_pct <= 0:
        return 0.0
    effective = min(gap_pct, 4.0) if regime_volatility == "HIGH" else gap_pct
    score = min(effective, 8.0) / 8.0
    if regime_direction == "BULLISH" and regime_structure == "TRENDING":
        score = min(score * 1.1, 1.0)
    return round(score, 6)


def _catalyst_gap_term(catalyst_boost: float, gap_pct: float | None) -> float:
    """Catalyst × gap tanh interaction.

    Replaces flat boost. tanh(gap/5) bounds amplification:
    gap=2.5% → 0.46×, gap=5% → 0.76×, gap=10%+ → ~1.0×.
    Negative boosts (CONFLICTING earnings) are preserved.
    When gap_pct is None, falls back to flat boost (no gap data available).
    """
    if gap_pct is None:
        return round(catalyst_boost, 6)
    return round(catalyst_boost * math.tanh(abs(gap_pct) / 5.0), 6)


def _premarket_vol_score(premarket_volume: float | None, avg_volume_10d: float | None) -> float:
    """Pre-market volume as fraction of ADV, [0,1] capped at 25% ADV.

    <3% ADV: noise. 3-10%: moderate institutional. >10%: strong signal.
    Cap at 25% to prevent single-block distortion from dominating.
    """
    if not premarket_volume or not avg_volume_10d or avg_volume_10d <= 0:
        return 0.0
    pct = premarket_volume / avg_volume_10d * 100.0
    return round(min(pct, 25.0) / 25.0, 6)


def _ah_confirmation_score(ah_move_pct: float | None, gap_pct: float | None) -> float:
    """Binary AH confirmation: 1.0 if prior-day AH move >1% in same direction as gap.

    Two-stage setup (AH move + gap) is structurally stronger than gap-only:
    institutional repositioning began 15+ hours before OR, overnight continuation
    confirms broader participation.
    Default 0.0 (neutral) when either value missing — never penalizes absence.
    """
    if ah_move_pct is None or gap_pct is None:
        return 0.0
    if abs(ah_move_pct) >= 1.0 and (ah_move_pct > 0) == (gap_pct > 0):
        return 1.0
    return 0.0


def _spy_gap_match_score(spy_direction: str, gap_pct: float | None, catalyst_type: str) -> float:
    """SPY pre-market direction alignment.

    +0.05 when SPY and stock gap in same direction (index tailwind).
    -0.03 penalty only for soft catalysts (NEWS_ONLY, ANALYST_ACTION, NONE)
      when divergent — hard catalysts (EARNINGS, REGULATORY) are robust to SPY divergence.
    0.0 when gap_pct is None or SPY data unavailable.
    """
    if gap_pct is None or spy_direction == "flat":
        return 0.0
    candidate_direction = "up" if gap_pct > 0 else "down"
    if spy_direction == candidate_direction:
        return 0.05
    soft_catalysts = {"NEWS_ONLY", "ANALYST_ACTION", "NONE", ""}
    if catalyst_type in soft_catalysts:
        return -0.03
    return 0.0


# Regime multipliers for ATR-based return projection.
# Maps (direction, structure) → expected follow-through multiplier (× ATR%).
# BULLISH+TRENDING: strongest index tailwind; BEARISH+RANGING: worst environment for ORB gaps.
_REGIME_RETURN_MULT: dict[tuple[str, str], float] = {
    ("BULLISH", "TRENDING"): 1.30,
    ("BULLISH", "RANGING"): 0.90,
    ("BULLISH", "UNKNOWN"): 1.00,
    ("NEUTRAL", "TRENDING"): 1.00,
    ("NEUTRAL", "RANGING"): 0.80,
    ("NEUTRAL", "UNKNOWN"): 0.90,
    ("BEARISH", "TRENDING"): 0.70,
    ("BEARISH", "RANGING"): 0.60,
    ("BEARISH", "UNKNOWN"): 0.65,
    ("UNKNOWN", "UNKNOWN"): 0.90,
}

# Volatility factor for ATR-based stop distance estimation.
# HIGH volatility → wider natural stop (OR range tends to be larger).
_VOL_STOP_FACTOR: dict[str, float] = {
    "HIGH": 0.50,
    "NORMAL": 0.35,
    "LOW": 0.25,
    "UNKNOWN": 0.35,
}


def _predicted_return_pct(
    atr: float | None,
    or_open: float | None,
    regime_direction: str,
    regime_structure: str,
    catalyst_boost: float,
) -> float | None:
    """ATR-based expected return for ORB breakout follow-through (% of entry).

    Not a forecast. A contextual baseline for position sizing: 'if the gap
    follows through, how far does it historically travel given this regime?'
    For the backend consumer, divide by risk_estimate_pct to get the R:R ratio.
    """
    if not atr or not or_open or or_open <= 0:
        return None
    atr_pct = atr / or_open * 100.0
    regime_mult = _REGIME_RETURN_MULT.get(
        (regime_direction, regime_structure),
        _REGIME_RETURN_MULT.get(("UNKNOWN", "UNKNOWN"), 0.9),
    )
    # Catalyst amplifies expected return proportionally (not additively).
    # Hard cap: strong catalyst in great regime can at most 2× the ATR expectation.
    catalyst_mult = min(1.0 + max(0.0, catalyst_boost * 0.6), 2.0)
    return round(atr_pct * regime_mult * catalyst_mult, 4)


def _risk_estimate_pct(
    atr: float | None,
    or_open: float | None,
    or_low: float | None,
    regime_volatility: str,
) -> float | None:
    """Stop distance as % of entry — natural stop for ORB is OR-low.

    When OR-low is available, uses actual spread. Falls back to ATR fraction
    with volatility adjustment. Backend consumer sets hard stop at this distance.
    """
    if not or_open or or_open <= 0:
        return None
    if or_low and or_low > 0 and or_open > or_low:
        return round((or_open - or_low) / or_open * 100.0, 4)
    if atr and atr > 0:
        factor = _VOL_STOP_FACTOR.get(regime_volatility, 0.35)
        return round(atr / or_open * factor * 100.0, 4)
    return None


def _degraded_input_limitations(
    regime_record: dict[str, Any] | None,
    catalyst_record: dict[str, Any] | None,
    upstream_errors: dict[str, str],
) -> list[str]:
    """Limitations for ranking inputs that are missing because an upstream skill failed
    (or produced no usable record). Each entry starts with its code (``CODE: ...``)."""
    out: list[str] = []

    def _why(key: str, rec: dict[str, Any] | None) -> str | None:
        if upstream_errors.get(key):
            return f"failed ({str(upstream_errors[key])[:200]})"
        if rec is None:
            return "produced no record"
        if rec.get("status") == "INSUFFICIENT_DATA":
            return "record is INSUFFICIENT_DATA"
        return None

    why = _why("market_regime", regime_record)
    if why:
        out.append(f"REGIME_UNAVAILABLE: market-regime {why} — regime features defaulted to NEUTRAL/UNKNOWN/NORMAL")
    why = _why("catalyst_research", catalyst_record)
    if why:
        out.append(
            f"CATALYST_UNAVAILABLE: catalyst-research {why} — no catalyst boosts or "
            "conflicts applied; this ranking is NOT catalyst-aware"
        )
    return out


def regime_features(regime_record: dict[str, Any] | None) -> tuple[str, str, str]:
    """(direction, structure, volatility) of the regime record; NEUTRAL/UNKNOWN/NORMAL without one."""
    if not regime_record:
        return "NEUTRAL", "UNKNOWN", "NORMAL"
    rto = typed_output(regime_record)
    return rto.get("direction", "NEUTRAL"), rto.get("structure", "UNKNOWN"), rto.get("volatility", "NORMAL")


def _boost(status: str, ctype: str, confidence: float) -> float | None:
    """Signed ranking boost for one catalyst item (None = no boost entry)."""
    if status == "CONFIRMED":
        return CATALYST_BOOST_BY_TYPE.get(ctype, 0.10) * confidence
    if status == "UNVERIFIED":
        return 0.05 * confidence
    if status == "CONFLICTING":
        # Negative catalyst (offering / bearish news): type-specific penalty
        return CATALYST_BOOST_BY_TYPE.get(ctype, -0.10) * confidence
    return None


def catalyst_signals(
    catalyst_record: dict[str, Any] | None,
) -> tuple[dict[str, float], dict[str, str], dict[str, list[str]]]:
    """(boost, catalyst_type, evidence_ids) per symbol from the CatalystAssessment.

    catalyst_confidence=1.0 for keyword-classified items (backward compatible);
    Nemotron-classified items carry the actual probability. The base boost is multiplied,
    so a 0.61-confidence EARNINGS_SURPRISE earns proportionally less than 0.998."""
    boosts: dict[str, float] = {}
    types: dict[str, str] = {}
    evidence_ids: dict[str, list[str]] = {}
    if not catalyst_record:
        return boosts, types, evidence_ids
    for item in typed_output(catalyst_record).get("catalysts", []):
        sym = item.get("symbol", "")
        status = item.get("status", "NONE_FOUND")
        ctype = item.get("catalyst_type", "NONE")
        types[sym] = ctype
        boost = _boost(status, ctype, float(item.get("catalyst_confidence", 1.0)))
        if boost is not None:
            boosts[sym] = boost
        if status in ("CONFIRMED", "UNVERIFIED"):
            evidence_ids[sym] = item.get("evidence_ids", [])
    return boosts, types, evidence_ids


def conflicting_symbols(catalyst_record: dict[str, Any] | None) -> list[str]:
    if not catalyst_record:
        return []
    return [
        item["symbol"]
        for item in typed_output(catalyst_record).get("catalysts", [])
        if item.get("status") == "CONFLICTING"
    ]
