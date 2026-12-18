"""market-regime: the session's MarketRegimeAssessment (market-wide, PUBLIC_OBSERVATION).

fetch (existing record, prior-session daily features, today's 1-minute bars, market
analytics) → compute (``classify_regime`` + ``build_regime_record``, pure) → publish
(fixed per-session id, ``<id>-r<ts>`` revisions).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from alt_agi.contracts.core import MARKET_WIDE_STRATEGY_ID, SourceType
from alt_agi.pipeline.skills.common import ET_TZ, intel_id, isoformat, logger, producer_run_id

if TYPE_CHECKING:
    from alt_agi.pipeline.deterministic import DeterministicSkillRunner

MIN_DAILY_BARS_FOR_TREND = 28  # ADX(14) needs 2x14 bars
_VOL_LOW = Decimal("0.12")
_VOL_HIGH = Decimal("0.25")
_VIX_HIGH = Decimal("25")
_GAP_THRESHOLD = Decimal("0.003")  # ±0.3%: a ±1% SPY gap happens only a few percent of days
_AD_BULL = Decimal("2.0")
_AD_BEAR = Decimal("0.5")
_ADX_TRENDING = Decimal("20")
_MIN_VOTES = 2


# ── pure helpers ─────────────────────────────────────────────────────────────


def volatility_rule(rv: Any, vix: Any, volatility: str) -> str:
    """Name the rule that produced the volatility label (record transparency).

    A live agent review flagged volatility=HIGH as inconsistent with SPY realized vol in
    the NORMAL band — the label was correct (VIX>25 override) but the record never said so.
    """
    try:
        rv_d = Decimal(str(rv)) if rv is not None else None
        vix_d = Decimal(str(vix)) if vix is not None else None
    except Exception:
        return "unknown"
    if rv_d is None:
        return "no realized vol"
    band = "LOW" if rv_d < _VOL_LOW else ("NORMAL" if rv_d <= _VOL_HIGH else "HIGH")
    if volatility == "HIGH" and band != "HIGH" and vix_d is not None and vix_d > _VIX_HIGH:
        return f"VIX override (VIX {vix_d} > 25; realized-vol band {band})"
    return f"realized-vol band {band}"


def regime_timing_note(now: datetime, session_date: str, gap_used: bool) -> str:
    """TIMING limitation that states when the regime was actually computed."""
    from alt_agi.market_calendar import session_close_et  # noqa: PLC0415

    now_et = now.astimezone(ET_TZ)
    day = now_et.date().isoformat()
    try:
        close = session_close_et(session_date)
    except Exception:  # noqa: BLE001 — an unparseable date has no close
        close = None
    after_close = day > session_date or (day == session_date and close is not None and now_et >= close)
    gap = (
        "opening gap included from the session's 1-minute bars"
        if gap_used
        else "opening gap not included (no session bars or previous close)"
    )
    if after_close:
        return (
            f"TIMING: post-close computation for {session_date} — {gap}; this is a "
            f"retrospective view, not what a pre-open consumer saw"
        )
    if now_et.time() < datetime.strptime("09:30", "%H:%M").time() and day == session_date:
        return (
            "TIMING: pre-open estimate — prior-session daily features only; opening "
            "gap not yet available (refreshed at the open)"
        )
    if day < session_date:
        return (
            f"TIMING: computed before {session_date} — prior-session daily features only; opening gap not yet available"
        )
    return f"TIMING: open refresh during the regular session — {gap}"


def prior_bars(sym: dict[str, Any], session_date: str) -> tuple[list, list, list]:
    """(highs, lows, closes) of daily bars dated strictly before ``session_date``.

    The endpoint already applies ``before=``; this is the belt-and-braces check for a
    response that carries ``dates`` (an older/cached payload must not leak the
    session's own partial bar into prior-session features).
    """
    highs, lows, closes = sym.get("highs", []), sym.get("lows", []), sym.get("closes", [])
    dates = sym.get("dates") or []
    if dates and len(dates) == len(closes):
        keep = [i for i, d in enumerate(dates) if str(d)[:10] < session_date]
        highs = [highs[i] for i in keep if i < len(highs)]
        lows = [lows[i] for i in keep if i < len(lows)]
        closes = [closes[i] for i in keep]
    return highs, lows, closes


def prior_close(regime_inputs: dict[str, Any], session_date: str) -> Any:
    """Previous session close for the opening gap — never a bar dated ≥ session_date."""
    close = regime_inputs.get("spy_latest_close")
    latest = regime_inputs.get("spy_latest_date")
    if close is None or (latest and str(latest)[:10] >= session_date):
        return None
    return close


def _decimal(value: Any) -> Decimal | None:
    try:
        return Decimal(str(value))
    except Exception:
        return None


def _volatility(analytics: dict[str, Any], regime_inputs: dict[str, Any]) -> str:
    """SPY realized vol < 0.12 → LOW; 0.12-0.25 → NORMAL; > 0.25 → HIGH; VIX > 25 → HIGH."""
    vol_str = analytics.get("spy_realized_vol_annualized")
    vix_close = regime_inputs.get("vix_latest_close")
    volatility = "UNKNOWN"
    vol = _decimal(vol_str) if vol_str else None
    if vol is not None:
        volatility = "LOW" if vol < _VOL_LOW else ("NORMAL" if vol <= _VOL_HIGH else "HIGH")
    if vix_close and volatility in ("LOW", "NORMAL"):
        vix = _decimal(vix_close)
        if vix is not None and vix > _VIX_HIGH:
            volatility = "HIGH"
    return volatility


def _threshold_vote(value: Any, bull_above: Decimal, bear_below: Decimal) -> str | None:
    d = _decimal(value) if value else None
    if d is None:
        return None
    if d > bull_above:
        return "BULLISH"
    if d < bear_below:
        return "BEARISH"
    return None


def _direction_signals(analytics: dict[str, Any], regime_inputs: dict[str, Any]) -> list[str]:
    signals: list[str] = []
    gap_vote = _threshold_vote(analytics.get("opening_gap"), _GAP_THRESHOLD, -_GAP_THRESHOLD)
    if gap_vote:
        signals.append(gap_vote)
    breadth = analytics.get("breadth", {})
    if isinstance(breadth, dict):
        ad_vote = _threshold_vote(breadth.get("ad_ratio"), _AD_BULL, _AD_BEAR)
        if ad_vote:
            signals.append(ad_vote)
    for key in ("spy_above_sma_200", "spy_above_sma_50", "spy_above_ema_20"):
        above = regime_inputs.get(key)
        if above is True:
            signals.append("BULLISH")
        elif above is False:
            signals.append("BEARISH")
    return signals


def _direction(signals: list[str]) -> str:
    if len(signals) < _MIN_VOTES:
        return "UNKNOWN"
    bull, bear = signals.count("BULLISH"), signals.count("BEARISH")
    if bull > bear:
        return "BULLISH"
    if bear > bull:
        return "BEARISH"
    return "NEUTRAL"


def _structure(regime_inputs: dict[str, Any]) -> str:
    """Daily trend strength: Wilder ADX(14) on daily bars > 20 → TRENDING, else RANGING."""
    adx_str = regime_inputs.get("spy_adx_14")
    if adx_str is None:
        return "UNKNOWN"
    adx = _decimal(adx_str)
    if adx is None:
        return "UNKNOWN"
    return "TRENDING" if adx > _ADX_TRENDING else "RANGING"


def classify_regime(analytics: dict[str, Any], regime_inputs: dict[str, Any]) -> tuple[str, str, str]:
    """Classify direction/structure/volatility from analytics output.

    Rules from market-regime SKILL.md:
    - volatility: SPY realized vol < 0.12 → LOW; 0.12-0.25 → NORMAL; > 0.25 → HIGH
                  VIX > 25 overrides toward HIGH
    - direction:  opening_gap > +0.003 → BULLISH; < -0.003 → BEARISH
                  breadth.ad_ratio > 2.0 → BULLISH; < 0.5 → BEARISH
                  spy_above_sma_200=True → BULLISH; False → BEARISH
                  spy_above_sma_50=True → BULLISH; False → BEARISH
                  spy_above_ema_20=True → BULLISH; False → BEARISH
                  Majority vote; < 2 signals or tie → UNKNOWN / NEUTRAL
    - structure:  SPY daily ADX(14) > 20 → TRENDING; else RANGING; no ADX → UNKNOWN
    """
    direction = _direction(_direction_signals(analytics, regime_inputs))
    return direction, _structure(regime_inputs), _volatility(analytics, regime_inputs)


def tail_scenarios(
    vix: float | None,
    realized_vol_ann: float | None,
) -> list[dict[str, Any]]:
    """Generate tail risk scenarios from VIX and realized vol.

    Returns a list of {scenario, trigger, prob_estimate, description} dicts.
    Probabilities are order-of-magnitude signals, not calibrated forecasts.
    The agent tier can refine these when macro context elevates specific risks.
    """
    scenarios: list[dict[str, Any]] = []
    try:
        if vix is not None:
            vix_f = float(vix)
            if vix_f > 30:
                prob = round(min(0.15, (vix_f - 30) / 100 + 0.05), 4)
                scenarios.append(
                    {
                        "scenario": "elevated_tail_risk",
                        "trigger": f"VIX={vix_f:.1f} > 30",
                        "prob_estimate": prob,
                        "description": (
                            "Elevated VIX indicates heightened market stress. "
                            "ORB gaps are more likely to reverse intraday. "
                            "Consider reducing position size or skipping session."
                        ),
                    }
                )
            elif vix_f > 20:
                prob = round(min(0.07, (vix_f - 20) / 200 + 0.02), 4)
                scenarios.append(
                    {
                        "scenario": "moderate_tail_risk",
                        "trigger": f"VIX={vix_f:.1f} > 20",
                        "prob_estimate": prob,
                        "description": (
                            "Moderate VIX elevation. Gap continuation probabilities "
                            "slightly reduced versus low-VIX baseline."
                        ),
                    }
                )
        if realized_vol_ann is not None:
            rv = float(realized_vol_ann)
            if rv > 0.30:
                prob = round(min(0.12, (rv - 0.30) * 0.5), 4)
                scenarios.append(
                    {
                        "scenario": "vol_spike_continuation",
                        "trigger": f"realized_vol_ann={rv:.2f} > 0.30",
                        "prob_estimate": prob,
                        "description": (
                            "High realized volatility increases probability of intraday "
                            "reversal during OR formation. ATR-based stops may be hit "
                            "before breakout confirms."
                        ),
                    }
                )
    except (TypeError, ValueError):
        pass
    return scenarios


# ── record ───────────────────────────────────────────────────────────────────


@dataclass
class RegimeObservation:
    """Everything the regime record is computed from (fetched inputs + scope)."""

    session_date: str
    now: datetime
    phase: str
    context: dict[str, Any]
    regime_inputs: dict[str, Any]
    analytics: dict[str, Any] = field(default_factory=dict)
    limitations: list[str] = field(default_factory=list)
    supersedes_id: str | None = None

    @property
    def spy_available(self) -> bool:
        return bool(self.regime_inputs.get("spy_available", False))

    @property
    def status(self) -> str:
        return "COMPLETE" if self.spy_available else "INSUFFICIENT_DATA"


def _regime_evidence(o: RegimeObservation, evidence_id: str, as_of: str) -> list[dict[str, Any]]:
    return [
        {
            "evidence_id": evidence_id,
            "source": "yahoo-finance-adapter",
            "source_reference": "/v1/market-data/regime-inputs",
            "observed_at": as_of,
            "available_at": as_of,
            "description": (
                f"Yahoo Finance SPY+QQQ daily bars (confirmed closes through "
                f"{o.regime_inputs.get('spy_latest_date', 'unknown')}). "
                f"source_type=PUBLIC_OBSERVATION."
            ),
            "content_digest": hashlib.sha256(json.dumps(o.analytics, sort_keys=True).encode()).hexdigest()[:16],
        }
    ]


def _regime_findings(o: RegimeObservation, labels: tuple[str, str, str], evidence_id: str) -> list[dict[str, Any]]:
    direction, structure, volatility = labels
    vix_close_val = o.regime_inputs.get("vix_latest_close")
    rv_ann_val = o.analytics.get("spy_realized_vol_annualized")
    return [
        {
            "finding": (
                f"direction={direction} (observation: SPY SMA50/SMA200 trend, opening gap and breadth when available, "
                f"inference: classified per threshold table)"
            ),
            "evidence_ids": [evidence_id],
        },
        {
            "finding": (
                f"structure={structure} (observation: SPY daily ADX(14)="
                f"{o.regime_inputs.get('spy_adx_14', 'n/a')}, inference: TRENDING if ADX>20)"
            ),
            "evidence_ids": [evidence_id],
        },
        {
            "finding": (
                f"volatility={volatility} (observation: SPY 10-day realized vol "
                f"{rv_ann_val if rv_ann_val is not None else 'n/a'}, VIX "
                f"{vix_close_val if vix_close_val is not None else 'n/a'}; inference: "
                f"LOW<0.12, NORMAL 0.12-0.25, HIGH>0.25, and VIX>25 raises LOW/NORMAL "
                f"to HIGH — rule applied: {volatility_rule(rv_ann_val, vix_close_val, volatility)})"
            ),
            "evidence_ids": [evidence_id],
        },
    ]


def _regime_metrics(o: RegimeObservation) -> dict[str, Any]:
    return {
        **o.analytics,
        "regime_phase": o.phase,
        "spy_adx_14": o.regime_inputs.get("spy_adx_14"),
        "spy_above_ema_20": o.regime_inputs.get("spy_above_ema_20"),
        "spy_above_sma_50": o.regime_inputs.get("spy_above_sma_50"),
        "spy_above_sma_200": o.regime_inputs.get("spy_above_sma_200"),
    }


def _regime_summary(o: RegimeObservation, labels: tuple[str, str, str], n_tail: int) -> str:
    direction, structure, volatility = labels
    return (
        f"Deterministic market regime: {direction} {structure} with {volatility} volatility. "
        f"SPY data: {'available' if o.spy_available else 'UNAVAILABLE'}. "
        f"Window: 10 confirmed daily closes through "
        f"{o.regime_inputs.get('spy_latest_date', 'unknown')}. "
        f"Tail scenarios: {n_tail}. "
        f"These are observations; whether regime persists into today's session is an inference."
    )


def build_regime_record(o: RegimeObservation) -> dict[str, Any]:
    """The MarketRegimeAssessment record (pure)."""
    labels = classify_regime(o.analytics, o.regime_inputs)
    direction, structure, volatility = labels
    evidence_id = f"ev-regime-yahoo-{o.session_date}"
    as_of = isoformat(o.now)
    scenarios = tail_scenarios(o.regime_inputs.get("vix_latest_close"), o.analytics.get("spy_realized_vol_annualized"))
    return {
        "intelligence_id": intel_id("market-regime", o.session_date, "" if o.phase == "premarket" else "open"),
        "supersedes_id": o.supersedes_id,
        "producer_run_id": producer_run_id(o.session_date),
        "skill_name": "market-regime",
        "skill_version": "2.0.0",
        "model_id": "deterministic",
        "context": o.context,
        "input_snapshot_ids": [],
        "as_of": as_of,
        "valid_until": isoformat(o.now + timedelta(hours=4)),
        "status": o.status,
        "evidence": _regime_evidence(o, evidence_id, as_of),
        "findings": _regime_findings(o, labels, evidence_id),
        "metrics": _regime_metrics(o),
        "typed_output": {
            "direction": direction,
            "structure": structure,
            "volatility": volatility,
            "methodology_id": "market-regime-deterministic-v1",
            "methodology_version": "1.0.0",
            "observation_window_days": 10,
            "quantitative_features": o.analytics,
            "evidence_ids": [evidence_id],
            "tail_scenarios": scenarios,
            "orb_implications": "",  # populated by agent tier when AGENT_URL is configured
        },
        "typed_output_type": "MarketRegimeAssessment",
        "summary": _regime_summary(o, labels, len(scenarios)),
        "limitations": o.limitations
        + [
            "DETERMINISTIC: math-only (no qualitative synthesis); this record is the "
            "decision of record — agent-tier reviews are advisory and never supersede it",
            "WINDOW: 10-day realized vol; intraday conditions may differ from daily regime",
            regime_timing_note(o.now, o.session_date, "opening_gap" in o.analytics),
        ],
    }


# ── fetch ────────────────────────────────────────────────────────────────────


@dataclass
class PriorRegime:
    record: dict[str, Any] | None = None
    phase: str | None = None
    supersedes_id: str | None = None
    done: dict[str, Any] | None = None  # set → nothing to do, return this


def _prior_regime(rt: DeterministicSkillRunner, phase: str, environment: str) -> PriorRegime:
    """The shared regime record already published for the session, if any.

    The regime is market-wide (strategy_id __market__), so any strategy's run finds the
    shared record instead of 409-ing on its id."""
    existing = rt._get(
        "/v1/intelligence",
        params={
            "typed_output_type": "MarketRegimeAssessment",
            "strategy_id": MARKET_WIDE_STRATEGY_ID,
            "session_date": rt._session_date,
            "exclude_expired": "true",
            "exclude_fixtures": "true",
            "limit": "1",
        },
    )
    if not existing.get("items"):
        return PriorRegime()
    prev = existing["items"][0]
    prev_phase = (prev.get("metrics") or {}).get("regime_phase", "regular")
    if prev.get("status") == "COMPLETE" and not (prev_phase == "premarket" and phase == "regular"):
        logger.info("pipeline: market-regime already exists session=%s", rt._session_date)
        return PriorRegime(prev, prev_phase, done={"created": False, "existing": prev})
    # Premarket record → refresh at the open with the opening gap; a record that is not
    # COMPLETE (provider outage) is retried and superseded once data returns.
    same_env = (prev.get("context") or {}).get("environment") == environment
    return PriorRegime(prev, prev_phase, prev.get("intelligence_id") if same_env else None)


def _add_trend_features(rt: DeterministicSkillRunner, regime_inputs: dict[str, Any]) -> None:
    """Daily SPY bars for trend strength (ADX) and short-term trend (EMA20)."""
    try:
        daily = rt._get("/v1/market-data/daily", params={"symbols": "SPY", "days": "60", "before": rt._session_date})
        spy_d = (daily.get("symbols") or {}).get("SPY") or {}
        highs, lows, closes = prior_bars(spy_d, rt._session_date)
        if len(closes) >= MIN_DAILY_BARS_FOR_TREND:
            from alt_agi.analytics.technical import adx as _adx, ema as _ema  # noqa: PLC0415

            adx_val = _adx(highs, lows, closes, 14)[-1]
            ema20 = _ema(closes, 20)[-1]
            if not adx_val.is_nan():
                regime_inputs["spy_adx_14"] = str(round(adx_val, 2))
            if not ema20.is_nan():
                regime_inputs["spy_ema_20"] = str(round(ema20, 4))
                regime_inputs["spy_above_ema_20"] = Decimal(str(closes[-1])) > ema20
    except Exception as exc:
        logger.debug("pipeline: SPY daily bars for ADX/EMA unavailable: %s", exc)


def _fetch_regime_inputs(rt: DeterministicSkillRunner) -> dict[str, Any]:
    """Prior-session daily features.

    Every daily-bar feature (returns, realized vol, SMA50/200, ADX, EMA20 and the previous
    close for the opening gap) is a PRIOR-SESSION feature: bars dated on or after the
    session date are excluded at the source (`before=`), so a run after the open — when
    yfinance carries today's partial bar — or a re-run for a past session never mixes the
    session's own prices into "previous" values. Only the opening gap / intraday structure
    use today's prices, and they come from the 1-minute session bars, explicitly."""
    regime_inputs = rt._get("/v1/market-data/regime-inputs", params={"days": "10", "before": rt._session_date})
    _add_trend_features(rt, regime_inputs)
    return regime_inputs


def _session_bars(rt: DeterministicSkillRunner, limitations: list[str]) -> list[dict[str, Any]]:
    """Today's SPY session so far (1-minute bars, regular hours); [] before the open."""
    try:
        intraday = rt._get("/v1/market-data/intraday", params={"symbol": "SPY", "interval": "1m", "days": "1"})
        return [b for b in intraday.get("bars", []) if str(b.get("t", ""))[:10] == rt._session_date]
    except Exception as exc:
        limitations.append(f"SPY intraday bars unavailable: {type(exc).__name__}")
        return []


def _fetch_analytics(rt: DeterministicSkillRunner, o: RegimeObservation) -> None:
    """Market analytics for the observation (opening gap + intraday structure when the
    session has bars and a confirmed previous close)."""
    if not o.spy_available:
        o.limitations.append("SPY data unavailable — Yahoo Finance not reachable")
        return
    payload: dict[str, Any] = {}
    for key in ("spy_returns", "qqq_returns"):
        if o.regime_inputs.get(key, []):
            payload[key] = o.regime_inputs.get(key, [])
    today_bars = _session_bars(rt, o.limitations)
    prev_close = prior_close(o.regime_inputs, o.session_date)
    if today_bars and not prev_close:
        o.limitations.append(f"OPENING_GAP_UNAVAILABLE: no confirmed close dated before {o.session_date}")
    if today_bars and prev_close:
        payload["prev_close"] = prev_close
        payload["or_open"] = today_bars[0]["o"]
        payload["bar_opens"] = [b["o"] for b in today_bars]
        payload["bar_closes"] = [b["c"] for b in today_bars]
    o.analytics = rt._post("/v1/analytics/market", payload)


# ── skill ────────────────────────────────────────────────────────────────────


def _publish(rt: DeterministicSkillRunner, o: RegimeObservation, prior: PriorRegime) -> dict[str, Any]:
    record = build_regime_record(o)
    prev = prior.record
    if prev is not None and prev.get("status") != "COMPLETE" and o.status != "COMPLETE" and prior.phase == o.phase:
        # Still no data in the same phase: keep the existing record rather than
        # stacking identical INSUFFICIENT_DATA records on every retry.
        logger.info(
            "pipeline: market-regime still %s session=%s — keeping %s",
            o.status,
            o.session_date,
            prev.get("intelligence_id"),
        )
        return {"created": False, "existing": prev, "status": o.status}
    if prior.supersedes_id and record["intelligence_id"] == prior.supersedes_id:
        # Retrying a non-COMPLETE record of the same phase: same fixed id, so revise it
        # under <id>-r<ts> (a record cannot supersede itself).
        record["intelligence_id"] = f"{prior.supersedes_id}-r{int(o.now.timestamp())}"
    result = rt._publish_fixed_id(record)
    logger.info("pipeline: market-regime published session=%s created=%s", o.session_date, result.get("created"))
    return rt._stored(result, record)


def run_market_regime(rt: DeterministicSkillRunner) -> dict[str, Any]:
    """Deterministic market regime assessment from Yahoo Finance data."""
    logger.info("pipeline: running market-regime session=%s", rt._session_date)
    now = rt.now()
    from alt_agi.adapters.tradingview_screener import current_session_phase  # noqa: PLC0415

    phase = current_session_phase(now)
    # Regime is public market data: one record per session, shared by every account
    # environment (the premarket run has no account context at all).
    record_ctx = {
        **rt._ctx,
        "environment": "public",
        "source_type": SourceType.PUBLIC_OBSERVATION.value,
        "strategy_id": MARKET_WIDE_STRATEGY_ID,
        "account_ref": "",
        "config_digest": "",
    }
    prior = _prior_regime(rt, phase, record_ctx["environment"])
    if prior.done is not None:
        return prior.done
    regime_inputs = _fetch_regime_inputs(rt)
    o = RegimeObservation(
        session_date=rt._session_date,
        now=now,
        phase=phase,
        context=record_ctx,
        regime_inputs=regime_inputs,
        limitations=list(regime_inputs.get("limitations", [])),
        supersedes_id=prior.supersedes_id,
    )
    _fetch_analytics(rt, o)
    return _publish(rt, o, prior)
