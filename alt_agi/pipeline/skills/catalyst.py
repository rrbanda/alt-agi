"""catalyst-research: the strategy-scoped CatalystAssessment for a symbol set.

fetch (existing record, SEC EDGAR filings per symbol, optional Marketaux news) →
compute (per-symbol catalyst item, pure) → shadow LLM annotation (optional, fail open)
→ publish (fixed per-session/symbol-set id, ``<id>-r<ts>`` on an expired conflict).
"""

from __future__ import annotations

import hashlib
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from alt_agi.analytics.catalyst_classify import (
    FILING_WINDOW_SESSIONS,
    NEGATIVE_CATALYST_TYPES,
    SINGLE_LEG_NONE_CONFIDENCE,
    _filing_age_days,
    _filing_age_sessions,
    _is_earnings_8k,
    _is_fresh_for_session,
    classify_catalyst_type,
)
from alt_agi.pipeline.skills.common import (
    SESSION_DATE_FMT,
    intel_id,
    isoformat,
    logger,
    producer_run_id,
    strategy_tag,
)

if TYPE_CHECKING:
    from alt_agi.pipeline.deterministic import DeterministicSkillRunner

POSITIVE_CATALYST_TYPES = (
    "EARNINGS_SURPRISE",
    "ANALYST_ACTION",
    "REGULATORY_EVENT",
    "NEWS_ONLY",
    "FILING_ONLY",
    "SECTOR_CATALYST",
)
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


def catalyst_item(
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


# ── fetch ────────────────────────────────────────────────────────────────────


def _prior_catalysts(rt: DeterministicSkillRunner, symbols: list[str]) -> tuple[dict[str, Any] | None, str | None]:
    """(result to return when the session's record already covers ``symbols``, supersedes_id)."""
    existing = rt._get(
        "/v1/intelligence",
        params={
            "typed_output_type": "CatalystAssessment",
            "strategy_id": rt._ctx["strategy_id"],
            "session_date": rt._session_date,
            "exclude_expired": "true",
            "limit": "1",
        },
    )
    if not existing.get("items"):
        return None, None
    prev = existing["items"][0]
    covered = {c.get("symbol") for c in (prev.get("typed_output") or {}).get("catalysts", [])}
    if set(symbols) <= covered:
        logger.info("pipeline: catalyst-research already exists session=%s", rt._session_date)
        return {"created": False, "existing": prev}, None
    # A later candidate snapshot added symbols — research the new set and supersede,
    # instead of serving the first snapshot's symbols all day.
    supersedes_id = prev.get("intelligence_id") if rt._supersedable(prev, "catalyst-research") else None
    logger.info(
        "pipeline: catalyst-research re-running for %d uncovered symbols session=%s",
        len(set(symbols) - covered),
        rt._session_date,
    )
    return None, supersedes_id


def _filing_error(sym: str, exc: Exception) -> dict[str, Any]:
    from alt_agi.adapters.data_errors import error_from_exception  # noqa: PLC0415

    return {
        "available": False,
        "filings": [],
        "limitations": [str(exc)],
        "data_errors": [error_from_exception("sec-edgar", exc, absence="filings", symbol=sym)],
    }


def fetch_filings(rt: DeterministicSkillRunner, symbols: list[str]) -> dict[str, dict[str, Any]]:
    """SEC EDGAR filings for every symbol, fetched in parallel (≤ 5 at a time)."""
    symbol_data: dict[str, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=min(len(symbols), 5)) as executor:
        futures = {
            executor.submit(
                rt._get,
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
                symbol_data[sym] = _filing_error(sym, exc)
    return symbol_data


@dataclass
class NewsLeg:
    """Marketaux news for the symbol set (optional — absent token → not assessed)."""

    available: bool
    failed: bool  # the provider failed: absence of news cannot be concluded
    by_symbol: dict[str, list[dict]]
    limitations: list[str]


def fetch_news(symbols: list[str], session_dt: datetime) -> NewsLeg:
    from alt_agi.adapters.data_errors import is_unavailable  # noqa: PLC0415
    from alt_agi.adapters.marketaux import MarketauxAdapter  # noqa: PLC0415

    news_result = MarketauxAdapter().news_for_symbols_sync(
        symbols, max_articles=20, published_after=session_dt - timedelta(hours=24)
    )
    available = news_result.get("available", False)
    limitations = list(news_result["limitations"]) if not available and news_result.get("limitations") else []
    # A news provider that failed (timeout / rate limit / bad payload) cannot tell us
    # "there was no news" — only a deliberately unconfigured provider is "not assessed".
    news_errors = list(news_result.get("data_errors") or [])
    failed = is_unavailable(news_result) and not (
        news_errors and all(e.get("reason") == "not_configured" for e in news_errors)
    )
    sym_set = set(symbols)
    by_symbol: dict[str, list[dict]] = {}
    for article in news_result.get("articles", []):
        for art_sym in article.get("symbols", []):
            if art_sym in sym_set:
                by_symbol.setdefault(art_sym, []).append(article)
    return NewsLeg(available, failed, by_symbol, limitations)


_SHADOW_CHUNK = 25  # the Yahoo adapter's symbol cap; each call is bounded (~12 s: names 4 s + headlines 8 s)
_SHADOW_HEADLINES = 3
NEWS_SHADOW_PROVIDER = "yahoo-rss"


def fetch_shadow_news(
    rt: DeterministicSkillRunner, symbols: list[str], session_dt: datetime, now: datetime
) -> tuple[dict[str, list[dict]], list[str]] | None:
    """Fallback headlines (Yahoo RSS through GET /v1/market-data/news?provider=yahoo) for
    the news_shadow_* features — only when the decision news leg is not assessed or failed
    and ALT_AGI_NEWS_FALLBACK_ENABLED. Articles from the 24 h before the session date up to
    ``now`` (never later: no look-ahead). Returns (by_symbol, limitations) or None."""
    from alt_agi.config import settings  # noqa: PLC0415

    if not settings.NEWS_FALLBACK_ENABLED:
        return None
    since = session_dt - timedelta(hours=24)
    by_symbol: dict[str, list[dict]] = {}
    limitations: list[str] = []
    for i in range(0, len(symbols), _SHADOW_CHUNK):  # one bounded call per 25 symbols
        chunk = symbols[i : i + _SHADOW_CHUNK]
        try:
            data = rt._get(
                "/v1/market-data/news", {"symbols": ",".join(chunk), "provider": "yahoo", "max_articles": "50"}
            )
        except Exception as exc:  # noqa: BLE001 — shadow features only: never fail the decision record
            limitations.append(f"NEWS_SHADOW_ERROR: {','.join(chunk)}: {type(exc).__name__}")
            continue
        for err in data.get("data_errors") or []:
            limitations.append(f"NEWS_SHADOW_DEGRADED: {err.get('symbol') or ''} {err.get('message')}".strip())
        for article in data.get("articles") or []:
            published = _parse_published(article.get("published_at"))
            if published is None or not since <= published <= now:
                continue
            for sym in article.get("symbols") or []:
                by_symbol.setdefault(sym, []).append(article)
    return by_symbol, limitations


def _parse_published(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def annotate_news_shadow(
    run: CatalystRun, symbol_data: dict[str, dict[str, Any]], by_symbol: dict[str, list[dict]]
) -> dict[str, int]:
    """news_shadow_* features on every catalyst item: the catalyst type the keyword
    classifier gives with the fallback headlines added to the symbol's filings, and whether
    it differs from the decision record. Never alters status / catalyst_type /
    catalyst_confidence (the ranking boost)."""
    annotated = differs = 0
    for item in run.catalysts:
        sym = item["symbol"]
        articles = by_symbol.get(sym, [])
        filings = (symbol_data.get(sym) or {}).get("filings", [])
        shadow_type, _conf = classify_catalyst_type(filings, articles, run.session_dt, symbol=sym)
        decided = item.get("catalyst_type") or "NONE"
        item.update(
            {
                "news_shadow_provider": NEWS_SHADOW_PROVIDER,
                "news_shadow_articles": len(articles),
                "news_shadow_catalyst_type": shadow_type,
                "news_shadow_differs": shadow_type != decided,
                "news_shadow_headlines": [a.get("title") for a in articles[:_SHADOW_HEADLINES] if a.get("title")],
            }
        )
        annotated += 1
        differs += shadow_type != decided
    return {"annotated": annotated, "differs": differs}


# ── compute (per symbol, pure) ───────────────────────────────────────────────


@dataclass
class CatalystRun:
    """Scope + accumulated output of one catalyst-research run."""

    session_date: str
    session_dt: datetime
    now: datetime
    news: NewsLeg
    nemotron: Any = None
    nemotron_threshold: float = 0.75
    evidence: list[dict] = field(default_factory=list)
    catalysts: list[dict] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)
    extractor_inputs: dict[str, tuple[list[dict], list[dict]]] = field(default_factory=dict)
    none_found_single_leg: list[str] = field(default_factory=list)
    news_shadow: dict[str, int] | None = None  # annotated / differs counts (None = not run)


@dataclass
class SymbolFindings:
    """One symbol's filings and news as classified for the session."""

    sym: str
    ev_id: str
    articles: list[dict]
    recent_filings: list[dict]  # last FILING_WINDOW_SESSIONS NYSE trading days
    post_earnings: list[dict]  # fresh Item 2.02 8-Ks
    catalyst_type: str
    confidence: float
    edgar_failed: bool

    def ev_ids(self, filings: list[dict]) -> list[str]:
        return [f"{self.ev_id}-{f.get('accession_no', 'unknown')[-8:]}" for f in filings]


def _post_earnings_8ks(filings: list[dict], session_dt: datetime, session_date: str) -> list[dict]:
    """Item 2.02 8-Ks accepted between the prior close and today's open: earnings released
    for THIS session's gap — the strongest positive ORB catalyst. Only 8-Ks filed 0-3 days
    before the session (never after — look-ahead); older 2.02s (day 2-3 after earnings) do
    not explain today's gap. Upcoming earnings (after today's close or later) are
    deliberately not penalised — the strategy is flat before the close."""
    recent_8ks = [
        f
        for f in filings
        if f.get("form") == "8-K" and (age := _filing_age_days(f, session_dt)) is not None and 0 <= age <= 3
    ]
    return [f for f in recent_8ks if _is_earnings_8k(f) is True and _is_fresh_for_session(f, session_date)]


def _recent_filings(filings: list[dict], session_date: str) -> list[dict]:
    """Filings in the last FILING_WINDOW_SESSIONS NYSE trading days (0 = the session date)."""
    return [
        f
        for f in filings
        if (age := _filing_age_sessions(f, session_date)) is not None and 0 <= age <= FILING_WINDOW_SESSIONS
    ]


def _findings(run: CatalystRun, sym: str, filings: list[dict], edgar_failed: bool) -> SymbolFindings:
    articles = run.news.by_symbol.get(sym, [])
    post_earnings = _post_earnings_8ks(filings, run.session_dt, run.session_date)
    recent_filings = _recent_filings(filings, run.session_date)
    # (type, confidence): 1.0 for keyword fallback, the Nemotron probability otherwise.
    catalyst_type, confidence = classify_catalyst_type(
        filings,
        articles,
        run.session_dt,
        symbol=sym,
        nemotron=run.nemotron,
        confidence_threshold=run.nemotron_threshold,
    )
    ev_id = f"ev-edgar-{sym.lower()}-{run.session_date}"
    return SymbolFindings(sym, ev_id, articles, recent_filings, post_earnings, catalyst_type, confidence, edgar_failed)


def _filing_evidence(run: CatalystRun, f: SymbolFindings) -> None:
    as_of = isoformat(run.now)
    for filing in f.recent_filings[:3]:
        accession = filing.get("accession_no", "unknown")
        run.evidence.append(
            {
                "evidence_id": f"{f.ev_id}-{accession[-8:]}",
                "source": "SEC_EDGAR",
                "source_reference": f"accession:{accession}",
                "observed_at": as_of,
                "available_at": as_of,
                "description": f"{f.sym} {filing.get('form', '?')} filed {filing.get('filed_at', 'unknown')}",
            }
        )


def _earnings_item(f: SymbolFindings) -> dict[str, Any]:
    pf = f.post_earnings[0]
    return catalyst_item(
        f.sym,
        "CONFIRMED",
        "EARNINGS",
        f.ev_ids(f.post_earnings),
        f"8-K Item 2.02 (results of operations) filed {pf.get('filed_at')} "
        f"(accession {pf.get('accession_no')}) — earnings released before the session. "
        f"Observation: post-earnings gap setup. catalyst_type=EARNINGS_SURPRISE.",
        catalyst_type="EARNINGS_SURPRISE",
        catalyst_confidence=1.0,
    )


def _negative_item(f: SymbolFindings) -> dict[str, Any]:
    desc = (
        "dilutive equity offering (8-K Item 3.02 or offering news)"
        if f.catalyst_type == "OFFERING"
        else "bearish news (downgrade/miss/guidance cut/regulatory or legal setback)"
    )
    return catalyst_item(
        f.sym,
        "CONFLICTING",
        f.catalyst_type,
        f.ev_ids(f.recent_filings[:2]),
        f"catalyst_type={f.catalyst_type}: {desc}. Inference: gap-ups on this news "
        f"tend to be capped or fade — negative for a long-only ORB entry.",
        catalyst_type=f.catalyst_type,
        catalyst_confidence=f.confidence,
    )


def _positive_item(f: SymbolFindings) -> dict[str, Any]:
    desc_parts = [f"catalyst_type={f.catalyst_type}"]
    if f.confidence < 1.0:
        desc_parts.append(f"nemotron_confidence={f.confidence:.3f}")
    if f.recent_filings:
        rf = f.recent_filings[0]
        desc_parts.append(f"SEC {rf.get('form')} filed {rf.get('filed_at')} (accession {rf.get('accession_no')})")
    if f.articles:
        desc_parts.append(f"{len(f.articles)} news article(s) in past 24h")
    return catalyst_item(
        f.sym,
        "CONFIRMED",
        f.catalyst_type,
        f.ev_ids(f.recent_filings[:2]),
        ". ".join(desc_parts) + ". Observation: catalyst detected. Inference: material event possible.",
        catalyst_type=f.catalyst_type,
        catalyst_confidence=f.confidence,
    )


def _data_gap_item(f: SymbolFindings, news_failed: bool) -> dict[str, Any]:
    """Nothing found, but a source failed: absence cannot be concluded."""
    failed = [name for name, bad in (("SEC EDGAR", f.edgar_failed), ("news", news_failed)) if bad]
    return catalyst_item(
        f.sym,
        "UNKNOWN",
        None,
        [],
        f"No catalyst found in the sources that answered; {' and '.join(failed)} "
        "unavailable — a data gap, not evidence that there was no catalyst",
    )


def _none_found_item(run: CatalystRun, f: SymbolFindings) -> dict[str, Any]:
    """Absence is only as certain as the legs that were actually searched: with the news
    leg not assessed (provider not configured) a NONE_FOUND rests on SEC EDGAR alone, so
    its confidence is capped."""
    news_available = run.news.available
    news_note = "" if news_available else " (news provider not configured — news not assessed)"
    if not news_available:
        run.none_found_single_leg.append(f.sym)
    return catalyst_item(
        f.sym,
        "NONE_FOUND",
        None,
        [],
        f"No SEC filings in past {FILING_WINDOW_SESSIONS} trading days and no confirming news" + news_note,
        catalyst_type="NONE",
        catalyst_confidence=1.0 if news_available else SINGLE_LEG_NONE_CONFIDENCE,
    )


def _catalyst_for(run: CatalystRun, f: SymbolFindings) -> dict[str, Any]:
    if f.post_earnings:
        return _earnings_item(f)
    if f.catalyst_type in NEGATIVE_CATALYST_TYPES:
        return _negative_item(f)
    if f.catalyst_type in POSITIVE_CATALYST_TYPES:
        return _positive_item(f)
    if f.edgar_failed or run.news.failed:
        return _data_gap_item(f, run.news.failed)
    return _none_found_item(run, f)


def assess_symbol(run: CatalystRun, sym: str, data: dict[str, Any]) -> None:
    """Append ``sym``'s catalyst item (and its evidence / limitations) to ``run``."""
    filings = data.get("filings", [])
    # data_errors = the EDGAR request failed; available=False alone = no CIK (an answer)
    edgar_failed = bool(data.get("data_errors"))
    for err in data.get("data_errors") or []:
        run.limitations.append(f"{sym}: {err.get('message')}")
    sym_articles = run.news.by_symbol.get(sym, [])
    run.extractor_inputs[sym] = (filings, sym_articles)
    if not data.get("available", False) and not sym_articles:
        run.limitations.append(
            f"{sym}: SEC EDGAR unavailable and no news — {data.get('limitations', ['unknown error'])}"
        )
        run.catalysts.append(catalyst_item(sym, "UNKNOWN", None, [], "No data sources available"))
        return
    f = _findings(run, sym, filings, edgar_failed)
    _filing_evidence(run, f)
    run.catalysts.append(_catalyst_for(run, f))


# ── record ───────────────────────────────────────────────────────────────────


def annotate_with_extractor(
    rt: DeterministicSkillRunner,
    catalysts: list[dict[str, Any]],
    inputs: dict[str, tuple[list[dict], list[dict]]],
    as_of: datetime,
    record_id: str,
) -> dict[str, Any]:
    """Shadow LLM labels on catalyst items (adds llm_* keys only; fail open).

    Never alters status/catalyst_type/catalyst_confidence, which drive the
    deterministic ranking boost. Bounded by EXTRACTOR_BUDGET_SECONDS and the
    pipeline circuit-breaker deadline.
    """
    if rt._extractor is None:
        return {}
    from alt_agi.config import settings as _settings  # noqa: PLC0415
    from alt_agi.extractors.pipeline_hook import annotate_catalysts  # noqa: PLC0415

    budget = _settings.EXTRACTOR_BUDGET_SECONDS
    if rt._deadline is not None:
        # Leave headroom to publish the deterministic record before the breaker trips.
        budget = min(budget, max(0.0, rt._deadline - time.monotonic() - 5.0))
    try:
        return annotate_catalysts(
            rt._extractor,
            catalysts,
            inputs,
            as_of,
            record_id,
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


@dataclass
class CatalystRecordSpec:
    """The record-level inputs besides the per-symbol output in ``CatalystRun``."""

    record_id: str
    symbols: list[str]
    context: dict[str, Any]
    supersedes_id: str | None
    nemotron_used: bool
    extractor_summary: dict[str, Any] | None  # None → no extractor configured


def _catalyst_metrics(run: CatalystRun, spec: CatalystRecordSpec, counts: dict[str, int]) -> dict[str, Any]:
    shadow = spec.extractor_summary
    return {
        "symbols_researched": len(spec.symbols),
        "confirmed": counts["CONFIRMED"],
        "conflicting": counts["CONFLICTING"],
        "none_found": counts["NONE_FOUND"],
        **(
            {"llm_shadow_annotated": shadow["annotated"], "llm_shadow_runs": shadow["runs"]}
            if shadow is not None
            else {}
        ),
        **(
            {"news_shadow_annotated": run.news_shadow["annotated"], "news_shadow_differs": run.news_shadow["differs"]}
            if run.news_shadow is not None
            else {}
        ),
    }


def _catalyst_limitations(run: CatalystRun, nemotron_used: bool) -> list[str]:
    return run.limitations + [
        "DETERMINISTIC: SEC EDGAR + Marketaux news (if configured) — no LLM analysis of content",
        "EARNINGS_PROXIMITY: 4-calendar-day window is conservative; actual earnings date may differ",
        (
            "NEMOTRON_DECISION: catalyst_type classified by Nemotron 3.5 Decision; "
            "confidence scores in catalyst_confidence field"
        )
        if nemotron_used
        else (
            "KEYWORD_MATCH: catalyst_type classification uses keyword matching, not semantic NLP; "
            "set ALT_AGI_PIPELINE_NEMOTRON_URL for Decision model classification"
        ),
        "NEWS_OPTIONAL: Marketaux news requires ALT_AGI_MARKETAUX_API_TOKEN; absent → EDGAR only",
    ]


def build_catalyst_record(run: CatalystRun, spec: CatalystRecordSpec) -> dict[str, Any]:
    """The CatalystAssessment record (pure)."""
    catalysts = run.catalysts
    counts = {s: sum(1 for c in catalysts if c["status"] == s) for s in ("CONFIRMED", "CONFLICTING", "NONE_FOUND")}
    return {
        "intelligence_id": spec.record_id,
        "supersedes_id": spec.supersedes_id,
        "producer_run_id": producer_run_id(run.session_date),
        "skill_name": "catalyst-research",
        "skill_version": "1.0.0",
        "model_id": "nemotron-assisted" if spec.nemotron_used else "deterministic",
        "context": spec.context,
        "input_snapshot_ids": [],
        "as_of": isoformat(run.now),
        "valid_until": isoformat(run.now + timedelta(hours=4)),
        "status": "COMPLETE" if any(c["status"] != "UNKNOWN" for c in catalysts) else "INSUFFICIENT_DATA",
        "evidence": run.evidence,
        "findings": [
            {
                "finding": f"{sym}: {next((c['status'] for c in catalysts if c['symbol'] == sym), 'UNKNOWN')}",
                "evidence_ids": [],
            }
            for sym in spec.symbols
        ],
        "metrics": _catalyst_metrics(run, spec, counts),
        "typed_output": {"catalysts": catalysts},
        "typed_output_type": "CatalystAssessment",
        "summary": (
            f"Deterministic catalyst research for {len(spec.symbols)} symbols. "
            f"CONFIRMED: {counts['CONFIRMED']}, "
            f"CONFLICTING (earnings proximity): {counts['CONFLICTING']}, "
            f"NONE_FOUND: {counts['NONE_FOUND']}. "
            f"Source: SEC EDGAR 8-K/10-Q (past {FILING_WINDOW_SESSIONS} trading days). "
            f"Keyword classification (deterministic; agent-tier reviews are advisory only)."
        ),
        "limitations": _catalyst_limitations(run, spec.nemotron_used),
    }


# ── skill ────────────────────────────────────────────────────────────────────


def run_catalyst_research(rt: DeterministicSkillRunner, symbols: list[str]) -> dict[str, Any]:
    """Deterministic catalyst research using SEC EDGAR filings (+ news when configured).

    8-K Item 2.02 accepted between the prior close and the open → CONFIRMED EARNINGS.
    Offering / bearish news → CONFLICTING. No LLM — classifies from filing items,
    recency and keywords (Nemotron Decision when configured).
    """
    logger.info("pipeline: running catalyst-research symbols=%s session=%s", symbols, rt._session_date)
    now = rt.now()
    done, supersedes_id = _prior_catalysts(rt, symbols)
    if done is not None:
        return done
    symbol_data = fetch_filings(rt, symbols)
    session_dt = datetime.strptime(rt._session_date, SESSION_DATE_FMT).replace(tzinfo=UTC)
    news = fetch_news(symbols, session_dt)
    run = CatalystRun(
        rt._session_date, session_dt, now, news, rt._nemotron, rt._nemotron_threshold, limitations=news.limitations
    )
    for sym in symbols:
        assess_symbol(run, sym, symbol_data.get(sym, {}))
    if run.none_found_single_leg:
        run.limitations.append(
            f"NEWS_NOT_ASSESSED: NONE_FOUND for {', '.join(sorted(run.none_found_single_leg))} rests "
            f"on SEC EDGAR only (no news provider) — catalyst_confidence capped at "
            f"{SINGLE_LEG_NONE_CONFIDENCE}"
        )
    symbols_digest = hashlib.sha256(",".join(sorted(symbols)).encode()).hexdigest()[:12]
    record_id = intel_id(
        "catalyst-research", rt._session_date, f"{strategy_tag(rt._ctx.get('strategy_id'))}-{symbols_digest}"
    )
    if not news.available or news.failed:
        shadow = fetch_shadow_news(rt, symbols, session_dt, now)
        if shadow is not None:
            by_symbol, shadow_limitations = shadow
            run.news_shadow = annotate_news_shadow(run, symbol_data, by_symbol)
            run.limitations.extend(shadow_limitations)
            run.limitations.append(
                "NEWS_SHADOW: news_shadow_* fields classify the Yahoo headline RSS fallback with the "
                "filings; NOT used for status, catalyst_type or ranking boost until promoted"
            )
    extractor_summary = rt._annotate_with_extractor(run.catalysts, run.extractor_inputs, now, record_id)
    run.limitations.extend(extractor_summary.get("limitations", []))
    spec = CatalystRecordSpec(
        record_id=record_id,
        symbols=symbols,
        context=rt._ctx,
        supersedes_id=supersedes_id,
        nemotron_used=bool(rt._nemotron and rt._nemotron.available()),
        extractor_summary=extractor_summary if rt._extractor is not None else None,
    )
    record = build_catalyst_record(run, spec)
    result = rt._publish_fixed_id(record)
    logger.info("pipeline: catalyst-research published session=%s created=%s", rt._session_date, result.get("created"))
    return rt._stored(result, record)
