"""Deterministic skill implementations for the autonomous pipeline.

These run without an LLM — math-only analytics using Python and the REST API.
They produce Tier 1 intelligence records that can later be superseded by the
agent tier when ALT_AGI_AGENT_URL is configured.

All functions call alt-agi's own REST API internally — they are not shortcuts
that bypass validation. This means provenance, idempotency, and evidence chains
are enforced identically to agent-published records.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, UTC
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from alt_agi.contracts.core import SourceType
from alt_agi.contracts.core import MARKET_WIDE_STRATEGY_ID

logger = logging.getLogger(__name__)

_SESSION_DATE_FMT = "%Y-%m-%d"


def _now_utc() -> datetime:
    return datetime.now(UTC)


# Catalyst boost by type — higher boost for stronger catalysts.
# Applied in run_opportunity_ranking() to influence contextual_rank.
CATALYST_BOOST_BY_TYPE: dict[str, float] = {
    "EARNINGS_SURPRISE": 0.25,
    "REGULATORY_EVENT": 0.20,
    "ANALYST_ACTION": 0.15,
    "NEWS_ONLY": 0.10,
    "FILING_ONLY": 0.08,
    "SECTOR_CATALYST": 0.05,
    "NONE": 0.00,
    # Negative catalysts for a long-only gap-up strategy: dilution caps gap-ups
    # and bearish news makes gaps fade. Published as status=CONFLICTING.
    "OFFERING": -0.20,
    "BEARISH_NEWS": -0.15,
}
_ET_TZ = ZoneInfo("America/New_York")
NEGATIVE_CATALYST_TYPES = frozenset({"OFFERING", "BEARISH_NEWS"})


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


_CATALYST_TYPE_OPTIONS = [
    "EARNINGS_SURPRISE",
    "ANALYST_ACTION",
    "REGULATORY_EVENT",
    "SECTOR_CATALYST",
    "FILING_ONLY",
    "NEWS_ONLY",
    "OFFERING",
    "BEARISH_NEWS",
    "NONE",
]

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


def _tail_scenarios(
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


def _filing_age_days(filing: dict[str, Any], session_dt: datetime) -> int | None:
    """Calendar days from filing date to session date (0 = filed on session day).
    Negative = filed after the session date (not knowable at decision time)."""
    try:
        filed = datetime.strptime(filing["filed_at"], _SESSION_DATE_FMT).replace(tzinfo=UTC)
    except (KeyError, TypeError, ValueError):
        return None
    return (session_dt - filed).days


FILING_WINDOW_SESSIONS = 5  # catalyst filing look-back, NYSE trading days
SINGLE_LEG_NONE_CONFIDENCE = 0.5  # NONE_FOUND when only SEC EDGAR was searched


def _filing_age_sessions(filing: dict[str, Any], session_date: str) -> int | None:
    """NYSE trading days from the filing date to ``session_date``.

    0 = filed on the session date (or on the non-trading days just before it, e.g. a
    Saturday filing for a Monday session); 1 = filed on the previous trading day, and
    so on. Negative = filed after the session date (look-ahead). None = no/bad date.
    """
    from datetime import date as _date  # noqa: PLC0415

    from alt_agi.market_calendar import is_trading_day  # noqa: PLC0415

    try:
        filed = datetime.strptime(str(filing["filed_at"])[:10], _SESSION_DATE_FMT).date()
        session = _date.fromisoformat(session_date)
    except (KeyError, TypeError, ValueError):
        return None
    if filed > session:
        return -1
    if (session - filed).days > 60:  # far outside any window — skip the walk
        return 999
    n, d = 0, filed + timedelta(days=1)
    while d <= session:
        if is_trading_day(d) and d != session:
            n += 1
        d += timedelta(days=1)
    # Trading days strictly between filing and session, plus one if the filing day itself
    # was a trading day before the session (it is then a whole session back).
    if filed < session and is_trading_day(filed):
        n += 1
    return n


def _is_earnings_8k(filing: dict[str, Any]) -> bool | None:
    """True if an 8-K reports Item 2.02 (Results of Operations), False if its
    items are known and exclude 2.02, None if items are unknown."""
    if filing.get("form") != "8-K":
        return False
    items = filing.get("items")
    if not items:
        return None
    return "2.02" in items


def _is_fresh_for_session(filing: dict[str, Any], session_date: str) -> bool:
    """True when the filing became public between the prior session's close
    (16:00 ET) and this session's open (09:30 ET) — i.e. it can explain today's
    gap. Uses EDGAR acceptance time; without it, falls back to the filing date
    being the session date or the previous trading day."""
    from alt_agi.market_calendar import previous_trading_day  # noqa: PLC0415

    sess = datetime.strptime(session_date, _SESSION_DATE_FMT).date()
    prev = previous_trading_day(sess)
    start = datetime(prev.year, prev.month, prev.day, 16, 0, tzinfo=_ET_TZ)
    end = datetime(sess.year, sess.month, sess.day, 9, 30, tzinfo=_ET_TZ)
    accepted = filing.get("accepted_at")
    if accepted:
        try:
            ts = datetime.fromisoformat(str(accepted).replace("Z", "+00:00"))
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=UTC)
            return start <= ts.astimezone(_ET_TZ) <= end
        except ValueError:
            pass
    filed = filing.get("filed_at")
    return filed in (session_date, prev.strftime(_SESSION_DATE_FMT))


def _kw_match(text: str, words: list[str]) -> bool:
    """Whole-word keyword match allowing common inflections (upgrade → upgrades,
    upgraded). A trailing '*' marks an explicit prefix ('initiat*' → initiates,
    initiation). 'rate' must not match 'corporate'; 'fed' must not match 'federated'."""
    for w in words:
        if w.endswith("*"):
            pattern = r"\b" + re.escape(w[:-1]) + r"\w*"
        else:
            pattern = r"\b" + re.escape(w) + r"(?:s|es|d|ed|ing)?\b"
        if re.search(pattern, text):
            return True
    return False


def _classify_catalyst_type(
    filings: list[dict],
    articles: list[dict],
    session_dt: datetime,
    symbol: str = "",
    nemotron: Any | None = None,
    confidence_threshold: float = 0.75,
) -> tuple[str, float]:
    """Classify the catalyst type from SEC filings and news articles.

    Returns (catalyst_type, confidence) where:
    - catalyst_type: one of EARNINGS_SURPRISE, ANALYST_ACTION, REGULATORY_EVENT,
                     SECTOR_CATALYST, FILING_ONLY, NEWS_ONLY, NONE
    - confidence: Nemotron probability when model available and meets threshold;
                  1.0 for keyword-matched results (no discrimination available)

    Decision model (Nemotron) is tried first when configured. Falls back to keyword
    matching on low confidence, timeout, or any error — never blocks the pipeline.
    """
    # Only filings on or before the session date are knowable at decision time.
    recent_8ks = [
        f
        for f in filings
        if f.get("form") == "8-K" and (age := _filing_age_days(f, session_dt)) is not None and 0 <= age <= 4
    ]
    has_recent_filing = bool(recent_8ks)
    session_date = session_dt.strftime(_SESSION_DATE_FMT)
    # Earnings only count when the 2.02 8-K is fresh (prior close → today's open)
    has_earnings_8k = any(_is_earnings_8k(f) is True and _is_fresh_for_session(f, session_date) for f in recent_8ks)
    has_unknown_items_8k = any(_is_earnings_8k(f) is None for f in recent_8ks)
    # Item 3.02 = unregistered sale of equity securities → dilution
    has_offering_8k = any("3.02" in (f.get("items") or []) for f in recent_8ks)

    # Try Nemotron Decision model first
    if nemotron is not None and nemotron.available() and (filings or articles):
        filing_lines = []
        for f in filings[:3]:
            desc = f.get("description") or f.get("form", "?")
            filing_lines.append(f"- {f.get('form', '?')} filed {f.get('filed_at', '?')}: {desc[:300]}")
        article_lines = []
        for a in articles[:5]:
            title = (a.get("title") or "").strip()
            desc = (a.get("description") or "").strip()[:200]
            if title:
                article_lines.append(f"- {title}: {desc}" if desc else f"- {title}")

        state_parts = []
        if symbol:
            state_parts.append(f"Symbol: {symbol}")
        if filing_lines:
            state_parts.append("SEC filings (past 5 days):\n" + "\n".join(filing_lines))
        if article_lines:
            state_parts.append("News headlines (past 24h):\n" + "\n".join(article_lines))
        state = "\n\n".join(state_parts)

        answers = nemotron.decide(
            state,
            {
                "catalyst_type": {
                    "instructions": "What type of catalyst is this?",
                    "criteria": dict.fromkeys(_CATALYST_TYPE_OPTIONS),
                },
            },
        )
        result = answers.get("catalyst_type") if answers else None
        if result and result.meets_threshold(confidence_threshold):
            if result.label in _CATALYST_TYPE_OPTIONS:
                logger.debug(
                    "nemotron-decision: catalyst_type=%s confidence=%.3f symbol=%s",
                    result.label,
                    result.confidence,
                    symbol,
                )
                return result.label, result.confidence
        logger.debug(
            "nemotron-decision: low confidence or no result — falling back to keywords symbol=%s",
            symbol,
        )

    # Keyword matching fallback. Order matters: negative catalysts first — for a
    # long-only gap-up strategy, dilution or bearish news dominates any positive tag.
    if has_offering_8k:
        return "OFFERING", 1.0
    all_text = " ".join(((a.get("title") or "") + " " + (a.get("description") or "")).lower() for a in articles)
    offering_keywords = [
        "offering",
        "registered direct",
        "at-the-market",
        "atm program",
        "private placement",
        "shelf registration",
        "dilution",
        "dilutive",
        "convertible note",
    ]
    bearish_keywords = [
        "downgrade",
        "cut to",
        "pt cut",
        "price target cut",
        "lowers price target",
        "lowered price target",
        "misses",
        "missed",
        "below estimates",
        "lowers guidance",
        "cuts guidance",
        "guidance cut",
        "weak guidance",
        "subpoena",
        "sec investigation",
        "investigation",
        "probe",
        "antitrust",
        "lawsuit",
        "recall",
        "complete response letter",
        "crl",
        "rejected",
        "rejection",
        "delist*",
        "bankruptcy",
        "going concern",
    ]
    if articles and _kw_match(all_text, offering_keywords):
        return "OFFERING", 1.0
    if articles and _kw_match(all_text, bearish_keywords):
        return "BEARISH_NEWS", 1.0
    if has_earnings_8k:
        return "EARNINGS_SURPRISE", 1.0
    if not articles:
        return ("FILING_ONLY" if has_recent_filing else "NONE"), 1.0

    analyst_keywords = [
        "upgrade",
        "initiat*",
        "overweight",
        "outperform",
        "buy rating",
        "raises price target",
        "price target raised",
        "pt raised",
    ]
    regulatory_keywords = [
        "fda approval",
        "approval",
        "approved",
        "clearance",
        "cleared",
        "merger",
        "to acquire",
        "acquired by",
        "buyout",
        "acquisition",
    ]
    earnings_keywords = [
        "earnings",
        "eps",
        "revenue",
        "beats",
        "tops estimates",
        "raises guidance",
        "guidance",
        "quarterly",
        "results",
        "profit",
    ]
    sector_keywords = [
        "etf",
        "sector",
        "index",
        "macro",
        "fed",
        "federal reserve",
        "inflation",
        "rate cut",
        "rate hike",
        "interest rate",
    ]

    if _kw_match(all_text, regulatory_keywords):
        return "REGULATORY_EVENT", 1.0
    if _kw_match(all_text, analyst_keywords):
        return "ANALYST_ACTION", 1.0
    if _kw_match(all_text, earnings_keywords):
        # Earnings news + an 8-K whose items are unknown → likely the earnings 8-K.
        return ("EARNINGS_SURPRISE" if has_unknown_items_8k else "NEWS_ONLY"), 1.0
    if _kw_match(all_text, sector_keywords):
        return "SECTOR_CATALYST", 1.0
    return "NEWS_ONLY", 1.0


def _isoformat(dt: datetime) -> str:
    return dt.isoformat()


def _intel_id(skill: str, session_date: str, suffix: str = "") -> str:
    base = f"{skill}-{session_date}"
    if suffix:
        base = f"{base}-{suffix}"
    return base


def _strategy_tag(strategy_id: str | None) -> str:
    """Id-safe strategy component for strategy-scoped intelligence ids."""
    tag = re.sub(r"[^a-z0-9]+", "-", (strategy_id or "").lower()).strip("-")
    return tag or "nostrategy"


_EXTRACTOR_FROM_SETTINGS = object()  # sentinel: build the extractor from settings


class PipelineDeadlineExceeded(TimeoutError):
    """Raised instead of publishing once the pipeline circuit breaker has tripped."""


class DeterministicSkillRunner:
    """Runs the three-skill pipeline deterministically against alt-agi's own API."""

    def __init__(
        self,
        base_url: str,
        token: str,
        strategy_context: dict[str, Any],
        session_date: str,
        timeout: float = 30.0,
        nemotron: Any | None = None,
        nemotron_confidence_threshold: float = 0.75,
        deadline: float | None = None,
        extractor: Any | None = _EXTRACTOR_FROM_SETTINGS,
    ) -> None:
        self._base = base_url.rstrip("/")
        # time.monotonic() instant after which nothing may be published (circuit breaker).
        self._deadline = deadline
        self._cancelled = threading.Event()
        self._headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        self._ctx = strategy_context
        self._session_date = session_date
        self._timeout = timeout
        self._nemotron = nemotron
        self._nemotron_threshold = nemotron_confidence_threshold
        # ── LLM extractor hook (shadow only; alt_agi/extractors) ──────────────
        # Default: built from settings (None unless ALT_AGI_EXTRACTOR_ENABLED=true).
        # Pass extractor=None to force-disable, or an Extractor instance in tests.
        if extractor is _EXTRACTOR_FROM_SETTINGS:
            from alt_agi.extractors.factory import build_pipeline_extractor  # noqa: PLC0415

            extractor = build_pipeline_extractor(base_url, token)
        self._extractor = extractor

    # Read paths that apply environment isolation server-side. Without an
    # environment they return PUBLIC_OBSERVATION only, so the runner always scopes
    # its reads to the environment it writes under.
    _ISOLATED_READ_PATHS = ("/v1/intelligence", "/v1/snapshots")

    def _get(self, path: str, params: dict | None = None) -> dict[str, Any]:
        url = f"{self._base}{path}"
        params = dict(params or {})
        if path in self._ISOLATED_READ_PATHS and "environment" not in params:
            env = self._ctx.get("environment")
            if env:
                params["environment"] = env
        resp = httpx.get(url, headers=self._headers, params=params, timeout=self._timeout)
        resp.raise_for_status()
        return resp.json()

    def _supersedable(self, prev: dict[str, Any], skill_name: str) -> bool:
        """alt-agi only accepts supersession within one (strategy, environment, skill)
        scope. PUBLIC_OBSERVATION reads span environments, so check before linking."""
        ctx = prev.get("context") or {}
        ok = (
            prev.get("skill_name") == skill_name
            and ctx.get("strategy_id") == self._ctx.get("strategy_id")
            and ctx.get("environment") == self._ctx.get("environment")
        )
        if not ok:
            logger.info(
                "pipeline: not superseding %s — different scope (skill=%s env=%s strategy=%s)",
                prev.get("intelligence_id"),
                prev.get("skill_name"),
                ctx.get("environment"),
                ctx.get("strategy_id"),
            )
        return ok

    @staticmethod
    def _ranking_matches(rec: dict[str, Any], snap_id: str, content_digest: str) -> bool:
        """A deterministic v2 CandidateRanking of this CANDIDATES snapshot."""
        to = rec.get("typed_output") or {}
        if isinstance(to, str):
            try:
                to = json.loads(to)
            except ValueError:
                return False
        if to.get("ranking_method_id") != "deterministic-weighted-v2":
            return False
        if snap_id and to.get("candidate_snapshot_id") == snap_id:
            return True
        return bool(content_digest) and to.get("candidate_content_digest") == content_digest

    def _stored(self, post_result: dict[str, Any], record: dict[str, Any]) -> dict[str, Any]:
        """Return the published record itself (with typed_output), not the POST ack.

        Downstream skills (opportunity-ranking) read regime/catalyst typed_output; the
        POST response only carries {created, intelligence_id}. Falls back to the record
        we just sent if the read-back fails. Keeps "created" for callers/logging.
        """
        rid = post_result.get("intelligence_id") or record.get("intelligence_id")
        stored: dict[str, Any] = record
        try:
            fetched = self._get(f"/v1/intelligence/{rid}")
            if isinstance(fetched, dict) and fetched.get("typed_output") is not None:
                stored = fetched
        except Exception as exc:
            logger.debug("pipeline: read-back of %s failed, using sent record: %s", rid, exc)
        return {**stored, "created": post_result.get("created", True)}

    def cancel(self) -> None:
        """Stop this runner from publishing anything further (circuit breaker tripped)."""
        self._cancelled.set()

    def _check_publish_allowed(self, path: str) -> None:
        if self._cancelled.is_set() or (self._deadline is not None and time.monotonic() > self._deadline):
            logger.warning("pipeline: discarding late publish to %s — circuit breaker deadline passed", path)
            raise PipelineDeadlineExceeded(f"publish to {path} after circuit-breaker deadline")

    def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        self._check_publish_allowed(path)
        url = f"{self._base}{path}"
        resp = httpx.post(url, headers=self._headers, json=body, timeout=self._timeout)
        if not resp.is_success:
            logger.error("pipeline: POST %s failed %d: %s", path, resp.status_code, resp.text[:500])
        resp.raise_for_status()
        return resp.json()

    def _publish_fixed_id(self, record: dict[str, Any]) -> dict[str, Any]:
        """POST a record whose intelligence_id is fixed per session (regime, catalysts).

        The idempotency read uses exclude_expired, so once the session's record has
        expired (4h) a re-run misses it and its POST with the same id conflicts (409).
        On 409 the record is re-published under ``<id>-r<unix_ts>``, superseding the
        existing (expired) record when it is in the same (strategy, environment, skill)
        scope — the same pattern as the event-calendar / premarket-scan refresh.
        """
        try:
            return self._post("/v1/intelligence", record)
        except httpx.HTTPStatusError as exc:
            if exc.response is None or exc.response.status_code != 409:
                raise
        base_id = record["intelligence_id"]
        supersedes = record.get("supersedes_id")
        try:
            prev = None if supersedes else self._get(f"/v1/intelligence/{base_id}")
        except Exception:
            prev = None
        # An explicit supersedes_id (the latest visible record, e.g. a non-COMPLETE regime
        # being retried) wins; otherwise link to the conflicting fixed-id record.
        if isinstance(prev, dict):
            pctx, rctx = prev.get("context") or {}, record.get("context") or {}
            if (
                prev.get("skill_name") == record.get("skill_name")
                and pctx.get("strategy_id") == rctx.get("strategy_id")
                and pctx.get("environment") == rctx.get("environment")
            ):
                supersedes = base_id
        fresh = {**record, "intelligence_id": f"{base_id}-r{int(_now_utc().timestamp())}", "supersedes_id": supersedes}
        logger.info(
            "pipeline: %s exists with different content (expired) — publishing %s superseding %s",
            base_id,
            fresh["intelligence_id"],
            supersedes,
        )
        return self._post("/v1/intelligence", fresh)

    # ── Market regime ──────────────────────────────────────────────────────────

    def run_market_regime(self) -> dict[str, Any]:
        """Deterministic market regime assessment from Yahoo Finance data."""
        logger.info("pipeline: running market-regime session=%s", self._session_date)
        now = _now_utc()

        # Idempotency check — the regime is market-wide (strategy_id __market__), so
        # any strategy's run finds the shared record instead of 409-ing on its id.
        existing = self._get(
            "/v1/intelligence",
            params={
                "typed_output_type": "MarketRegimeAssessment",
                "strategy_id": MARKET_WIDE_STRATEGY_ID,
                "session_date": self._session_date,
                "exclude_expired": "true",
                "exclude_fixtures": "true",
                "limit": "1",
            },
        )
        from alt_agi.adapters.tradingview_screener import current_session_phase  # noqa: PLC0415

        phase = current_session_phase(now)
        # Regime is public market data: one record per session, shared by every
        # account environment (the premarket run has no account context at all).
        record_ctx = {
            **self._ctx,
            "environment": "public",
            "source_type": SourceType.PUBLIC_OBSERVATION.value,
            "strategy_id": MARKET_WIDE_STRATEGY_ID,
            "account_ref": "",
            "config_digest": "",
        }
        regime_supersedes_id: str | None = None
        prev: dict[str, Any] | None = None
        prev_phase: str | None = None
        if existing.get("items"):
            prev = existing["items"][0]
            prev_phase = (prev.get("metrics") or {}).get("regime_phase", "regular")
            prev_complete = prev.get("status") == "COMPLETE"
            if prev_complete and not (prev_phase == "premarket" and phase == "regular"):
                logger.info("pipeline: market-regime already exists session=%s", self._session_date)
                return {"created": False, "existing": prev}
            # Premarket record → refresh at the open with the opening gap; a record that
            # is not COMPLETE (provider outage) is retried and superseded once data returns.
            if (prev.get("context") or {}).get("environment") == record_ctx["environment"]:
                regime_supersedes_id = prev.get("intelligence_id")

        # Every daily-bar feature (returns, realized vol, SMA50/200, ADX, EMA20 and the
        # previous close for the opening gap) is a PRIOR-SESSION feature: bars dated on
        # or after the session date are excluded at the source (`before=`), so a run
        # after the open — when yfinance carries today's partial bar — or a re-run for
        # a past session never mixes the session's own prices into "previous" values.
        # Only the opening gap / intraday structure use today's prices, and they come
        # from the 1-minute session bars below, explicitly.
        regime_inputs = self._get("/v1/market-data/regime-inputs", params={"days": "10", "before": self._session_date})
        # Daily SPY bars for trend strength (ADX) and short-term trend (EMA20)
        try:
            daily = self._get(
                "/v1/market-data/daily", params={"symbols": "SPY", "days": "60", "before": self._session_date}
            )
            spy_d = (daily.get("symbols") or {}).get("SPY") or {}
            highs, lows, closes = _prior_bars(spy_d, self._session_date)
            if len(closes) >= 28:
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
        spy_available = regime_inputs.get("spy_available", False)
        limitations = list(regime_inputs.get("limitations", []))

        analytics: dict[str, Any] = {}
        if spy_available:
            payload: dict[str, Any] = {}
            spy_returns = regime_inputs.get("spy_returns", [])
            qqq_returns = regime_inputs.get("qqq_returns", [])
            if spy_returns:
                payload["spy_returns"] = spy_returns
            if qqq_returns:
                payload["qqq_returns"] = qqq_returns
            # Today's SPY session so far (1-minute bars, regular hours): supplies the
            # opening-gap direction vote and the intraday structure. Before the open
            # there are no bars for today and those signals are simply omitted.
            try:
                intraday = self._get(
                    "/v1/market-data/intraday",
                    params={"symbol": "SPY", "interval": "1m", "days": "1"},
                )
                today_bars = [b for b in intraday.get("bars", []) if str(b.get("t", ""))[:10] == self._session_date]
            except Exception as exc:
                today_bars = []
                limitations.append(f"SPY intraday bars unavailable: {type(exc).__name__}")
            prev_close = _prior_close(regime_inputs, self._session_date)
            if today_bars and not prev_close:
                limitations.append(f"OPENING_GAP_UNAVAILABLE: no confirmed close dated before {self._session_date}")
            if today_bars and prev_close:
                payload["prev_close"] = prev_close
                payload["or_open"] = today_bars[0]["o"]
                payload["bar_opens"] = [b["o"] for b in today_bars]
                payload["bar_closes"] = [b["c"] for b in today_bars]
            analytics = self._post("/v1/analytics/market", payload)
        else:
            limitations.append("SPY data unavailable — Yahoo Finance not reachable")

        direction, structure, volatility = _classify_regime(analytics, regime_inputs)
        status = "COMPLETE" if spy_available else "INSUFFICIENT_DATA"
        evidence_id = f"ev-regime-yahoo-{self._session_date}"
        as_of = _isoformat(now)
        valid_until = _isoformat(now + timedelta(hours=4))

        vix_close_val = regime_inputs.get("vix_latest_close")
        rv_ann_val = analytics.get("spy_realized_vol_annualized")
        tail_scenarios_list = _tail_scenarios(vix_close_val, rv_ann_val)

        record = {
            "intelligence_id": _intel_id(
                "market-regime",
                self._session_date,
                "" if phase == "premarket" else "open",
            ),
            "supersedes_id": regime_supersedes_id,
            "producer_run_id": f"pipeline-runner-{self._session_date}",
            "skill_name": "market-regime",
            "skill_version": "2.0.0",
            "model_id": "deterministic",
            "context": record_ctx,
            "input_snapshot_ids": [],
            "as_of": as_of,
            "valid_until": valid_until,
            "status": status,
            "evidence": [
                {
                    "evidence_id": evidence_id,
                    "source": "yahoo-finance-adapter",
                    "source_reference": "/v1/market-data/regime-inputs",
                    "observed_at": as_of,
                    "available_at": as_of,
                    "description": (
                        f"Yahoo Finance SPY+QQQ daily bars (confirmed closes through "
                        f"{regime_inputs.get('spy_latest_date', 'unknown')}). "
                        f"source_type=PUBLIC_OBSERVATION."
                    ),
                    "content_digest": hashlib.sha256(json.dumps(analytics, sort_keys=True).encode()).hexdigest()[:16],
                }
            ],
            "findings": [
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
                        f"{regime_inputs.get('spy_adx_14', 'n/a')}, inference: TRENDING if ADX>20)"
                    ),
                    "evidence_ids": [evidence_id],
                },
                {
                    "finding": (
                        f"volatility={volatility} (observation: SPY 10-day realized vol "
                        f"{rv_ann_val if rv_ann_val is not None else 'n/a'}, VIX "
                        f"{vix_close_val if vix_close_val is not None else 'n/a'}; inference: "
                        f"LOW<0.12, NORMAL 0.12-0.25, HIGH>0.25, and VIX>25 raises LOW/NORMAL "
                        f"to HIGH — rule applied: {_volatility_rule(rv_ann_val, vix_close_val, volatility)})"
                    ),
                    "evidence_ids": [evidence_id],
                },
            ],
            "metrics": {
                **analytics,
                "regime_phase": phase,
                "spy_adx_14": regime_inputs.get("spy_adx_14"),
                "spy_above_ema_20": regime_inputs.get("spy_above_ema_20"),
                "spy_above_sma_50": regime_inputs.get("spy_above_sma_50"),
                "spy_above_sma_200": regime_inputs.get("spy_above_sma_200"),
            },
            "typed_output": {
                "direction": direction,
                "structure": structure,
                "volatility": volatility,
                "methodology_id": "market-regime-deterministic-v1",
                "methodology_version": "1.0.0",
                "observation_window_days": 10,
                "quantitative_features": analytics,
                "evidence_ids": [evidence_id],
                "tail_scenarios": tail_scenarios_list,
                "orb_implications": "",  # populated by agent tier when AGENT_URL is configured
            },
            "typed_output_type": "MarketRegimeAssessment",
            "summary": (
                f"Deterministic market regime: {direction} {structure} with {volatility} volatility. "
                f"SPY data: {'available' if spy_available else 'UNAVAILABLE'}. "
                f"Window: 10 confirmed daily closes through "
                f"{regime_inputs.get('spy_latest_date', 'unknown')}. "
                f"Tail scenarios: {len(tail_scenarios_list)}. "
                f"These are observations; whether regime persists into today's session is an inference."
            ),
            "limitations": limitations
            + [
                "DETERMINISTIC: math-only (no qualitative synthesis); this record is the "
                "decision of record — agent-tier reviews are advisory and never supersede it",
                "WINDOW: 10-day realized vol; intraday conditions may differ from daily regime",
                _regime_timing_note(now, self._session_date, "opening_gap" in analytics),
            ],
        }

        if prev is not None and prev.get("status") != "COMPLETE" and status != "COMPLETE" and prev_phase == phase:
            # Still no data in the same phase: keep the existing record rather than
            # stacking identical INSUFFICIENT_DATA records on every retry.
            logger.info(
                "pipeline: market-regime still %s session=%s — keeping %s",
                status,
                self._session_date,
                prev.get("intelligence_id"),
            )
            return {"created": False, "existing": prev, "status": status}
        if regime_supersedes_id and record["intelligence_id"] == regime_supersedes_id:
            # Retrying a non-COMPLETE record of the same phase: same fixed id, so revise it
            # under <id>-r<ts> (a record cannot supersede itself).
            record["intelligence_id"] = f"{regime_supersedes_id}-r{int(now.timestamp())}"
        result = self._publish_fixed_id(record)
        logger.info(
            "pipeline: market-regime published session=%s created=%s",
            self._session_date,
            result.get("created"),
        )
        return self._stored(result, record)

    # ── Catalyst research ──────────────────────────────────────────────────────

    def run_catalyst_research(self, symbols: list[str]) -> dict[str, Any]:
        """Deterministic catalyst research using SEC EDGAR filings.

        8-K Item 2.02 filed 0–3 days before the session → CONFIRMED EARNINGS (post-earnings gap).
        Earnings scheduled today/next session and not yet released → CONFLICTING.
        8-K with unknown items within 3 days → CONFLICTING (cautious fallback).
        No LLM — classifies purely from filing items, calendar and recency.
        """
        logger.info(
            "pipeline: running catalyst-research symbols=%s session=%s",
            symbols,
            self._session_date,
        )
        now = _now_utc()

        existing = self._get(
            "/v1/intelligence",
            params={
                "typed_output_type": "CatalystAssessment",
                "strategy_id": self._ctx["strategy_id"],
                "session_date": self._session_date,
                "exclude_expired": "true",
                "limit": "1",
            },
        )
        catalyst_supersedes_id: str | None = None
        if existing.get("items"):
            prev = existing["items"][0]
            covered = {c.get("symbol") for c in (prev.get("typed_output") or {}).get("catalysts", [])}
            if set(symbols) <= covered:
                logger.info("pipeline: catalyst-research already exists session=%s", self._session_date)
                return {"created": False, "existing": prev}
            # A later candidate snapshot added symbols — research the new set and
            # supersede, instead of serving the first snapshot's symbols all day.
            if self._supersedable(prev, "catalyst-research"):
                catalyst_supersedes_id = prev.get("intelligence_id")
            logger.info(
                "pipeline: catalyst-research re-running for %d uncovered symbols session=%s",
                len(set(symbols) - covered),
                self._session_date,
            )

        # Fetch filings for all symbols in parallel
        symbol_data: dict[str, dict[str, Any]] = {}
        with ThreadPoolExecutor(max_workers=min(len(symbols), 5)) as executor:
            futures = {
                executor.submit(
                    self._get,
                    "/v1/market-data/sec-filings",
                    {"symbol": sym, "forms": "8-K,10-Q", "max_results": "5"},
                ): sym
                for sym in symbols
            }
            for future in as_completed(futures):
                sym = futures[future]
                try:
                    symbol_data[sym] = future.result()
                except Exception as exc:
                    logger.debug("pipeline: SEC EDGAR fetch failed symbol=%s: %s", sym, exc)
                    from alt_agi.adapters.data_errors import error_from_exception  # noqa: PLC0415

                    symbol_data[sym] = {
                        "available": False,
                        "filings": [],
                        "limitations": [str(exc)],
                        "data_errors": [error_from_exception("sec-edgar", exc, absence="filings", symbol=sym)],
                    }

        session_dt = datetime.strptime(self._session_date, _SESSION_DATE_FMT).replace(tzinfo=UTC)
        evidence: list[dict] = []
        catalysts: list[dict] = []
        limitations: list[str] = []

        # Fetch news from Marketaux (optional — no-op if MARKETAUX_API_TOKEN not set)
        from alt_agi.adapters.marketaux import MarketauxAdapter

        news_adapter = MarketauxAdapter()
        published_after_dt = session_dt - timedelta(hours=24)
        news_result = news_adapter.news_for_symbols_sync(symbols, max_articles=20, published_after=published_after_dt)
        news_available = news_result.get("available", False)
        if not news_available and news_result.get("limitations"):
            limitations.extend(news_result["limitations"])
        # A news provider that failed (timeout / rate limit / bad payload) cannot tell us
        # "there was no news" — only a deliberately unconfigured provider is "not assessed".
        from alt_agi.adapters.data_errors import is_unavailable  # noqa: PLC0415

        news_errors = list(news_result.get("data_errors") or [])
        news_failed = is_unavailable(news_result) and not (
            news_errors and all(e.get("reason") == "not_configured" for e in news_errors)
        )

        # Build per-symbol news lookup: symbol → list of articles
        sym_set = set(symbols)
        news_by_symbol: dict[str, list[dict]] = {}
        for article in news_result.get("articles", []):
            for art_sym in article.get("symbols", []):
                if art_sym in sym_set:
                    news_by_symbol.setdefault(art_sym, []).append(article)

        extractor_inputs: dict[str, tuple[list[dict], list[dict]]] = {}
        none_found_single_leg: list[str] = []
        for sym in symbols:
            data = symbol_data.get(sym, {})
            filings = data.get("filings", [])
            edgar_available = data.get("available", False)
            # data_errors = the EDGAR request failed; available=False alone = no CIK (an answer)
            edgar_failed = bool(data.get("data_errors"))
            for err in data.get("data_errors") or []:
                limitations.append(f"{sym}: {err.get('message')}")
            sym_articles = news_by_symbol.get(sym, [])
            extractor_inputs[sym] = (filings, sym_articles)

            if not edgar_available and not sym_articles:
                limitations.append(
                    f"{sym}: SEC EDGAR unavailable and no news — {data.get('limitations', ['unknown error'])}"
                )
                catalysts.append(_catalyst_item(sym, "UNKNOWN", None, [], "No data sources available"))
                continue

            # 8-Ks filed 0–3 days before the session (never after — look-ahead).
            recent_8ks = [
                f
                for f in filings
                if f.get("form") == "8-K" and (age := _filing_age_days(f, session_dt)) is not None and 0 <= age <= 3
            ]
            # Item 2.02 accepted between the prior close and today's open = earnings
            # released for THIS session's gap — the strongest positive ORB catalyst.
            # Older 2.02s (day 2-3 after earnings) do not explain today's gap.
            post_earnings_filings = [
                f for f in recent_8ks if _is_earnings_8k(f) is True and _is_fresh_for_session(f, self._session_date)
            ]
            # Note: upcoming earnings (after today's close or later) are deliberately not
            # penalised — the strategy is flat 15 minutes before the close.

            # Filings in the last FILING_WINDOW_SESSIONS NYSE trading days (0 = filed on
            # the session date itself) — the window the record's text states.
            recent_filings = [
                f
                for f in filings
                if (age := _filing_age_sessions(f, self._session_date)) is not None
                and 0 <= age <= FILING_WINDOW_SESSIONS
            ]

            # Classify catalyst type using both EDGAR filings and news articles.
            # Returns (type, confidence): confidence=1.0 for keyword fallback,
            # Nemotron probability when Decision model is configured and meets threshold.
            catalyst_type, catalyst_confidence = _classify_catalyst_type(
                filings,
                sym_articles,
                session_dt,
                symbol=sym,
                nemotron=self._nemotron,
                confidence_threshold=self._nemotron_threshold,
            )

            ev_id = f"ev-edgar-{sym.lower()}-{self._session_date}"
            as_of = _isoformat(now)
            for f in recent_filings[:3]:
                accession = f.get("accession_no", "unknown")
                evidence.append(
                    {
                        "evidence_id": f"{ev_id}-{accession[-8:]}",
                        "source": "SEC_EDGAR",
                        "source_reference": f"accession:{accession}",
                        "observed_at": as_of,
                        "available_at": as_of,
                        "description": f"{sym} {f.get('form', '?')} filed {f.get('filed_at', 'unknown')}",
                    }
                )

            if post_earnings_filings:
                pf = post_earnings_filings[0]
                pe_ev_ids = [f"{ev_id}-{f.get('accession_no', 'unknown')[-8:]}" for f in post_earnings_filings]
                catalysts.append(
                    _catalyst_item(
                        sym,
                        "CONFIRMED",
                        "EARNINGS",
                        pe_ev_ids,
                        f"8-K Item 2.02 (results of operations) filed {pf.get('filed_at')} "
                        f"(accession {pf.get('accession_no')}) — earnings released before the session. "
                        f"Observation: post-earnings gap setup. catalyst_type=EARNINGS_SURPRISE.",
                        catalyst_type="EARNINGS_SURPRISE",
                        catalyst_confidence=1.0,
                    )
                )
            elif catalyst_type in NEGATIVE_CATALYST_TYPES:
                neg_ev_ids = [f"{ev_id}-{f.get('accession_no', 'unknown')[-8:]}" for f in recent_filings[:2]]
                desc = (
                    "dilutive equity offering (8-K Item 3.02 or offering news)"
                    if catalyst_type == "OFFERING"
                    else "bearish news (downgrade/miss/guidance cut/regulatory or legal setback)"
                )
                catalysts.append(
                    _catalyst_item(
                        sym,
                        "CONFLICTING",
                        catalyst_type,
                        neg_ev_ids,
                        f"catalyst_type={catalyst_type}: {desc}. Inference: gap-ups on this news "
                        f"tend to be capped or fade — negative for a long-only ORB entry.",
                        catalyst_type=catalyst_type,
                        catalyst_confidence=catalyst_confidence,
                    )
                )
            elif catalyst_type in (
                "EARNINGS_SURPRISE",
                "ANALYST_ACTION",
                "REGULATORY_EVENT",
                "NEWS_ONLY",
                "FILING_ONLY",
                "SECTOR_CATALYST",
            ):
                desc_parts = [f"catalyst_type={catalyst_type}"]
                if catalyst_confidence < 1.0:
                    desc_parts.append(f"nemotron_confidence={catalyst_confidence:.3f}")
                if recent_filings:
                    rf = recent_filings[0]
                    desc_parts.append(
                        f"SEC {rf.get('form')} filed {rf.get('filed_at')} (accession {rf.get('accession_no')})"
                    )
                if sym_articles:
                    desc_parts.append(f"{len(sym_articles)} news article(s) in past 24h")
                ev_ids = [f"{ev_id}-{f.get('accession_no', 'unknown')[-8:]}" for f in recent_filings[:2]]
                catalysts.append(
                    _catalyst_item(
                        sym,
                        "CONFIRMED",
                        catalyst_type,
                        ev_ids,
                        ". ".join(desc_parts) + ". Observation: catalyst detected. Inference: material event possible.",
                        catalyst_type=catalyst_type,
                        catalyst_confidence=catalyst_confidence,
                    )
                )
            elif edgar_failed or news_failed:
                # Nothing found, but a source failed: absence cannot be concluded.
                failed = [name for name, bad in (("SEC EDGAR", edgar_failed), ("news", news_failed)) if bad]
                catalysts.append(
                    _catalyst_item(
                        sym,
                        "UNKNOWN",
                        None,
                        [],
                        f"No catalyst found in the sources that answered; {' and '.join(failed)} "
                        "unavailable — a data gap, not evidence that there was no catalyst",
                    )
                )
            else:
                # Absence is only as certain as the legs that were actually searched: with
                # the news leg not assessed (provider not configured) a NONE_FOUND rests on
                # SEC EDGAR alone, so its confidence is capped.
                news_note = "" if news_available else " (news provider not configured — news not assessed)"
                if not news_available:
                    none_found_single_leg.append(sym)
                catalysts.append(
                    _catalyst_item(
                        sym,
                        "NONE_FOUND",
                        None,
                        [],
                        f"No SEC filings in past {FILING_WINDOW_SESSIONS} trading days and no "
                        f"confirming news" + news_note,
                        catalyst_type="NONE",
                        catalyst_confidence=1.0 if news_available else SINGLE_LEG_NONE_CONFIDENCE,
                    )
                )

        if none_found_single_leg:
            limitations.append(
                f"NEWS_NOT_ASSESSED: NONE_FOUND for {', '.join(sorted(none_found_single_leg))} rests "
                f"on SEC EDGAR only (no news provider) — catalyst_confidence capped at "
                f"{SINGLE_LEG_NONE_CONFIDENCE}"
            )

        symbols_digest = hashlib.sha256(",".join(sorted(symbols)).encode()).hexdigest()[:12]
        intel_id = _intel_id(
            "catalyst-research", self._session_date, f"{_strategy_tag(self._ctx.get('strategy_id'))}-{symbols_digest}"
        )
        as_of = _isoformat(now)
        valid_until = _isoformat(now + timedelta(hours=4))

        extractor_summary = self._annotate_with_extractor(catalysts, extractor_inputs, now, intel_id)
        limitations.extend(extractor_summary.get("limitations", []))

        n_confirmed = sum(1 for c in catalysts if c["status"] == "CONFIRMED")
        n_conflicting = sum(1 for c in catalysts if c["status"] == "CONFLICTING")
        n_none = sum(1 for c in catalysts if c["status"] == "NONE_FOUND")

        record = {
            "intelligence_id": intel_id,
            "supersedes_id": catalyst_supersedes_id,
            "producer_run_id": f"pipeline-runner-{self._session_date}",
            "skill_name": "catalyst-research",
            "skill_version": "1.0.0",
            "model_id": ("nemotron-assisted" if (self._nemotron and self._nemotron.available()) else "deterministic"),
            "context": self._ctx,
            "input_snapshot_ids": [],
            "as_of": as_of,
            "valid_until": valid_until,
            "status": ("COMPLETE" if any(c["status"] != "UNKNOWN" for c in catalysts) else "INSUFFICIENT_DATA"),
            "evidence": evidence,
            "findings": [
                {
                    "finding": (f"{sym}: {next((c['status'] for c in catalysts if c['symbol'] == sym), 'UNKNOWN')}"),
                    "evidence_ids": [],
                }
                for sym in symbols
            ],
            "metrics": {
                "symbols_researched": len(symbols),
                "confirmed": n_confirmed,
                "conflicting": n_conflicting,
                "none_found": n_none,
                **(
                    {
                        "llm_shadow_annotated": extractor_summary["annotated"],
                        "llm_shadow_runs": extractor_summary["runs"],
                    }
                    if self._extractor is not None
                    else {}
                ),
            },
            "typed_output": {"catalysts": catalysts},
            "typed_output_type": "CatalystAssessment",
            "summary": (
                f"Deterministic catalyst research for {len(symbols)} symbols. "
                f"CONFIRMED: {n_confirmed}, "
                f"CONFLICTING (earnings proximity): {n_conflicting}, "
                f"NONE_FOUND: {n_none}. "
                f"Source: SEC EDGAR 8-K/10-Q (past {FILING_WINDOW_SESSIONS} trading days). "
                f"Keyword classification (deterministic; agent-tier reviews are advisory only)."
            ),
            "limitations": limitations
            + [
                "DETERMINISTIC: SEC EDGAR + Marketaux news (if configured) — no LLM analysis of content",
                "EARNINGS_PROXIMITY: 4-calendar-day window is conservative; actual earnings date may differ",
                (
                    "NEMOTRON_DECISION: catalyst_type classified by Nemotron 3.5 Decision; "
                    "confidence scores in catalyst_confidence field"
                )
                if (self._nemotron and self._nemotron.available())
                else (
                    "KEYWORD_MATCH: catalyst_type classification uses keyword matching, not semantic NLP; "
                    "set ALT_AGI_PIPELINE_NEMOTRON_URL for Decision model classification"
                ),
                "NEWS_OPTIONAL: Marketaux news requires ALT_AGI_MARKETAUX_API_TOKEN; absent → EDGAR only",
            ],
        }

        result = self._publish_fixed_id(record)
        logger.info(
            "pipeline: catalyst-research published session=%s created=%s",
            self._session_date,
            result.get("created"),
        )
        return self._stored(result, record)

    def _annotate_with_extractor(
        self,
        catalysts: list[dict[str, Any]],
        inputs: dict[str, tuple[list[dict], list[dict]]],
        as_of: datetime,
        intel_id: str,
    ) -> dict[str, Any]:
        """Shadow LLM labels on catalyst items (adds llm_* keys only; fail open).

        Never alters status/catalyst_type/catalyst_confidence, which drive the
        deterministic ranking boost. Bounded by EXTRACTOR_BUDGET_SECONDS and the
        pipeline circuit-breaker deadline.
        """
        if self._extractor is None:
            return {}
        from alt_agi.config import settings as _settings  # noqa: PLC0415
        from alt_agi.extractors.pipeline_hook import annotate_catalysts  # noqa: PLC0415

        budget = _settings.EXTRACTOR_BUDGET_SECONDS
        if self._deadline is not None:
            # Leave headroom to publish the deterministic record before the breaker trips.
            budget = min(budget, max(0.0, self._deadline - time.monotonic() - 5.0))
        try:
            return annotate_catalysts(
                self._extractor,
                catalysts,
                inputs,
                as_of,
                intel_id,
                task_names=[t.strip() for t in _settings.EXTRACTOR_PIPELINE_TASKS.split(",") if t.strip()],
                budget_seconds=budget,
                max_concurrency=_settings.EXTRACTOR_MAX_CONCURRENCY,
            )
        except Exception as exc:
            logger.warning("pipeline: extractor annotation failed (deterministic unaffected): %s", exc)
            return {
                "limitations": [f"LLM_EXTRACTOR_ERROR: {type(exc).__name__} — shadow labels omitted"],
                "annotated": 0,
                "runs": 0,
            }

    # ── Opportunity ranking ────────────────────────────────────────────────────

    def run_opportunity_ranking(
        self,
        candidates_snapshot: dict[str, Any],
        regime_record: dict[str, Any] | None,
        catalyst_record: dict[str, Any] | None,
        upstream_errors: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Opportunity ranking with full off-market signal integration.

        ``upstream_errors`` ({"market_regime": msg, "catalyst_research": msg}) names the
        upstream skills that failed in this run. A missing/failed regime or catalyst
        input is recorded as a REGIME_UNAVAILABLE / CATALYST_UNAVAILABLE limitation and
        in ``metrics.degraded_inputs`` — the ranking never reads as catalyst-aware when
        catalyst research did not produce a record.

        Signals used (in addition to OR-time features):
        - gap_quality: pre-market gap size [0-8%] with regime adjustment
        - premarket_vol: pre-market volume as % ADV from TradingView PremktScanResult
        - catalyst_gap_term: catalyst boost × tanh(gap/5) — penalizes catalyst without gap
        - ah_confirmation: binary — prior-day AH move >1% same direction as gap
        - spy_gap_match: SPY pre-market direction alignment bonus/penalty

        All new signals default to 0 (neutral) when data is unavailable.
        Fail-open: missing signals never cause hard exclusions.
        """
        logger.info("pipeline: running opportunity-ranking session=%s", self._session_date)
        now = _now_utc()

        snap_id = candidates_snapshot["snapshot_id"]
        content_digest = candidates_snapshot.get("content_digest", "")

        # Idempotency: one ranking per CANDIDATES snapshot. Expired rankings count too
        # (they expire at 16:30 ET; a later re-run must not re-rank the same snapshot),
        # and the environment is required — CandidateRanking is PAPER_ACTUAL/LIVE_ACTUAL
        # and the list endpoint fails closed to PUBLIC_OBSERVATION without it.
        params = {
            "typed_output_type": "CandidateRanking",
            "strategy_id": self._ctx["strategy_id"],
            "session_date": self._session_date,
            "exclude_expired": "false",
            "limit": "200",
        }
        if self._ctx.get("environment"):
            params["environment"] = self._ctx["environment"]
        existing = self._get("/v1/intelligence", params=params)
        if len(existing.get("items", [])) >= 200:
            logger.warning(
                "pipeline: ranking dedupe lookup returned 200 records for session=%s — list may be truncated",
                self._session_date,
            )
        for rec in existing.get("items", []):
            if self._ranking_matches(rec, snap_id, content_digest):
                logger.info(
                    "pipeline: v2 ranking already exists for snap=%s digest=%s", snap_id[:12], content_digest[:12]
                )
                return {
                    "created": False,
                    "existing": rec,
                    "degraded_inputs": list((rec.get("metrics") or {}).get("degraded_inputs") or []),
                }

        # Extract candidates
        payload = candidates_snapshot.get("payload", {})
        raw_candidates = payload.get("candidates", [])
        if not raw_candidates:
            logger.warning("pipeline: no candidates in snapshot %s", snap_id)
            return {"created": False, "reason": "no_candidates"}

        # ── Regime features ───────────────────────────────────────────────────────
        regime_direction = "NEUTRAL"
        regime_structure = "UNKNOWN"
        regime_volatility = "NORMAL"
        if regime_record:
            rto = regime_record.get("typed_output") or {}
            if isinstance(rto, str):
                try:
                    rto = json.loads(rto)
                except Exception:
                    rto = {}
            regime_direction = rto.get("direction", "NEUTRAL")
            regime_structure = rto.get("structure", "UNKNOWN")
            regime_volatility = rto.get("volatility", "NORMAL")

        degraded_limitations = _degraded_input_limitations(
            regime_record,
            catalyst_record,
            upstream_errors or {},
        )
        degraded_inputs = [lim.split(":", 1)[0] for lim in degraded_limitations]
        if degraded_inputs:
            logger.warning(
                "pipeline: opportunity-ranking with degraded inputs %s session=%s", degraded_inputs, self._session_date
            )

        # ── Pre-market gap lookup from PremktScanResult ───────────────────────────
        # Fetched once per session (idempotent). Gap data stored at 08:00-09:28 ET.
        premarket_lookup: dict[str, dict] = {}
        try:
            pm_resp = self._get(
                "/v1/intelligence",
                params={
                    "typed_output_type": "PremktScanResult",
                    "strategy_id": self._ctx.get("strategy_id", ""),
                    "session_date": self._session_date,
                    "exclude_expired": "true",
                    "limit": "1",
                },
            )
            for pm_item in pm_resp.get("items", []):
                if pm_item.get("status") in ("COMPLETE", "PARTIAL"):
                    pm_typed = pm_item.get("typed_output") or {}
                    if isinstance(pm_typed, str):
                        try:
                            pm_typed = json.loads(pm_typed)
                        except Exception:
                            pm_typed = {}
                    for pm_cand in pm_typed.get("candidates", []):
                        sym = pm_cand.get("symbol")
                        if sym:
                            premarket_lookup[sym] = pm_cand
            logger.info(
                "pipeline: premarket lookup loaded symbols=%d session=%s",
                len(premarket_lookup),
                self._session_date,
            )
        except Exception as exc:
            logger.warning("pipeline: could not load PremktScanResult: %s", exc)

        # ── SPY pre-market gap direction ──────────────────────────────────────────
        from alt_agi.adapters.yahoo_finance import _fetch_spy_premarket_gap_sync  # noqa: PLC0415

        spy_gap = _fetch_spy_premarket_gap_sync()
        spy_direction = spy_gap.get("direction", "flat")
        logger.debug(
            "pipeline: spy_gap direction=%s gap_pct=%.2f",
            spy_direction,
            spy_gap.get("gap_pct", 0),
        )

        # ── After-hours data for all candidate symbols ────────────────────────────
        all_symbols = [c.get("symbol") for c in raw_candidates if c.get("symbol")]
        ah_data: dict[str, dict] = {}
        if all_symbols:
            try:
                from alt_agi.adapters.yahoo_finance import fetch_ah_data_batch_sync  # noqa: PLC0415

                ah_data = fetch_ah_data_batch_sync(all_symbols, self._session_date)
                ah_available = sum(1 for v in ah_data.values() if v.get("available"))
                logger.info(
                    "pipeline: AH data symbols=%d available=%d",
                    len(all_symbols),
                    ah_available,
                )
            except Exception as exc:
                logger.warning("pipeline: AH data fetch failed (non-critical): %s", exc)

        # ── Catalyst boosts and types ─────────────────────────────────────────────
        catalyst_boosts: dict[str, float] = {}
        catalyst_types: dict[str, str] = {}
        catalyst_evidence_ids: dict[str, list[str]] = {}
        if catalyst_record:
            cat_typed = catalyst_record.get("typed_output") or {}
            if isinstance(cat_typed, str):
                try:
                    cat_typed = json.loads(cat_typed)
                except Exception:
                    cat_typed = {}
            for item in cat_typed.get("catalysts", []):
                sym = item.get("symbol", "")
                status = item.get("status", "NONE_FOUND")
                ctype = item.get("catalyst_type", "NONE")
                # catalyst_confidence=1.0 for keyword-classified items (backward compatible);
                # Nemotron-classified items carry the actual probability. Multiply base boost
                # so a 0.61-confidence EARNINGS_SURPRISE earns proportionally less than 0.998.
                confidence = float(item.get("catalyst_confidence", 1.0))
                catalyst_types[sym] = ctype
                if status == "CONFIRMED":
                    catalyst_boosts[sym] = CATALYST_BOOST_BY_TYPE.get(ctype, 0.10) * confidence
                    catalyst_evidence_ids[sym] = item.get("evidence_ids", [])
                elif status == "UNVERIFIED":
                    catalyst_boosts[sym] = 0.05 * confidence
                    catalyst_evidence_ids[sym] = item.get("evidence_ids", [])
                elif status == "CONFLICTING":
                    # Negative catalyst (offering / bearish news): type-specific penalty
                    catalyst_boosts[sym] = CATALYST_BOOST_BY_TYPE.get(ctype, -0.10) * confidence

        # ── Enrich candidates with all off-market signals ─────────────────────────
        enriched = []
        for c in raw_candidates:
            if not c.get("static_eligible", True):
                continue
            sym = c.get("symbol", "")
            pm = premarket_lookup.get(sym, {})
            ah = ah_data.get(sym, {})

            gap_pct: float | None = pm.get("gap_pct")
            avg_vol: float | None = pm.get("avg_volume_10d")
            pm_vol: float | None = pm.get("premarket_volume")
            catalyst_boost = catalyst_boosts.get(sym, 0.0)
            catalyst_type = catalyst_types.get(sym, "NONE")
            ah_move: float | None = ah.get("ah_move_pct") if ah.get("available") else None

            enriched.append(
                {
                    **c,
                    # Legacy field — kept for backward compat with existing skill consumers
                    "catalyst_boost": catalyst_boost,
                    # Off-market signals — all pre-computed to [0,1] or small offsets
                    "gap_quality": _gap_quality_score(gap_pct, regime_volatility, regime_direction, regime_structure),
                    "premarket_vol": _premarket_vol_score(pm_vol, avg_vol),
                    "catalyst_gap_term": _catalyst_gap_term(catalyst_boost, gap_pct),
                    "ah_confirmation": _ah_confirmation_score(ah_move, gap_pct),
                    "spy_gap_match": _spy_gap_match_score(spy_direction, gap_pct, catalyst_type),
                    # Pass-through audit fields (not scored — no extractor reads these)
                    "_gap_pct": gap_pct,
                    "_ah_move_pct": ah_move,
                    "_spy_direction": spy_direction,
                    "_catalyst_type": catalyst_type,
                }
            )

        if not enriched:
            logger.warning("pipeline: no eligible candidates after filtering snap=%s", snap_id)
            return {"created": False, "reason": "no_eligible_candidates"}

        # ── Ranking ───────────────────────────────────────────────────────────────
        ranking_resp = self._post(
            "/v1/analytics/ranking",
            {
                "candidates": enriched,
                "weights": {
                    # RVOL is the primary ORB selection feature (Zarattini et al., SSRN 4729284).
                    # No inverted-ATR term: stops are ATR-scaled, so preferring low ATR%
                    # buys no risk benefit and just selects quiet names.
                    "relative_volume": "2.0",
                    "premarket_vol": "0.5",  # premarket volume / ADV — pre-open RVOL proxy
                    "dollar_or_volume": "0.5",  # liquidity, price-normalized
                    "gap_quality": "0.3",  # bigger gaps fade more often — floor, not driver
                    "catalyst_gap_term": "0.2",
                    "ah_confirmation": "0.15",
                    "spy_gap_match": "0.10",
                },
                "normalization": "percentile",
            },
        )

        raw_rankings = ranking_resp.get("rankings", [])
        n_ranked = len(raw_rankings)
        # Assign tier so the intelligence record is self-contained for the dashboard.
        # Gate threshold: top 50% by contextual_rank = approved, bottom 50% = doubtful.
        # Matches the ALT_AGI_GATE_THRESHOLD=0.50 default in alt-backend's
        # IntelligenceConsumer — both sides must use the same fraction.
        _gate_threshold = 0.50

        # Build a lookup from enriched candidates for ATR and OR data.
        enriched_lookup = {c["symbol"]: c for c in enriched}

        rankings = []
        for r in raw_rankings:
            sym = r.get("symbol", "")
            ec = enriched_lookup.get(sym, {})
            atr_val = float(ec.get("atr") or 0) or None
            or_open_val = float(ec.get("or_open") or 0) or None
            or_low_val = float(ec.get("or_low") or 0) or None
            cat_boost = float(ec.get("catalyst_boost") or 0)

            rankings.append(
                {
                    "symbol": sym,
                    "baseline_rank": r.get("baseline_rank", 0),
                    "contextual_rank": r.get("contextual_rank", 0),
                    "tier": (
                        "approved"
                        if n_ranked > 0 and r.get("contextual_rank", n_ranked) / n_ranked <= _gate_threshold
                        else "doubtful"
                    ),
                    "feature_contributions": r.get("feature_contributions", {}),
                    "evidence_ids": catalyst_evidence_ids.get(sym, []),
                    # ATR-based projections for downstream position sizing and stop placement.
                    # predicted_return_pct: expected gain if OR breakout follows through.
                    # risk_estimate_pct:    natural stop distance (OR-low or ATR fraction).
                    "predicted_return_pct": _predicted_return_pct(
                        atr_val, or_open_val, regime_direction, regime_structure, cat_boost
                    ),
                    "risk_estimate_pct": _risk_estimate_pct(atr_val, or_open_val, or_low_val, regime_volatility),
                }
            )

        expected = len(enriched)
        actual = len(rankings)
        completeness = (
            "COMPLETE" if actual == expected and actual > 0 else ("PARTIAL" if actual > 0 else "INSUFFICIENT")
        )

        # ── Audit metrics ─────────────────────────────────────────────────────────
        gapped_syms = [c["symbol"] for c in enriched if (c.get("_gap_pct") or 0) >= 2.0]
        ah_confirmed_syms = [c["symbol"] for c in enriched if c.get("ah_confirmation", 0) > 0]
        boosted_syms = [s for s, b in catalyst_boosts.items() if b > 0]
        conflicting_syms: list[str] = []
        if catalyst_record:
            cat_typed2 = catalyst_record.get("typed_output") or {}
            if isinstance(cat_typed2, str):
                try:
                    cat_typed2 = json.loads(cat_typed2)
                except Exception:
                    cat_typed2 = {}
            conflicting_syms = [
                item["symbol"] for item in cat_typed2.get("catalysts", []) if item.get("status") == "CONFLICTING"
            ]

        # ── Evidence chain ────────────────────────────────────────────────────────
        as_of = _isoformat(now)
        evidence: list[dict] = [
            {
                "evidence_id": f"ev-candidates-{self._session_date}",
                "source": "candidates-snapshot",
                "source_reference": snap_id,
                "observed_at": as_of,
                "available_at": as_of,
                "description": f"Frozen CANDIDATES snapshot {snap_id} with {len(raw_candidates)} symbols",
                "content_digest": content_digest[:16] if content_digest else None,
            }
        ]
        if regime_record:
            evidence.append(
                {
                    "evidence_id": f"ev-regime-{self._session_date}",
                    "source": "market-regime-intelligence",
                    "source_reference": regime_record.get("intelligence_id", ""),
                    "observed_at": as_of,
                    "available_at": as_of,
                    "description": (
                        f"MarketRegimeAssessment: {regime_direction} {regime_structure} {regime_volatility}. "
                        f"Used for gap_quality multiplier and volatility cap."
                    ),
                }
            )
        if catalyst_record:
            evidence.append(
                {
                    "evidence_id": f"ev-catalyst-{self._session_date}",
                    "source": "catalyst-research-intelligence",
                    "source_reference": catalyst_record.get("intelligence_id", ""),
                    "observed_at": as_of,
                    "available_at": as_of,
                    "description": (
                        f"CatalystAssessment: catalyst_gap_term applied for {len(catalyst_boosts)} symbols"
                    ),
                }
            )
        if premarket_lookup:
            evidence.append(
                {
                    "evidence_id": f"ev-premarket-{self._session_date}",
                    "source": "premarket-scan-intelligence",
                    "source_reference": f"PremktScanResult-{self._session_date}",
                    "observed_at": as_of,
                    "available_at": as_of,
                    "description": (
                        f"Pre-market gap data for {len(premarket_lookup)} symbols from TradingView. "
                        f"Gapping ≥2%: {len(gapped_syms)} symbols."
                    ),
                }
            )
        if ah_data:
            evidence.append(
                {
                    "evidence_id": f"ev-ah-{self._session_date}",
                    "source": "yahoo-finance-ah-adapter",
                    "source_reference": "yfinance-prepost",
                    "observed_at": as_of,
                    "available_at": as_of,
                    "description": (
                        f"After-hours data (prior session) for {len(all_symbols)} symbols. "
                        f"AH-confirmed: {len(ah_confirmed_syms)} symbols {ah_confirmed_syms[:5]}."
                    ),
                }
            )
        if spy_gap.get("available"):
            evidence.append(
                {
                    "evidence_id": f"ev-spy-gap-{self._session_date}",
                    "source": "yahoo-finance-spy-premarket",
                    "source_reference": "yfinance-prepost-SPY",
                    "observed_at": as_of,
                    "available_at": as_of,
                    "description": (
                        f"SPY pre-market gap: {spy_gap.get('gap_pct', 0):.2f}% direction={spy_direction}. "
                        f"Used for spy_gap_match signal."
                    ),
                }
            )

        # valid_until = 16:30 ET session EOD (or as_of + 8h if session has already ended)
        try:
            from zoneinfo import ZoneInfo  # noqa: PLC0415

            _et_tz = ZoneInfo("America/New_York")
            session_dt = datetime.strptime(self._session_date, _SESSION_DATE_FMT)
            session_eod = session_dt.replace(hour=16, minute=30, tzinfo=_et_tz).astimezone(UTC)
            # Fallback when pipeline runs after market close (e.g. manual trigger, backfill)
            valid_until = _isoformat(session_eod if session_eod > now else now + timedelta(hours=8))
        except Exception:
            valid_until = _isoformat(now + timedelta(hours=8))

        record = {
            # One ranking per candidates snapshot: a re-freeze gets its own record
            # (consumers match on candidate_snapshot_id) instead of a 409.
            "intelligence_id": _intel_id(
                "opportunity-ranking",
                self._session_date,
                f"{_strategy_tag(self._ctx.get('strategy_id'))}-{(content_digest or snap_id)[:16]}",
            ),
            "producer_run_id": f"pipeline-runner-{self._session_date}",
            "skill_name": "opportunity-ranking",
            "skill_version": "2.0.0",
            "model_id": "deterministic",
            "context": self._ctx,
            "input_snapshot_ids": [snap_id],
            "as_of": as_of,
            "valid_until": valid_until,
            "status": "COMPLETE" if completeness in ("COMPLETE", "PARTIAL") else "INSUFFICIENT_DATA",
            "evidence": evidence,
            "findings": [
                {
                    "finding": (
                        f"Ranked {actual} of {expected} eligible candidates. completeness={completeness}. "
                        f"Pre-market gap data for {len(premarket_lookup)} of {expected} candidates. "
                        f"Gapping ≥2% (sweet spot): {len(gapped_syms)} symbols."
                    ),
                    "evidence_ids": [f"ev-candidates-{self._session_date}"],
                },
                {
                    "finding": (
                        f"AH confirmation: {len(ah_confirmed_syms)} symbols had prior-day AH move "
                        f">1% in same direction as gap: {ah_confirmed_syms}."
                    ),
                    "evidence_ids": [f"ev-ah-{self._session_date}"],
                },
                {
                    "finding": (
                        f"SPY pre-market: direction={spy_direction} "
                        f"gap={spy_gap.get('gap_pct', 0):.2f}%. "
                        f"Catalyst boosts applied to {len(boosted_syms)} symbols. "
                        f"Earnings proximity (CONFLICTING): {conflicting_syms}."
                    ),
                    "evidence_ids": [
                        f"ev-spy-gap-{self._session_date}",
                        f"ev-catalyst-{self._session_date}",
                    ],
                },
                {
                    "finding": (
                        f"Regime: {regime_direction} {regime_structure} volatility={regime_volatility}. "
                        f"Gap multiplier: "
                        f"{'1.1× (BULLISH+TRENDING)' if regime_direction == 'BULLISH' and regime_structure == 'TRENDING' else '1.0×'}. "
                        f"Vol cap: {'4% (HIGH)' if regime_volatility == 'HIGH' else '8% (normal)'}."
                    ),
                    "evidence_ids": ([f"ev-regime-{self._session_date}"] if regime_record else []),
                },
            ],
            "metrics": {
                "total_candidates": len(raw_candidates),
                "eligible_candidates": expected,
                "ranked_candidates": actual,
                "catalyst_boosted": len(boosted_syms),
                "earnings_conflicting": len(conflicting_syms),
                "gapped_ge2pct": len(gapped_syms),
                "ah_confirmed": len(ah_confirmed_syms),
                "premarket_data_coverage": len(premarket_lookup),
                "spy_direction": spy_direction,
                "regime_direction": regime_direction,
                "regime_volatility": regime_volatility,
                "completeness": completeness,
                "degraded_inputs": degraded_inputs,
            },
            "typed_output": {
                "candidate_snapshot_id": snap_id,
                "candidate_content_digest": content_digest,
                "ranking_method_id": "deterministic-weighted-v2",
                "ranking_method_version": "2.0.0",
                "feature_definition_version": "2.0.0",
                "completeness": completeness,
                "rankings": rankings,
            },
            "typed_output_type": "CandidateRanking",
            "summary": (
                f"Ranking v2 (off-market signals): {actual} candidates ranked. "
                f"Top 3: {', '.join(r['symbol'] for r in rankings[:3]) if rankings else 'none'}. "
                f"Gap coverage: {len(premarket_lookup)}/{expected}. "
                f"AH-confirmed: {len(ah_confirmed_syms)}. "
                f"SPY: {spy_direction}. "
                f"Regime: {regime_direction} {regime_structure} {regime_volatility}. "
                f"Catalyst boosts: {boosted_syms}. Conflicts: {conflicting_syms}. "
                + (f"DEGRADED inputs: {', '.join(degraded_inputs)}. " if degraded_inputs else "")
                + "Agent tier may supersede with enriched analysis and refined projections."
            ),
            "limitations": degraded_limitations
            + [
                "DETERMINISTIC: ranking weights are research-derived but unvalidated on live paper data — use shadow period to validate before tightening gate threshold",
                f"GAP_COVERAGE: pre-market gap data for {len(premarket_lookup)}/{expected} candidates — missing gap defaults to 0 (neutral, not penalized)",
                f"AH_COVERAGE: AH data for {sum(1 for v in ah_data.values() if v.get('available'))}/{len(all_symbols)} candidates — missing defaults to 0 (neutral)",
                f"SPY_GAP: {'SPY pre-market gap available' if spy_gap.get('available') else 'SPY pre-market gap unavailable — spy_gap_match set to 0 for all candidates'}",
                "FAIL_OPEN: all missing signals default to 0 (neutral contribution) — no candidate is penalized for missing data",
            ],
        }

        try:
            result = self._post("/v1/intelligence", record)
        except httpx.HTTPStatusError as exc:
            if exc.response is None or exc.response.status_code != 409:
                raise
            # The ranking id is content-addressed per snapshot: a 409 means this snapshot
            # was already ranked (by an earlier run, with earlier prices). That stored
            # ranking is the decision of record — treat as done, never re-publish.
            prev = self._get(f"/v1/intelligence/{record['intelligence_id']}")
            if not (isinstance(prev, dict) and self._ranking_matches(prev, snap_id, content_digest)):
                raise
            logger.info(
                "pipeline: ranking %s already stored for snap=%s — keeping it", record["intelligence_id"], snap_id[:12]
            )
            return {
                "created": False,
                "existing": prev,
                "intelligence_id": record["intelligence_id"],
                "degraded_inputs": list((prev.get("metrics") or {}).get("degraded_inputs") or []),
            }
        result = {**result, "degraded_inputs": degraded_inputs}
        logger.info(
            "pipeline: opportunity-ranking v2 published session=%s created=%s completeness=%s "
            "gap_coverage=%d/%d ah_confirmed=%d spy=%s",
            self._session_date,
            result.get("created"),
            completeness,
            len(premarket_lookup),
            expected,
            len(ah_confirmed_syms),
            spy_direction,
        )
        return result

    # ── Pre-market scanner ────────────────────────────────────────────────────

    def run_premarket_scan(
        self,
        min_gap_pct: float = 1.5,
        min_price: float = 5.0,
        min_volume: int = 1_000_000,  # PUBLISHED_RULE universe_adv_min_shares
        limit: int = 200,
        min_atr: float = 0.50,  # matches the worker's ATR > $0.50 floor
        min_premarket_volume: int = 50_000,
        min_premarket_dollar_volume: float = 1_000_000.0,
        refresh: bool = False,
    ) -> dict[str, Any]:
        """Pre-market scanner: find catalyst movers before market open (08:00–09:28 ET).

        Uses TradingView screener (free, no auth) to identify stocks gapping up
        with elevated relative volume. Publishes a PremktScanResult intelligence
        record valid through 16:30 ET so alt-backend can consume it at session start.

        Idempotent: returns existing record if already published for this session date.
        Falls back gracefully: status=INSUFFICIENT_DATA when TradingView is unavailable.
        """
        logger.info("pipeline: running premarket-scan session=%s", self._session_date)
        now = _now_utc()

        from alt_agi.adapters.tradingview_screener import (  # noqa: PLC0415
            _run_scan_sync,
            clean_scan_rows,
            scan_filters_look_broken,
        )

        # Idempotency check — reuse today's record only if it passes the quality
        # gate. A bad record (e.g. junk from silently dropped filters) is
        # superseded instead of being locked in for the whole session.
        existing = self._get(
            "/v1/intelligence",
            params={
                "typed_output_type": "PremktScanResult",
                "strategy_id": self._ctx.get("strategy_id", ""),
                "session_date": self._session_date,
                "exclude_expired": "true",
                "limit": "1",
            },
        )
        supersedes_id: str | None = None
        replacing = False
        if existing.get("items"):
            prev = existing["items"][0]
            prev_candidates = (prev.get("typed_output") or {}).get("candidates", [])
            broken = scan_filters_look_broken(prev_candidates, min_price=min_price)
            prev_slot = (prev.get("metrics") or {}).get("scan_slot", "early")
            if prev.get("status") == "COMPLETE" and not broken and (not refresh or prev_slot == "late"):
                logger.info("pipeline: premarket-scan already exists session=%s", self._session_date)
                return {"created": False, "existing": prev}
            replacing = True
            if self._supersedable(prev, "premarket-scan"):
                supersedes_id = prev.get("intelligence_id")
            logger.warning(
                "pipeline: premarket-scan existing record %s superseded (%s)",
                prev.get("intelligence_id"),
                "filters looked broken"
                if broken
                else ("late pre-open refresh" if refresh else f"status={prev.get('status')}"),
            )

        scan_result = _run_scan_sync(
            min_gap_pct=min_gap_pct,
            min_rvol=1.0,  # regular phase only; premarket RVOL is applied by the worker at 09:35
            min_price=min_price,
            min_volume=min_volume,
            limit=limit,
            exchanges=["NASDAQ", "NYSE", "AMEX"],
            min_premarket_volume=min_premarket_volume,
            min_atr=min_atr,
            min_premarket_dollar_volume=min_premarket_dollar_volume,
            sort_by="premarket_rvol",
        )

        tv_available = scan_result.get("available", False)
        candidates: list[dict[str, Any]] = []
        limitations: list[str] = list(scan_result.get("limitations", []))

        if tv_available:
            raw_rows = scan_result.get("results", [])
            if scan_filters_look_broken(raw_rows, min_price=min_price):
                # Upstream filters were dropped — publishing would hand the worker
                # junk. Raise so the runner retries on the next poll.
                raise RuntimeError("premarket-scan: most rows under price floor — upstream filters not applied")
            rows, dropped = clean_scan_rows(raw_rows, min_price=min_price)
            if any(dropped.values()):
                limitations.append(f"SCAN_ROWS_DROPPED: {dropped}")
            for i, row in enumerate(rows, start=1):
                sym = row.get("symbol")
                if not sym:
                    continue
                candidates.append(
                    {
                        "symbol": sym,
                        "rank": i,
                        "gap_pct": row.get("gap_pct"),
                        "gap_basis": row.get("gap_basis"),
                        "prior_session_gap_pct": row.get("prior_session_gap_pct"),
                        "premarket_change_pct": row.get("premarket_change_pct"),
                        "premarket_gap_pct": row.get("premarket_gap_pct"),
                        "premarket_volume": row.get("premarket_volume"),
                        "relative_volume": row.get("relative_volume"),
                        "prior_session_relative_volume": row.get("prior_session_relative_volume"),
                        "close": row.get("close"),
                        "atr": row.get("atr"),
                        "market_cap": row.get("market_cap"),
                        "avg_volume_10d": row.get("avg_volume_10d"),
                        "premarket_rvol": row.get("premarket_rvol"),
                        "premarket_dollar_volume": row.get("premarket_dollar_volume"),
                        "sector": row.get("sector"),
                        "static_eligible": True,  # alt-backend uses this field to filter eligible candidates
                    }
                )
        else:
            limitations.append("TradingView scan unavailable — alt-backend will use ADV-based universe fallback")

        status = "COMPLETE" if tv_available and candidates else "INSUFFICIENT_DATA"
        if refresh and status != "COMPLETE" and existing.get("items"):
            prev = existing["items"][0]
            if prev.get("status") == "COMPLETE":
                logger.warning(
                    "pipeline: late premarket re-scan produced no candidates — keeping %s",
                    prev.get("intelligence_id"),
                )
                return {"created": False, "existing": prev}

        # valid_until = 16:30 ET on session date (or as_of + 10h if session already ended)
        try:
            from zoneinfo import ZoneInfo as _ZoneInfo  # noqa: PLC0415

            _et = _ZoneInfo("America/New_York")
            _sess_dt = datetime.strptime(self._session_date, _SESSION_DATE_FMT)
            _session_eod = _sess_dt.replace(hour=16, minute=30, tzinfo=_et).astimezone(UTC)
            valid_until = _isoformat(_session_eod if _session_eod > now else now + timedelta(hours=10))
        except Exception:
            valid_until = _isoformat(now + timedelta(hours=10))  # safe fallback

        as_of = _isoformat(now)
        record = {
            "intelligence_id": (
                _intel_id("premarket-scan", self._session_date)
                if not replacing
                else f"{_intel_id('premarket-scan', self._session_date)}-r{int(now.timestamp())}"
            ),
            "supersedes_id": supersedes_id,
            "producer_run_id": f"pipeline-runner-{self._session_date}",
            "skill_name": "premarket-scan",
            "skill_version": "1.0.0",
            "model_id": "deterministic",
            "context": self._ctx,
            "input_snapshot_ids": [],
            "as_of": as_of,
            "valid_until": valid_until,
            "status": status,
            "evidence": [
                {
                    "evidence_id": f"ev-premarket-scan-{self._session_date}",
                    "source": "tradingview-screener",
                    "source_reference": "public-scanner-api",
                    "observed_at": as_of,
                    "available_at": as_of,
                    "description": (
                        f"TradingView gap scanner ({scan_result.get('session_phase', 'unknown')} phase, "
                        f"gap basis {scan_result.get('gap_basis', 'gap')}): {len(candidates)} candidates "
                        f"gapping ≥{min_gap_pct}% with min_price=${min_price}, "
                        f"min_volume={min_volume:,}"
                    ),
                }
            ],
            "findings": [
                {
                    "finding": (
                        f"Pre-market scan found {len(candidates)} candidates "
                        f"({'TradingView available' if tv_available else 'TradingView unavailable'})."
                    ),
                    "evidence_ids": [f"ev-premarket-scan-{self._session_date}"],
                }
            ],
            "metrics": {
                "total_candidates": len(candidates),
                "tv_available": tv_available,
                "min_gap_pct": min_gap_pct,
                "min_price": min_price,
                "min_volume": min_volume,
                "min_atr": min_atr,
                "min_premarket_volume": min_premarket_volume,
                "min_premarket_dollar_volume": min_premarket_dollar_volume,
                "sorted_by": scan_result.get("sorted_by"),
                "scan_slot": "late" if refresh else "early",
            },
            "typed_output": {
                "session_date": self._session_date,
                "scan_time": as_of,
                "candidates": candidates,
                "total_scanned": scan_result.get("total_matching", len(candidates)),
            },
            "typed_output_type": "PremktScanResult",
            "summary": (
                f"Pre-market scanner: {len(candidates)} gap candidates for {self._session_date}. "
                f"Top 3: {', '.join(c['symbol'] for c in candidates[:3]) if candidates else 'none'}."
            ),
            "limitations": limitations,
        }

        result = self._post("/v1/intelligence", record)
        logger.info(
            "pipeline: premarket-scan published session=%s candidates=%d status=%s",
            self._session_date,
            len(candidates),
            status,
        )
        return result

    # ── Event calendar & eligibility (premarket, PUBLIC_OBSERVATION) ───────────

    def _latest_public(self, typed_output_type: str) -> dict[str, Any] | None:
        items = (
            self._get(
                "/v1/intelligence",
                params={
                    "typed_output_type": typed_output_type,
                    "strategy_id": self._ctx.get("strategy_id", ""),
                    "session_date": self._session_date,
                    "exclude_expired": "true",
                    "limit": "1",
                },
            ).get("items")
            or []
        )
        return items[0] if items else None

    def _session_valid_until(self, now: datetime) -> str:
        sess = datetime.strptime(self._session_date, _SESSION_DATE_FMT)
        eod = sess.replace(hour=16, minute=30, tzinfo=_ET_TZ).astimezone(UTC)
        return _isoformat(eod if eod > now else now + timedelta(hours=10))

    def _source_evidence(self, skill: str, sources: list[dict[str, Any]], as_of: datetime) -> list[dict[str, Any]]:
        evidence, seen = [], set()
        for src in sources:
            if not src.get("available") or not src.get("retrieved_at"):
                continue
            slug = re.sub(r"[^a-z0-9]+", "-", src["name"].lower()).strip("-")[:48]
            eid = f"ev-{skill}-{self._session_date}-{slug}"
            if eid in seen:
                continue
            seen.add(eid)
            observed = min(datetime.fromisoformat(src["retrieved_at"]), as_of)
            evidence.append(
                {
                    "evidence_id": eid,
                    "source": src["name"],
                    "source_reference": src.get("url") or "computed",
                    "observed_at": _isoformat(observed),
                    "available_at": _isoformat(observed),
                    "description": f"{src['name']} read at {src['retrieved_at']}",
                }
            )
        return evidence

    def run_event_calendar(self, refresh: bool = False, providers: Any = None) -> dict[str, Any]:
        """Publish the session's EventCalendar (macro events + scan-symbol earnings).

        Idempotent per session date. ``refresh=True`` (late-scan slot) supersedes the
        existing record only when the latest premarket scan has symbols it did not check.
        """
        from alt_agi.pipeline.event_risk import build_event_calendar  # noqa: PLC0415

        existing = self._latest_public("EventCalendar")
        scan = self._latest_public("PremktScanResult")
        symbols = [
            c.get("symbol") for c in ((scan or {}).get("typed_output") or {}).get("candidates", []) if c.get("symbol")
        ]
        if existing is not None:
            checked = set(((existing.get("typed_output") or {}).get("symbols_checked")) or [])
            missing = set(symbols) - checked
            if existing.get("status") == "COMPLETE" and not (refresh and missing) and not (symbols and not checked):
                return {"created": False, "existing": existing}
            symbols = sorted(checked | set(symbols))

        typed, limitations, macro_ok = build_event_calendar(
            self._session_date,
            symbols,
            _now_utc(),
            providers=providers,
        )
        now = _now_utc()
        status = "COMPLETE" if macro_ok else "INSUFFICIENT_DATA"
        if existing is not None and not macro_ok and existing.get("status") != "COMPLETE":
            # Sources still down: do not stack identical INSUFFICIENT_DATA records every poll.
            return {"created": False, "existing": existing, "status": existing.get("status")}
        base_id = _intel_id("event-calendar", self._session_date)
        supersedes = (
            existing.get("intelligence_id") if existing and self._supersedable(existing, "event-calendar") else None
        )
        n_high = sum(1 for e in typed["market_events"] if e["importance"] == "HIGH")
        record = {
            "intelligence_id": base_id if existing is None else f"{base_id}-r{int(now.timestamp())}",
            "supersedes_id": supersedes,
            "producer_run_id": f"pipeline-runner-{self._session_date}",
            "skill_name": "event-calendar",
            "skill_version": "1.0.0",
            "model_id": "deterministic",
            "context": self._ctx,
            "input_snapshot_ids": [],
            "as_of": _isoformat(now),
            "valid_until": self._session_valid_until(now),
            "status": status,
            "evidence": self._source_evidence("event-calendar", typed["sources"], now),
            "findings": [
                {
                    "finding": (
                        f"{len(typed['market_events'])} market events ({n_high} HIGH), "
                        f"{len(typed['earnings'])} scan-symbol earnings reports."
                    ),
                }
            ],
            "metrics": {
                "market_event_count": len(typed["market_events"]),
                "high_importance_count": n_high,
                "earnings_count": len(typed["earnings"]),
                "symbols_checked": len(typed["symbols_checked"]),
                "high_importance_in_session": typed["high_importance_in_session"],
                "is_early_close": typed["is_early_close"],
            },
            "typed_output": typed,
            "typed_output_type": "EventCalendar",
            "summary": (
                f"Event calendar {self._session_date}: "
                + (", ".join(f"{e['event_type']}@{e['time_et']}" for e in typed["market_events"]) or "no market events")
                + f"; earnings for {len(typed['earnings'])} scan symbols."
            ),
            "limitations": limitations,
        }
        result = self._post("/v1/intelligence", record)
        logger.info(
            "pipeline: event-calendar published session=%s events=%d earnings=%d status=%s",
            self._session_date,
            len(typed["market_events"]),
            len(typed["earnings"]),
            status,
        )
        return {**result, "status": status}

    def _eligibility_scan_rows(self) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        """(latest COMPLETE scan, rows to assess) for the session.

        Rows are the union of every COMPLETE same-session scan record's candidates
        (early + late, including superseded ones): if the late re-scan lands after the
        worker's ~09:25 freeze, the worker trades the early scan's universe, so its
        symbols must be assessed too. The latest scan's row wins for a symbol in both
        (fresher close / volume) and its symbols come first (corporate-action lookups
        are capped per run).
        """
        scan = self._latest_public("PremktScanResult")
        if scan is None or scan.get("status") != "COMPLETE":
            return None, []
        try:
            all_scans = (
                self._get(
                    "/v1/intelligence",
                    params={
                        "typed_output_type": "PremktScanResult",
                        "strategy_id": self._ctx.get("strategy_id", ""),
                        "session_date": self._session_date,
                        "exclude_expired": "false",
                        "exclude_superseded": "false",
                        "limit": "50",
                    },
                ).get("items")
                or []
            )
        except Exception as exc:
            logger.warning("pipeline: eligibility could not list earlier scans (latest only): %s", exc)
            all_scans = []
        others = sorted(
            (
                s
                for s in all_scans
                if s.get("status") == "COMPLETE" and s.get("intelligence_id") != scan.get("intelligence_id")
            ),
            key=lambda s: str(s.get("as_of") or ""),
            reverse=True,
        )
        rows: list[dict[str, Any]] = []
        seen: set[str] = set()
        for rec in [scan, *others]:
            for row in (rec.get("typed_output") or {}).get("candidates", []):
                sym = str(row.get("symbol") or "").strip().upper()
                if sym and sym not in seen:
                    seen.add(sym)
                    rows.append(row)
        return scan, rows

    def run_eligibility(self, providers: Any = None) -> dict[str, Any]:
        """Publish EligibilityAssessment for the session's premarket scans (log-only for the worker).

        Assesses the union of all same-session scan symbols (see ``_eligibility_scan_rows``).
        Re-runs (superseding) whenever the latest scan record it assessed has been superseded.
        Returns {"skipped": ...} without publishing when no scan exists yet.
        """
        from alt_agi.pipeline.event_risk import build_eligibility  # noqa: PLC0415

        scan, rows = self._eligibility_scan_rows()
        if scan is None:
            return {"created": False, "skipped": "no COMPLETE premarket scan for session"}
        existing = self._latest_public("EligibilityAssessment")
        same_scan = existing is not None and (
            (existing.get("typed_output") or {}).get("scan_intelligence_id") == scan.get("intelligence_id")
        )
        if same_scan and existing is not None and existing.get("status") == "COMPLETE":
            return {"created": False, "existing": existing}

        typed, limitations, halts_ok = build_eligibility(
            self._session_date,
            rows,
            _now_utc(),
            providers=providers,
            scan_intelligence_id=scan.get("intelligence_id"),
        )
        if same_scan and existing is not None and not halts_ok:
            # Halts feed still down for the same scan: keep the existing record.
            return {"created": False, "existing": existing, "status": existing.get("status")}
        return self._publish_eligibility(typed, limitations, halts_ok, existing)

    def run_eligibility_halt_refresh(self, providers: Any = None) -> dict[str, Any]:
        """Regular-session halt re-check (every 5 min, 09:30 → close).

        Re-reads the trade-halts feed (cached provider) for the symbols in the current
        COMPLETE EligibilityAssessment and supersedes it — recomputed in full with
        ``build_eligibility`` on the same scan symbols — ONLY when some symbol's
        ``halt_status`` changed (new halt, resumption, re-halt). No change, feed
        unavailable, or a rebuild without the halts feed → nothing published.

        Lifts are debounced: a HALTED symbol is republished as RESUMED_TODAY /
        NOT_HALTED only after the lift is observed in ``HALT_LIFT_CONFIRM_SLOTS``
        consecutive re-checks (state per session in ``_PENDING_HALT_LIFTS``); until then
        its previous (HALTED) entry is carried forward. New halts publish immediately.

        Without a COMPLETE record for the latest scan this falls back to
        ``run_eligibility`` (first publish / retry of an INSUFFICIENT_DATA record).
        """
        from alt_agi.adapters.nasdaq_public import halt_status  # noqa: PLC0415
        from alt_agi.pipeline.event_risk import EventProviders, build_eligibility  # noqa: PLC0415

        existing = self._latest_public("EligibilityAssessment")
        if existing is None or existing.get("status") != "COMPLETE":
            return self.run_eligibility(providers=providers)
        scan, rows = self._eligibility_scan_rows()
        if scan is None:
            return {"created": False, "skipped": "no COMPLETE premarket scan for session"}
        prev_typed = existing.get("typed_output") or {}
        if prev_typed.get("scan_intelligence_id") != scan.get("intelligence_id"):
            return self.run_eligibility(providers=providers)

        providers = providers or EventProviders()
        halts = providers.halts()
        if not halts.get("available"):
            return {
                "created": False,
                "unchanged": True,
                "existing": existing,
                "reason": halts.get("error") or "halts feed unavailable",
            }
        now = _now_utc()
        for day in [d for d in _PENDING_HALT_LIFTS if d != self._session_date]:
            del _PENDING_HALT_LIFTS[day]
        pending = _PENDING_HALT_LIFTS.setdefault(self._session_date, {})
        prev_entries = {e.get("symbol"): e for e in prev_typed.get("symbols") or [] if e.get("symbol")}
        changed: dict[str, tuple[str, str]] = {}
        lifting: set[str] = set()
        for sym, entry in prev_entries.items():
            new_status = halt_status(halts.get("halts", []), sym, now)["status"]
            if new_status == entry.get("halt_status"):
                continue
            if entry.get("halt_status") == "HALTED":
                lifting.add(sym)
                pending[sym] = pending.get(sym, 0) + 1
                if pending[sym] < HALT_LIFT_CONFIRM_SLOTS:
                    continue  # lift not yet confirmed — keep HALTED for now
            changed[sym] = (entry.get("halt_status"), new_status)
        for sym in [s for s in pending if s not in lifting]:
            del pending[sym]  # lift not observed this slot (re-halted / flapped): reset
        if not changed:
            return {
                "created": False,
                "unchanged": True,
                "existing": existing,
                **({"pending_lifts": dict(pending)} if pending else {}),
            }

        typed, limitations, halts_ok = build_eligibility(
            self._session_date,
            rows,
            now,
            providers=providers,
            scan_intelligence_id=scan.get("intelligence_id"),
        )
        if not halts_ok:
            return {
                "created": False,
                "unchanged": True,
                "existing": existing,
                "reason": "halts feed unavailable on rebuild",
            }
        # Carry forward the previous HALTED entry of any symbol whose lift is not
        # confirmed (pending, or first seen by the rebuild's own feed read).
        symbols_out = []
        for entry in typed["symbols"]:
            prev = prev_entries.get(entry["symbol"])
            if (
                prev is not None
                and prev.get("halt_status") == "HALTED"
                and entry["halt_status"] != "HALTED"
                and entry["symbol"] not in changed
            ):
                entry = prev
            symbols_out.append(entry)
        eligible = sum(1 for e in symbols_out if e.get("eligible"))
        typed = {
            **typed,
            "symbols": symbols_out,
            "eligible_count": eligible,
            "ineligible_count": len(symbols_out) - eligible,
        }
        logger.info(
            "pipeline: eligibility halt status changed session=%s %s",
            self._session_date,
            ", ".join(f"{s}:{a}->{b}" for s, (a, b) in sorted(changed.items())),
        )
        result = self._publish_eligibility(typed, limitations, halts_ok, existing)
        for sym in changed:
            pending.pop(sym, None)
        return {**result, "halt_changes": {s: list(v) for s, v in changed.items()}}

    def _publish_eligibility(
        self,
        typed: dict[str, Any],
        limitations: list[str],
        halts_ok: bool,
        existing: dict[str, Any] | None,
    ) -> dict[str, Any]:
        now = _now_utc()
        status = "COMPLETE" if halts_ok else "INSUFFICIENT_DATA"
        base_id = _intel_id("eligibility", self._session_date)
        supersedes = (
            existing.get("intelligence_id") if existing and self._supersedable(existing, "eligibility") else None
        )
        blocked = [s["symbol"] for s in typed["symbols"] if not s["eligible"]]
        new_id = base_id if existing is None else f"{base_id}-r{int(now.timestamp())}"
        if existing is not None and existing.get("intelligence_id", "").startswith(new_id):
            # Two revisions within the same second: keep the id unique (no self-supersession).
            new_id = f"{new_id}-{len(existing['intelligence_id'])}"
        record = {
            "intelligence_id": new_id,
            "supersedes_id": supersedes,
            "producer_run_id": f"pipeline-runner-{self._session_date}",
            "skill_name": "eligibility",
            "skill_version": "1.0.0",
            "model_id": "deterministic",
            "context": self._ctx,
            "input_snapshot_ids": [],
            "as_of": _isoformat(now),
            "valid_until": self._session_valid_until(now),
            "status": status,
            "evidence": self._source_evidence("eligibility", typed["sources"], now),
            "findings": [
                {
                    "finding": f"{typed['eligible_count']} eligible, {typed['ineligible_count']} ineligible "
                    f"of {len(typed['symbols'])} scan symbols.",
                    "ineligible": blocked[:50],
                }
            ],
            "metrics": {
                "symbol_count": len(typed["symbols"]),
                "eligible_count": typed["eligible_count"],
                "ineligible_count": typed["ineligible_count"],
                "halted_count": sum(1 for s in typed["symbols"] if s["halt_status"] == "HALTED"),
                "split_flag_count": sum(1 for s in typed["symbols"] if s["split_within_2_sessions"]),
            },
            "typed_output": typed,
            "typed_output_type": "EligibilityAssessment",
            "summary": (
                f"Eligibility {self._session_date}: {typed['eligible_count']}/{len(typed['symbols'])} "
                f"eligible; blocked: {', '.join(blocked[:10]) or 'none'}."
            ),
            "limitations": limitations,
        }
        result = self._post("/v1/intelligence", record)
        logger.info(
            "pipeline: eligibility published session=%s eligible=%d/%d status=%s",
            self._session_date,
            typed["eligible_count"],
            len(typed["symbols"]),
            status,
        )
        return {**result, "status": status}


# Consecutive regular-session re-checks a halt lift must be observed in before the
# eligibility record drops HALTED (new halts publish at once — the safety direction).
HALT_LIFT_CONFIRM_SLOTS = 2
_PENDING_HALT_LIFTS: dict[str, dict[str, int]] = {}  # session_date → {symbol: slots seen}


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


def _volatility_rule(rv: Any, vix: Any, volatility: str) -> str:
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
    band = "LOW" if rv_d < Decimal("0.12") else ("NORMAL" if rv_d <= Decimal("0.25") else "HIGH")
    if volatility == "HIGH" and band != "HIGH" and vix_d is not None and vix_d > Decimal("25"):
        return f"VIX override (VIX {vix_d} > 25; realized-vol band {band})"
    return f"realized-vol band {band}"


def _regime_timing_note(now: datetime, session_date: str, gap_used: bool) -> str:
    """TIMING limitation that states when the regime was actually computed."""
    from alt_agi.market_calendar import session_close_et  # noqa: PLC0415

    now_et = now.astimezone(_ET_TZ)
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


def _prior_bars(sym: dict[str, Any], session_date: str) -> tuple[list, list, list]:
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


def _prior_close(regime_inputs: dict[str, Any], session_date: str) -> Any:
    """Previous session close for the opening gap — never a bar dated ≥ session_date."""
    close = regime_inputs.get("spy_latest_close")
    latest = regime_inputs.get("spy_latest_date")
    if close is None or (latest and str(latest)[:10] >= session_date):
        return None
    return close


def _classify_regime(
    analytics: dict[str, Any],
    regime_inputs: dict[str, Any],
) -> tuple[str, str, str]:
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
    # Volatility
    vol_str = analytics.get("spy_realized_vol_annualized")
    vix_close = regime_inputs.get("vix_latest_close")
    volatility = "UNKNOWN"
    if vol_str:
        try:
            vol = Decimal(str(vol_str))
            if vol < Decimal("0.12"):
                volatility = "LOW"
            elif vol <= Decimal("0.25"):
                volatility = "NORMAL"
            else:
                volatility = "HIGH"
        except Exception:
            pass

    if vix_close and volatility in ("LOW", "NORMAL"):
        try:
            if Decimal(str(vix_close)) > Decimal("25"):
                volatility = "HIGH"
        except Exception:
            pass

    # Direction signals
    signals: list[str] = []
    gap_str = analytics.get("opening_gap")
    if gap_str:
        try:
            gap = Decimal(str(gap_str))
            # ±0.3%: a ±1% SPY gap happens only a few percent of days
            if gap > Decimal("0.003"):
                signals.append("BULLISH")
            elif gap < Decimal("-0.003"):
                signals.append("BEARISH")
        except Exception:
            pass

    breadth = analytics.get("breadth", {})
    if isinstance(breadth, dict):
        ad_str = breadth.get("ad_ratio")
        if ad_str:
            try:
                ad = Decimal(str(ad_str))
                if ad > Decimal("2.0"):
                    signals.append("BULLISH")
                elif ad < Decimal("0.5"):
                    signals.append("BEARISH")
            except Exception:
                pass

    spy_above_200 = regime_inputs.get("spy_above_sma_200")
    if spy_above_200 is True:
        signals.append("BULLISH")
    elif spy_above_200 is False:
        signals.append("BEARISH")

    spy_above_50 = regime_inputs.get("spy_above_sma_50")
    if spy_above_50 is True:
        signals.append("BULLISH")
    elif spy_above_50 is False:
        signals.append("BEARISH")

    spy_above_ema20 = regime_inputs.get("spy_above_ema_20")
    if spy_above_ema20 is True:
        signals.append("BULLISH")
    elif spy_above_ema20 is False:
        signals.append("BEARISH")

    if len(signals) < 2:
        direction = "UNKNOWN"
    else:
        bull = signals.count("BULLISH")
        bear = signals.count("BEARISH")
        if bull > bear:
            direction = "BULLISH"
        elif bear > bull:
            direction = "BEARISH"
        else:
            direction = "NEUTRAL"

    # Structure: daily trend strength. A few 1-minute bars after the open are noise;
    # Wilder ADX(14) on daily bars is the standard trend/range discriminator.
    structure = "UNKNOWN"
    adx_str = regime_inputs.get("spy_adx_14")
    if adx_str is not None:
        try:
            structure = "TRENDING" if Decimal(str(adx_str)) > Decimal("20") else "RANGING"
        except Exception:
            pass

    return direction, structure, volatility


_CATALYST_TYPE_TO_CATEGORY: dict[str, str] = {
    "EARNINGS_SURPRISE": "EARNINGS",
    "ANALYST_ACTION": "GUIDANCE",
    "REGULATORY_EVENT": "REGULATORY",
    "NEWS_ONLY": "INDUSTRY",
    "FILING_ONLY": "SEC_FILING",
    "SECTOR_CATALYST": "INDUSTRY",
    "OFFERING": "SEC_FILING",
    "BEARISH_NEWS": "OTHER",
    "NONE": "OTHER",
}


def _catalyst_item(
    symbol: str,
    status: str,
    category: str | None,
    evidence_ids: list[str],
    factual_summary: str,
    catalyst_type: str = "NONE",
    catalyst_confidence: float = 1.0,
) -> dict[str, Any]:
    # Map pipeline-internal catalyst_type strings to CatalystCategory enum values.
    # The category arg may already be a valid CatalystCategory (e.g. "EARNINGS") or
    # a pipeline-internal type (e.g. "EARNINGS_SURPRISE") that needs translation.
    mapped_category: str | None = None
    if category is not None:
        mapped_category = _CATALYST_TYPE_TO_CATEGORY.get(category, category)
    return {
        "symbol": symbol,
        "status": status,
        "category": mapped_category,
        "catalyst_type": catalyst_type,
        # confidence score from Nemotron Decision model (1.0 = keyword fallback, no discrimination)
        "catalyst_confidence": round(catalyst_confidence, 4),
        "publication_time": None,
        "availability_time": None,
        "source_reference": "SEC_EDGAR",
        "factual_summary": factual_summary,
        "evidence_ids": evidence_ids,
    }
