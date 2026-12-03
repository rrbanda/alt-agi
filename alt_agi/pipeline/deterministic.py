"""Deterministic skill implementations for the autonomous pipeline.

These run without an LLM. They produce intelligence records that can later be
superseded by Hermes if LLM enhancement is enabled (PIPELINE_HERMES_URL).

All functions call alt-agi's own REST API internally — they are not shortcuts
that bypass validation. This means provenance, idempotency, and evidence chains
are enforced identically to agent-published records.
"""
from __future__ import annotations

import hashlib
import json
import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from typing import Any

import httpx

logger = logging.getLogger(__name__)

_SESSION_DATE_FMT = "%Y-%m-%d"


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


# Catalyst boost by type — higher boost for stronger catalysts.
# Applied in run_opportunity_ranking() to influence contextual_rank.
CATALYST_BOOST_BY_TYPE: dict[str, float] = {
    "EARNINGS_SURPRISE": 0.25,
    "REGULATORY_EVENT":  0.20,
    "ANALYST_ACTION":    0.15,
    "NEWS_ONLY":         0.10,
    "FILING_ONLY":       0.08,
    "SECTOR_CATALYST":   0.05,
    "NONE":              0.00,
}


def _classify_catalyst_type(
    filings: list[dict],
    articles: list[dict],
    session_dt: datetime,
) -> str:
    """Classify the catalyst type from SEC filings and news articles.

    Returns one of:
    - EARNINGS_SURPRISE  — 8-K earnings filing within 2 days AND news confirming
    - ANALYST_ACTION     — news mentions upgrade/downgrade/initiation/price target
    - REGULATORY_EVENT   — FDA, SEC enforcement, merger clearance
    - SECTOR_CATALYST    — sector/macro news (ETF, index, macro)
    - FILING_ONLY        — SEC filing present but no confirming news
    - NEWS_ONLY          — news present but no SEC filing
    - NONE               — no detectable catalyst
    """
    has_recent_filing = any(
        f.get("form") == "8-K" and f.get("filed_at")
        and abs(
            (datetime.strptime(f["filed_at"], _SESSION_DATE_FMT).replace(tzinfo=timezone.utc)
             - session_dt).days
        ) <= 2
        for f in filings
    )

    if not articles:
        return "FILING_ONLY" if has_recent_filing else "NONE"

    all_text = " ".join(
        ((a.get("title") or "") + " " + (a.get("description") or "")).lower()
        for a in articles
    )

    analyst_keywords = ["upgrade", "downgrade", "initiat", "overweight", "buy rating",
                        "price target", "pt raised", "pt cut", "outperform", "analyst"]
    regulatory_keywords = ["fda", "approval", "clearance", "merger", "acquisition",
                           "sec investigation", "subpoena", "antitrust"]
    earnings_keywords = ["earnings", "eps", "revenue", "beats", "misses", "guidance",
                         "quarterly", "results", "profit", "loss"]
    sector_keywords = ["etf", "sector", "index", "macro", "fed", "inflation", "rate"]

    if any(k in all_text for k in regulatory_keywords):
        return "REGULATORY_EVENT"
    if any(k in all_text for k in analyst_keywords):
        return "ANALYST_ACTION"
    if has_recent_filing or any(k in all_text for k in earnings_keywords):
        return "EARNINGS_SURPRISE" if has_recent_filing else "NEWS_ONLY"
    if any(k in all_text for k in sector_keywords):
        return "SECTOR_CATALYST"
    if articles:
        return "NEWS_ONLY"
    return "NONE"


def _isoformat(dt: datetime) -> str:
    return dt.isoformat()


def _intel_id(skill: str, session_date: str, suffix: str = "") -> str:
    base = f"{skill}-{session_date}"
    if suffix:
        base = f"{base}-{suffix}"
    return base


class DeterministicSkillRunner:
    """Runs the three-skill pipeline deterministically against alt-agi's own API."""

    def __init__(
        self,
        base_url: str,
        token: str,
        strategy_context: dict[str, Any],
        session_date: str,
        timeout: float = 30.0,
    ) -> None:
        self._base = base_url.rstrip("/")
        self._headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        self._ctx = strategy_context
        self._session_date = session_date
        self._timeout = timeout

    def _get(self, path: str, params: dict | None = None) -> dict[str, Any]:
        url = f"{self._base}{path}"
        resp = httpx.get(url, headers=self._headers, params=params or {}, timeout=self._timeout)
        resp.raise_for_status()
        return resp.json()

    def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        url = f"{self._base}{path}"
        resp = httpx.post(url, headers=self._headers, json=body, timeout=self._timeout)
        resp.raise_for_status()
        return resp.json()

    # ── Market regime ──────────────────────────────────────────────────────────

    def run_market_regime(self) -> dict[str, Any]:
        """Deterministic market regime assessment from Yahoo Finance data."""
        logger.info("pipeline: running market-regime session=%s", self._session_date)
        now = _now_utc()

        # Idempotency check
        existing = self._get("/v1/intelligence", params={
            "typed_output_type": "MarketRegimeAssessment",
            "strategy_id": self._ctx["strategy_id"],
            "session_date": self._session_date,
            "exclude_expired": "true",
            "exclude_fixtures": "true",
            "limit": "1",
        })
        if existing.get("items"):
            logger.info("pipeline: market-regime already exists session=%s", self._session_date)
            return {"created": False, "existing": existing["items"][0]}

        # Fetch SPY regime inputs from Yahoo Finance
        regime_inputs = self._get("/v1/market-data/regime-inputs", params={"days": "10"})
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
            analytics = self._post("/v1/analytics/market", payload)
        else:
            limitations.append("SPY data unavailable — Yahoo Finance not reachable")

        direction, structure, volatility = _classify_regime(analytics, regime_inputs)
        status = "COMPLETE" if spy_available else "INSUFFICIENT_DATA"
        evidence_id = f"ev-regime-yahoo-{self._session_date}"
        as_of = _isoformat(now)
        valid_until = _isoformat(now + timedelta(hours=4))

        record = {
            "intelligence_id": _intel_id("market-regime", self._session_date),
            "producer_run_id": f"pipeline-runner-{self._session_date}",
            "skill_name": "market-regime",
            "skill_version": "1.0.0",
            "model_id": "deterministic",
            "context": self._ctx,
            "input_snapshot_ids": [],
            "as_of": as_of,
            "valid_until": valid_until,
            "status": status,
            "evidence": [{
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
                "content_digest": hashlib.sha256(
                    json.dumps(analytics, sort_keys=True).encode()
                ).hexdigest()[:16],
            }],
            "findings": [
                {
                    "finding": (
                        f"direction={direction} (observation: breadth+gap+SMA signals, "
                        f"inference: classified per threshold table)"
                    ),
                    "evidence_ids": [evidence_id],
                },
                {
                    "finding": (
                        f"structure={structure} (observation: intraday consistency ratio, "
                        f"inference: TRENDING if ratio>=0.65)"
                    ),
                    "evidence_ids": [evidence_id],
                },
                {
                    "finding": (
                        f"volatility={volatility} (observation: SPY 10-day realized vol, "
                        f"inference: LOW<0.12, NORMAL 0.12-0.25, HIGH>0.25)"
                    ),
                    "evidence_ids": [evidence_id],
                },
            ],
            "metrics": analytics,
            "typed_output": {
                "direction": direction,
                "structure": structure,
                "volatility": volatility,
                "methodology_id": "market-regime-deterministic-v1",
                "methodology_version": "1.0.0",
                "observation_window_days": 10,
                "quantitative_features": analytics,
                "evidence_ids": [evidence_id],
            },
            "typed_output_type": "MarketRegimeAssessment",
            "summary": (
                f"Deterministic market regime: {direction} {structure} with {volatility} volatility. "
                f"SPY data: {'available' if spy_available else 'UNAVAILABLE'}. "
                f"Window: 10 confirmed daily closes through "
                f"{regime_inputs.get('spy_latest_date', 'unknown')}. "
                f"These are observations; whether regime persists into today's session is an inference."
            ),
            "limitations": limitations + [
                "DETERMINISTIC: no LLM reasoning applied — Hermes may supersede this record",
                "WINDOW: 10-day realized vol; intraday conditions may differ from daily regime",
                "TIMING: pre-session estimate — opening gap not yet confirmed from live OR data",
            ],
        }

        result = self._post("/v1/intelligence", record)
        logger.info(
            "pipeline: market-regime published session=%s created=%s",
            self._session_date, result.get("created"),
        )
        return result

    # ── Catalyst research ──────────────────────────────────────────────────────

    def run_catalyst_research(self, symbols: list[str]) -> dict[str, Any]:
        """Deterministic catalyst research using SEC EDGAR filings.

        Earnings proximity rule: 8-K within 2 trading days → CONFLICTING.
        No LLM — classifies purely from filing type and recency.
        """
        logger.info(
            "pipeline: running catalyst-research symbols=%s session=%s",
            symbols, self._session_date,
        )
        now = _now_utc()

        existing = self._get("/v1/intelligence", params={
            "typed_output_type": "CatalystAssessment",
            "strategy_id": self._ctx["strategy_id"],
            "session_date": self._session_date,
            "exclude_expired": "true",
            "limit": "1",
        })
        if existing.get("items"):
            logger.info("pipeline: catalyst-research already exists session=%s", self._session_date)
            return {"created": False, "existing": existing["items"][0]}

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
                    symbol_data[sym] = {
                        "available": False,
                        "filings": [],
                        "limitations": [str(exc)],
                    }

        session_dt = datetime.strptime(
            self._session_date, _SESSION_DATE_FMT
        ).replace(tzinfo=timezone.utc)
        evidence: list[dict] = []
        catalysts: list[dict] = []
        limitations: list[str] = []

        # Fetch news from Marketaux (optional — no-op if MARKETAUX_API_TOKEN not set)
        from alt_agi.adapters.marketaux import MarketauxAdapter
        news_adapter = MarketauxAdapter()
        published_after_dt = session_dt - timedelta(hours=24)
        news_result = news_adapter.news_for_symbols_sync(
            symbols, max_articles=20, published_after=published_after_dt
        )
        news_available = news_result.get("available", False)
        if not news_available and news_result.get("limitations"):
            limitations.extend(news_result["limitations"])

        # Build per-symbol news lookup: symbol → list of articles
        sym_set = set(symbols)
        news_by_symbol: dict[str, list[dict]] = {}
        for article in news_result.get("articles", []):
            for art_sym in article.get("symbols", []):
                if art_sym in sym_set:
                    news_by_symbol.setdefault(art_sym, []).append(article)

        for sym in symbols:
            data = symbol_data.get(sym, {})
            filings = data.get("filings", [])
            edgar_available = data.get("available", False)
            sym_articles = news_by_symbol.get(sym, [])

            if not edgar_available and not sym_articles:
                limitations.append(
                    f"{sym}: SEC EDGAR unavailable and no news — {data.get('limitations', ['unknown error'])}"
                )
                catalysts.append(_catalyst_item(sym, "UNKNOWN", None, [], "No data sources available"))
                continue

            # Earnings proximity rule: 8-K within 2 trading days
            earnings_filings = [
                f for f in filings
                if f.get("form") == "8-K"
                and f.get("filed_at")
                and abs(
                    (
                        datetime.strptime(f["filed_at"], "%Y-%m-%d").replace(tzinfo=timezone.utc)
                        - session_dt
                    ).days
                ) <= 2
            ]

            recent_filings = [
                f for f in filings
                if f.get("filed_at")
                and 0 <= (
                    session_dt
                    - datetime.strptime(f["filed_at"], "%Y-%m-%d").replace(tzinfo=timezone.utc)
                ).days <= 5
            ]

            # Classify catalyst type using both EDGAR filings and news articles
            catalyst_type = _classify_catalyst_type(filings, sym_articles, session_dt)

            ev_id = f"ev-edgar-{sym.lower()}-{self._session_date}"
            as_of = _isoformat(now)
            for f in recent_filings[:3]:
                accession = f.get("accession_no", "unknown")
                evidence.append({
                    "evidence_id": f"{ev_id}-{accession[-8:]}",
                    "source": "SEC_EDGAR",
                    "source_reference": f"accession:{accession}",
                    "observed_at": as_of,
                    "available_at": as_of,
                    "description": f"{sym} {f.get('form', '?')} filed {f.get('filed_at', 'unknown')}",
                })

            if earnings_filings:
                ev_ids = [
                    f"{ev_id}-{f.get('accession_no', 'unknown')[-8:]}"
                    for f in earnings_filings
                ]
                ef = earnings_filings[0]
                catalysts.append(_catalyst_item(
                    sym, "CONFLICTING", "EARNINGS", ev_ids,
                    f"8-K earnings filing within 2 trading days of session — ORB signal "
                    f"invalidated per earnings proximity rule (inference). "
                    f"Filing: {ef.get('accession_no')} filed {ef.get('filed_at')}. "
                    f"catalyst_type={catalyst_type}.",
                    catalyst_type=catalyst_type,
                ))
            elif catalyst_type in ("EARNINGS_SURPRISE", "ANALYST_ACTION", "REGULATORY_EVENT",
                                   "NEWS_ONLY", "FILING_ONLY", "SECTOR_CATALYST"):
                desc_parts = [f"catalyst_type={catalyst_type}"]
                if recent_filings:
                    rf = recent_filings[0]
                    desc_parts.append(
                        f"SEC {rf.get('form')} filed {rf.get('filed_at')} "
                        f"(accession {rf.get('accession_no')})"
                    )
                if sym_articles:
                    desc_parts.append(f"{len(sym_articles)} news article(s) in past 24h")
                ev_ids = [
                    f"{ev_id}-{f.get('accession_no', 'unknown')[-8:]}"
                    for f in recent_filings[:2]
                ]
                catalysts.append(_catalyst_item(
                    sym, "CONFIRMED", catalyst_type, ev_ids,
                    ". ".join(desc_parts) + ". Observation: catalyst detected. Inference: material event possible.",
                    catalyst_type=catalyst_type,
                ))
            else:
                catalysts.append(_catalyst_item(
                    sym, "NONE_FOUND", None, [],
                    "No SEC filings in past 5 trading days and no confirming news",
                    catalyst_type="NONE",
                ))

        intel_id = _intel_id("catalyst-research", self._session_date)
        as_of = _isoformat(now)
        valid_until = _isoformat(now + timedelta(hours=4))

        n_confirmed = sum(1 for c in catalysts if c["status"] == "CONFIRMED")
        n_conflicting = sum(1 for c in catalysts if c["status"] == "CONFLICTING")
        n_none = sum(1 for c in catalysts if c["status"] == "NONE_FOUND")

        record = {
            "intelligence_id": intel_id,
            "producer_run_id": f"pipeline-runner-{self._session_date}",
            "skill_name": "catalyst-research",
            "skill_version": "1.0.0",
            "model_id": "deterministic",
            "context": self._ctx,
            "input_snapshot_ids": [],
            "as_of": as_of,
            "valid_until": valid_until,
            "status": (
                "COMPLETE"
                if any(c["status"] != "UNKNOWN" for c in catalysts)
                else "INSUFFICIENT_DATA"
            ),
            "evidence": evidence,
            "findings": [
                {
                    "finding": (
                        f"{sym}: "
                        f"{next((c['status'] for c in catalysts if c['symbol'] == sym), 'UNKNOWN')}"
                    ),
                    "evidence_ids": [],
                }
                for sym in symbols
            ],
            "metrics": {
                "symbols_researched": len(symbols),
                "confirmed": n_confirmed,
                "conflicting": n_conflicting,
                "none_found": n_none,
            },
            "typed_output": {"catalysts": catalysts},
            "typed_output_type": "CatalystAssessment",
            "summary": (
                f"Deterministic catalyst research for {len(symbols)} symbols. "
                f"CONFIRMED: {n_confirmed}, "
                f"CONFLICTING (earnings proximity): {n_conflicting}, "
                f"NONE_FOUND: {n_none}. "
                f"Source: SEC EDGAR 8-K/10-Q (past 5 days). "
                f"No LLM applied — Hermes may supersede."
            ),
            "limitations": limitations + [
                "DETERMINISTIC: SEC EDGAR + Marketaux news (if configured) — no LLM analysis of content",
                "EARNINGS_PROXIMITY: 2-trading-day window is conservative; actual earnings date may differ",
                "KEYWORD_MATCH: catalyst_type classification uses keyword matching, not semantic NLP",
                "NEWS_OPTIONAL: Marketaux news requires ALT_AGI_MARKETAUX_API_TOKEN; absent → EDGAR only",
            ],
        }

        result = self._post("/v1/intelligence", record)
        logger.info(
            "pipeline: catalyst-research published session=%s created=%s",
            self._session_date, result.get("created"),
        )
        return result

    # ── Opportunity ranking ────────────────────────────────────────────────────

    def run_opportunity_ranking(
        self,
        candidates_snapshot: dict[str, Any],
        regime_record: dict[str, Any] | None,
        catalyst_record: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """Deterministic opportunity ranking using analytics/ranking endpoint."""
        logger.info("pipeline: running opportunity-ranking session=%s", self._session_date)
        now = _now_utc()

        snap_id = candidates_snapshot["snapshot_id"]
        content_digest = candidates_snapshot.get("content_digest", "")

        # Idempotency: check for existing ranking matching this snapshot digest
        existing = self._get("/v1/intelligence", params={
            "typed_output_type": "CandidateRanking",
            "strategy_id": self._ctx["strategy_id"],
            "session_date": self._session_date,
            "exclude_expired": "true",
            "limit": "5",
        })
        for rec in existing.get("items", []):
            existing_digest = (rec.get("typed_output") or {}).get("candidate_content_digest", "")
            if existing_digest == content_digest:
                logger.info(
                    "pipeline: ranking already exists for digest=%s", content_digest[:12]
                )
                return {"created": False, "existing": rec}

        # Extract candidates from snapshot payload
        payload = candidates_snapshot.get("payload", {})
        raw_candidates = payload.get("candidates", [])
        if not raw_candidates:
            logger.warning("pipeline: no candidates in snapshot %s", snap_id)
            return {"created": False, "reason": "no_candidates"}

        # Build catalyst boosts from CatalystAssessment — type-aware, negative for CONFLICTING
        catalyst_boosts: dict[str, float] = {}
        catalyst_evidence_ids: dict[str, list[str]] = {}
        if catalyst_record and catalyst_record.get("typed_output"):
            for item in catalyst_record["typed_output"].get("catalysts", []):
                sym = item.get("symbol", "")
                status = item.get("status", "NONE_FOUND")
                ctype = item.get("catalyst_type", "NONE")
                if status == "CONFIRMED":
                    boost = CATALYST_BOOST_BY_TYPE.get(ctype, 0.10)
                    catalyst_boosts[sym] = boost
                    catalyst_evidence_ids[sym] = item.get("evidence_ids", [])
                elif status == "UNVERIFIED":
                    catalyst_boosts[sym] = 0.05
                    catalyst_evidence_ids[sym] = item.get("evidence_ids", [])
                elif status == "CONFLICTING":
                    catalyst_boosts[sym] = -0.10  # earnings proximity — ORB signal invalidated

        # Enrich eligible candidates with catalyst_boost
        enriched = [
            {**c, "catalyst_boost": catalyst_boosts.get(c.get("symbol", ""), 0.0)}
            for c in raw_candidates
            if c.get("static_eligible", True)
        ]

        if not enriched:
            logger.warning("pipeline: no eligible candidates after filtering snap=%s", snap_id)
            return {"created": False, "reason": "no_eligible_candidates"}

        ranking_resp = self._post("/v1/analytics/ranking", {
            "candidates": enriched,
            "weights": {
                "relative_volume": "1.0",
                "or_volume": "0.5",
                "atr_inverted": "0.3",
                "catalyst_boost": "0.2",
            },
        })

        raw_rankings = ranking_resp.get("rankings", [])
        n_ranked = len(raw_rankings)
        # Assign tier so the intelligence record is self-contained for the dashboard.
        # Gate threshold: top 50% by contextual_rank = approved, bottom 50% = doubtful.
        # Matches the ALT_AGI_GATE_THRESHOLD=0.50 default in alt-backend's
        # IntelligenceConsumer — both sides must use the same fraction.
        _gate_threshold = 0.50
        rankings = [
            {
                "symbol": r.get("symbol", ""),
                "baseline_rank": r.get("baseline_rank", 0),
                "contextual_rank": r.get("contextual_rank", 0),
                "tier": (
                    "approved"
                    if n_ranked > 0 and r.get("contextual_rank", n_ranked) / n_ranked <= _gate_threshold
                    else "doubtful"
                ),
                "feature_contributions": r.get("feature_contributions", {}),
                "evidence_ids": catalyst_evidence_ids.get(r.get("symbol", ""), []),
            }
            for r in raw_rankings
        ]

        expected = len(enriched)
        actual = len(rankings)
        if actual == expected and actual > 0:
            completeness = "COMPLETE"
        elif actual > 0:
            completeness = "PARTIAL"
        else:
            completeness = "INSUFFICIENT"

        # Evidence chain
        as_of = _isoformat(now)
        evidence: list[dict] = [{
            "evidence_id": f"ev-candidates-{self._session_date}",
            "source": "candidates-snapshot",
            "source_reference": snap_id,
            "observed_at": as_of,
            "available_at": as_of,
            "description": f"Frozen CANDIDATES snapshot {snap_id} with {len(raw_candidates)} symbols",
            "content_digest": content_digest[:16] if content_digest else None,
        }]
        if regime_record:
            evidence.append({
                "evidence_id": f"ev-regime-{self._session_date}",
                "source": "market-regime-intelligence",
                "source_reference": regime_record.get("intelligence_id", ""),
                "observed_at": as_of,
                "available_at": as_of,
                "description": "MarketRegimeAssessment used for context (not currently weighted in ranking)",
            })
        if catalyst_record:
            evidence.append({
                "evidence_id": f"ev-catalyst-{self._session_date}",
                "source": "catalyst-research-intelligence",
                "source_reference": catalyst_record.get("intelligence_id", ""),
                "observed_at": as_of,
                "available_at": as_of,
                "description": f"CatalystAssessment provided boosts for {len(catalyst_boosts)} symbols",
            })

        boosted_syms = [s for s, b in catalyst_boosts.items() if b > 0]
        conflicting_syms = []
        if catalyst_record and catalyst_record.get("typed_output"):
            conflicting_syms = [
                item["symbol"]
                for item in catalyst_record["typed_output"].get("catalysts", [])
                if item.get("status") == "CONFLICTING"
            ]

        # CandidateRanking is based on data frozen at 09:35 ET — it does not change
        # during the session. Set valid_until to 16:30 ET EOD so the gate remains
        # active for the full trading day, not just the first 4 hours.
        try:
            from zoneinfo import ZoneInfo
            _et_tz = ZoneInfo("America/New_York")
            session_dt = datetime.strptime(self._session_date, _SESSION_DATE_FMT)
            session_eod = session_dt.replace(hour=16, minute=30, tzinfo=_et_tz)
            valid_until = _isoformat(session_eod.astimezone(timezone.utc))
        except Exception:
            valid_until = _isoformat(now + timedelta(hours=8))  # safe fallback

        record = {
            "intelligence_id": _intel_id("opportunity-ranking", self._session_date),
            "producer_run_id": f"pipeline-runner-{self._session_date}",
            "skill_name": "opportunity-ranking",
            "skill_version": "1.0.0",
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
                        f"Ranked {actual} of {expected} eligible candidates. "
                        f"completeness={completeness}."
                    ),
                    "evidence_ids": [f"ev-candidates-{self._session_date}"],
                },
                {
                    "finding": (
                        f"Catalyst boosts applied to {len(boosted_syms)} symbols: {boosted_syms}. "
                        f"Inference: these rank higher than pure quantitative order."
                    ),
                    "evidence_ids": [f"ev-catalyst-{self._session_date}"] if catalyst_record else [],
                },
                {
                    "finding": (
                        f"Earnings proximity (CONFLICTING) for {len(conflicting_syms)} symbols: "
                        f"{conflicting_syms}. Inference: ORB signal invalidated for these."
                    ),
                    "evidence_ids": [],
                },
            ],
            "metrics": {
                "total_candidates": len(raw_candidates),
                "eligible_candidates": expected,
                "ranked_candidates": actual,
                "catalyst_boosted": len(boosted_syms),
                "earnings_conflicting": len(conflicting_syms),
                "completeness": completeness,
            },
            "typed_output": {
                "candidate_snapshot_id": snap_id,
                "candidate_content_digest": content_digest,
                "ranking_method_id": "deterministic-weighted-v1",
                "ranking_method_version": "1.0.0",
                "feature_definition_version": "1.0.0",
                "completeness": completeness,
                "rankings": rankings,
            },
            "typed_output_type": "CandidateRanking",
            "summary": (
                f"Deterministic ranking: {actual} candidates ranked. "
                f"Top 3: {', '.join(r['symbol'] for r in rankings[:3]) if rankings else 'none'}. "
                f"Catalyst boosts: {boosted_syms}. Earnings conflicts: {conflicting_syms}. "
                f"Weights are fixture defaults — no validated experiment backing. "
                f"Hermes may supersede with LLM-enhanced analysis."
            ),
            "limitations": [
                "DETERMINISTIC: ranking weights {relative_volume:1.0, or_volume:0.5, atr_inverted:0.3, catalyst_boost:0.2} are fixture defaults with no validated experiment backing",
                "NO_LLM: catalyst classification uses SEC EDGAR filings + Marketaux news (if configured); no content analysis beyond keyword matching",
                "WINDOW_RISK: intelligence valid_until is set to 16:30 ET session EOD; gate active for full trading session",
            ],
        }

        result = self._post("/v1/intelligence", record)
        logger.info(
            "pipeline: opportunity-ranking published session=%s created=%s completeness=%s",
            self._session_date, result.get("created"), completeness,
        )
        return result

    # ── Pre-market scanner ────────────────────────────────────────────────────

    def run_premarket_scan(
        self,
        min_gap_pct: float = 1.5,
        min_price: float = 5.0,
        min_volume: int = 300_000,
        limit: int = 200,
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

        # Idempotency check — avoid re-running if already published today
        existing = self._get("/v1/intelligence", params={
            "typed_output_type": "PremktScanResult",
            "strategy_id": self._ctx.get("strategy_id", ""),
            "session_date": self._session_date,
            "exclude_expired": "true",
            "limit": "1",
        })
        if existing.get("items"):
            logger.info("pipeline: premarket-scan already exists session=%s", self._session_date)
            return {"created": False, "existing": existing["items"][0]}

        # Import inline to avoid circular imports and keep the dependency optional
        from alt_agi.adapters.tradingview_screener import _run_scan_sync  # noqa: PLC0415
        scan_result = _run_scan_sync(
            min_gap_pct=min_gap_pct,
            min_rvol=1.0,       # low threshold — final RVOL filter applied at 09:35 via REST
            min_price=min_price,
            min_volume=min_volume,
            limit=limit,
            exchanges=["NASDAQ", "NYSE", "AMEX"],
        )

        tv_available = scan_result.get("available", False)
        candidates: list[dict[str, Any]] = []
        limitations: list[str] = list(scan_result.get("limitations", []))

        if tv_available:
            for i, row in enumerate(scan_result.get("results", []), start=1):
                sym = row.get("symbol")
                if not sym:
                    continue
                candidates.append({
                    "symbol": sym,
                    "rank": i,
                    "gap_pct": row.get("gap_pct"),
                    "premarket_change_pct": row.get("premarket_change_pct"),
                    "relative_volume": row.get("relative_volume"),
                    "close": row.get("close"),
                    "atr": row.get("atr"),
                    "market_cap": row.get("market_cap"),
                    "avg_volume_10d": row.get("avg_volume_10d"),
                    "static_eligible": True,  # alt-backend uses this field to filter eligible candidates
                })
        else:
            limitations.append(
                "TradingView scan unavailable — alt-backend will use ADV-based universe fallback"
            )

        status = "COMPLETE" if tv_available and candidates else "INSUFFICIENT_DATA"

        # valid_until = 16:30 ET on session date (full trading session coverage)
        try:
            from zoneinfo import ZoneInfo as _ZoneInfo  # noqa: PLC0415
            _et = _ZoneInfo("America/New_York")
            _sess_dt = datetime.strptime(self._session_date, _SESSION_DATE_FMT)
            _session_eod = _sess_dt.replace(hour=16, minute=30, tzinfo=_et)
            valid_until = _isoformat(_session_eod.astimezone(timezone.utc))
        except Exception:
            valid_until = _isoformat(now + timedelta(hours=10))  # safe fallback

        as_of = _isoformat(now)
        record = {
            "intelligence_id": _intel_id("premarket-scan", self._session_date),
            "producer_run_id": f"pipeline-runner-{self._session_date}",
            "skill_name": "premarket-scan",
            "skill_version": "1.0.0",
            "model_id": "deterministic",
            "context": self._ctx,
            "input_snapshot_ids": [],
            "as_of": as_of,
            "valid_until": valid_until,
            "status": status,
            "evidence": [{
                "evidence_id": f"ev-premarket-scan-{self._session_date}",
                "source": "tradingview-screener",
                "source_reference": "public-scanner-api",
                "observed_at": as_of,
                "available_at": as_of,
                "description": (
                    f"TradingView gap scanner: {len(candidates)} candidates "
                    f"gapping ≥{min_gap_pct}% with min_price=${min_price}, "
                    f"min_volume={min_volume:,}"
                ),
            }],
            "findings": [{
                "finding": (
                    f"Pre-market scan found {len(candidates)} candidates "
                    f"({'TradingView available' if tv_available else 'TradingView unavailable'})."
                ),
                "evidence_ids": [f"ev-premarket-scan-{self._session_date}"],
            }],
            "metrics": {
                "total_candidates": len(candidates),
                "tv_available": tv_available,
                "min_gap_pct": min_gap_pct,
                "min_price": min_price,
                "min_volume": min_volume,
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
            self._session_date, len(candidates), status,
        )
        return result


def _classify_regime(
    analytics: dict[str, Any],
    regime_inputs: dict[str, Any],
) -> tuple[str, str, str]:
    """Classify direction/structure/volatility from analytics output.

    Rules from market-regime SKILL.md:
    - volatility: SPY realized vol < 0.12 → LOW; 0.12-0.25 → NORMAL; > 0.25 → HIGH
                  VIX > 25 overrides toward HIGH
    - direction:  opening_gap > +0.01 → BULLISH; < -0.01 → BEARISH
                  breadth.ad_ratio > 2.0 → BULLISH; < 0.5 → BEARISH
                  spy_above_sma_200=True → BULLISH; False → BEARISH
                  Majority vote; < 2 signals or tie → UNKNOWN / NEUTRAL
    - structure:  intraday_trend.consistency_ratio >= 0.65 → TRENDING; else RANGING
                  no intraday data → UNKNOWN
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
            if gap > Decimal("0.01"):
                signals.append("BULLISH")
            elif gap < Decimal("-0.01"):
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

    # Structure
    intraday = analytics.get("intraday_trend", {})
    structure = "UNKNOWN"
    if isinstance(intraday, dict) and intraday:
        try:
            cr = Decimal(str(intraday.get("consistency_ratio", 0)))
            structure = "TRENDING" if cr >= Decimal("0.65") else "RANGING"
        except Exception:
            pass

    return direction, structure, volatility


def _catalyst_item(
    symbol: str,
    status: str,
    category: str | None,
    evidence_ids: list[str],
    factual_summary: str,
    catalyst_type: str = "NONE",
) -> dict[str, Any]:
    return {
        "symbol": symbol,
        "status": status,
        "category": category,
        "catalyst_type": catalyst_type,
        "publication_time": None,
        "availability_time": None,
        "source_reference": "SEC_EDGAR",
        "factual_summary": factual_summary,
        "evidence_ids": evidence_ids,
    }
