"""Catalyst classification (pure): SEC filing recency / item rules, the keyword
taxonomy and the optional Nemotron Decision classifier (falls back to keywords).

Used by the deterministic pipeline (pipeline/skills/catalyst.py) and by the extractor
evaluation baseline (extractors/evaluation.py)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import logging
from zoneinfo import ZoneInfo

# Logged under the deterministic pipeline's logger (where this classifier runs).
logger = logging.getLogger("alt_agi.pipeline.deterministic")

SESSION_DATE_FMT = "%Y-%m-%d"
ET_TZ = ZoneInfo("America/New_York")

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
NEGATIVE_CATALYST_TYPES = frozenset({"OFFERING", "BEARISH_NEWS"})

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


def _filing_age_days(filing: dict[str, Any], session_dt: datetime) -> int | None:
    """Calendar days from filing date to session date (0 = filed on session day).
    Negative = filed after the session date (not knowable at decision time)."""
    try:
        filed = datetime.strptime(filing["filed_at"], SESSION_DATE_FMT).replace(tzinfo=UTC)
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
        filed = datetime.strptime(str(filing["filed_at"])[:10], SESSION_DATE_FMT).date()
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

    sess = datetime.strptime(session_date, SESSION_DATE_FMT).date()
    prev = previous_trading_day(sess)
    start = datetime(prev.year, prev.month, prev.day, 16, 0, tzinfo=ET_TZ)
    end = datetime(sess.year, sess.month, sess.day, 9, 30, tzinfo=ET_TZ)
    accepted = filing.get("accepted_at")
    if accepted:
        try:
            ts = datetime.fromisoformat(str(accepted).replace("Z", "+00:00"))
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=UTC)
            return start <= ts.astimezone(ET_TZ) <= end
        except ValueError:
            pass
    filed = filing.get("filed_at")
    return filed in (session_date, prev.strftime(SESSION_DATE_FMT))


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


# ── keyword taxonomy (order matters: negative catalysts first) ───────────────

_OFFERING_KEYWORDS = [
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
_BEARISH_KEYWORDS = [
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
_ANALYST_KEYWORDS = [
    "upgrade",
    "initiat*",
    "overweight",
    "outperform",
    "buy rating",
    "raises price target",
    "price target raised",
    "pt raised",
]
_REGULATORY_KEYWORDS = [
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
_EARNINGS_KEYWORDS = [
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
_SECTOR_KEYWORDS = [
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


@dataclass(frozen=True)
class FilingFlags:
    """What the recent 8-Ks (0-4 days before the session) say."""

    has_recent_filing: bool
    has_earnings_8k: bool  # fresh Item 2.02 (prior close → today's open)
    has_unknown_items_8k: bool
    has_offering_8k: bool  # Item 3.02 = unregistered sale of equity securities → dilution

    @classmethod
    def of(cls, filings: list[dict], session_dt: datetime) -> FilingFlags:
        # Only filings on or before the session date are knowable at decision time.
        recent_8ks = [
            f
            for f in filings
            if f.get("form") == "8-K" and (age := _filing_age_days(f, session_dt)) is not None and 0 <= age <= 4
        ]
        session_date = session_dt.strftime(SESSION_DATE_FMT)
        return cls(
            has_recent_filing=bool(recent_8ks),
            # Earnings only count when the 2.02 8-K is fresh (prior close → today's open)
            has_earnings_8k=any(
                _is_earnings_8k(f) is True and _is_fresh_for_session(f, session_date) for f in recent_8ks
            ),
            has_unknown_items_8k=any(_is_earnings_8k(f) is None for f in recent_8ks),
            has_offering_8k=any("3.02" in (f.get("items") or []) for f in recent_8ks),
        )


def _filing_lines(filings: list[dict]) -> list[str]:
    lines = []
    for f in filings[:3]:
        desc = f.get("description") or f.get("form", "?")
        lines.append(f"- {f.get('form', '?')} filed {f.get('filed_at', '?')}: {desc[:300]}")
    return lines


def _article_lines(articles: list[dict]) -> list[str]:
    lines = []
    for a in articles[:5]:
        title = (a.get("title") or "").strip()
        desc = (a.get("description") or "").strip()[:200]
        if title:
            lines.append(f"- {title}: {desc}" if desc else f"- {title}")
    return lines


def _nemotron_state(filings: list[dict], articles: list[dict], symbol: str) -> str:
    filing_lines, article_lines = _filing_lines(filings), _article_lines(articles)
    state_parts = []
    if symbol:
        state_parts.append(f"Symbol: {symbol}")
    if filing_lines:
        state_parts.append("SEC filings (past 5 days):\n" + "\n".join(filing_lines))
    if article_lines:
        state_parts.append("News headlines (past 24h):\n" + "\n".join(article_lines))
    return "\n\n".join(state_parts)


def _nemotron_classify(
    nemotron: Any, filings: list[dict], articles: list[dict], symbol: str, confidence_threshold: float
) -> tuple[str, float] | None:
    """The Decision model's label when it meets the threshold, else None (→ keywords)."""
    answers = nemotron.decide(
        _nemotron_state(filings, articles, symbol),
        {
            "catalyst_type": {
                "instructions": "What type of catalyst is this?",
                "criteria": dict.fromkeys(_CATALYST_TYPE_OPTIONS),
            },
        },
    )
    result = answers.get("catalyst_type") if answers else None
    if result and result.meets_threshold(confidence_threshold) and result.label in _CATALYST_TYPE_OPTIONS:
        logger.debug(
            "nemotron-decision: catalyst_type=%s confidence=%.3f symbol=%s",
            result.label,
            result.confidence,
            symbol,
        )
        return result.label, result.confidence
    logger.debug("nemotron-decision: low confidence or no result — falling back to keywords symbol=%s", symbol)
    return None


def _negative_type(articles: list[dict], all_text: str) -> str | None:
    """Dilution or bearish news dominates any positive tag for a long-only gap-up strategy."""
    if articles and _kw_match(all_text, _OFFERING_KEYWORDS):
        return "OFFERING"
    if articles and _kw_match(all_text, _BEARISH_KEYWORDS):
        return "BEARISH_NEWS"
    return None


def _news_type(flags: FilingFlags, all_text: str) -> str:
    if _kw_match(all_text, _REGULATORY_KEYWORDS):
        return "REGULATORY_EVENT"
    if _kw_match(all_text, _ANALYST_KEYWORDS):
        return "ANALYST_ACTION"
    if _kw_match(all_text, _EARNINGS_KEYWORDS):
        # Earnings news + an 8-K whose items are unknown → likely the earnings 8-K.
        return "EARNINGS_SURPRISE" if flags.has_unknown_items_8k else "NEWS_ONLY"
    if _kw_match(all_text, _SECTOR_KEYWORDS):
        return "SECTOR_CATALYST"
    return "NEWS_ONLY"


def _keyword_classify(flags: FilingFlags, articles: list[dict]) -> str:
    # Negative catalysts first: the 3.02 check needs no text
    if flags.has_offering_8k:
        return "OFFERING"
    all_text = " ".join(((a.get("title") or "") + " " + (a.get("description") or "")).lower() for a in articles)
    negative = _negative_type(articles, all_text)
    if negative:
        return negative
    if flags.has_earnings_8k:
        return "EARNINGS_SURPRISE"
    if not articles:
        return "FILING_ONLY" if flags.has_recent_filing else "NONE"
    return _news_type(flags, all_text)


def classify_catalyst_type(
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
    flags = FilingFlags.of(filings, session_dt)
    if nemotron is not None and nemotron.available() and (filings or articles):
        decided = _nemotron_classify(nemotron, filings, articles, symbol, confidence_threshold)
        if decided is not None:
            return decided
    return _keyword_classify(flags, articles), 1.0
