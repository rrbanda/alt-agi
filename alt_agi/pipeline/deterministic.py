"""Deterministic skill implementations for the autonomous pipeline — the facade.

These run without an LLM — math-only analytics over public data and alt-agi's own use
cases. They produce Tier 1 intelligence records (the decision of record); the agent tier
writes advisory records that never supersede them.

The skills live in ``alt_agi.pipeline.skills`` (one module per skill, each
``fetch → compute (pure) → publish``). ``DeterministicSkillRunner`` keeps its public
methods and owns the runtime the skills call back into: scope, clock (``now`` →
``_now_utc``, which tests freeze), transport (``_get`` / ``_post``: HTTP or in-process,
``ALT_AGI_PIPELINE_TRANSPORT``), the circuit breaker and the optional Nemotron / extractor.
Every write goes through the same validation, provenance, idempotency, isolation and
supersession rules as any other producer's.

The module-level names below are re-exported for back-compat (tests, extractors).
"""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime
from typing import Any

import httpx  # noqa: F401  (tests patch deterministic.httpx.get / .post)

from alt_agi.pipeline.skills import catalyst as _catalyst
from alt_agi.pipeline.skills import common as _common
from alt_agi.pipeline.skills import eligibility as _eligibility
from alt_agi.pipeline.skills import event_calendar as _event_calendar
from alt_agi.pipeline.skills import halts as _halts
from alt_agi.pipeline.skills import premarket as _premarket
from alt_agi.pipeline.skills import ranking as _ranking
from alt_agi.pipeline.skills import regime as _regime
from alt_agi.pipeline.skills.catalyst import _CATALYST_TYPE_TO_CATEGORY
from alt_agi.pipeline.skills.catalyst import catalyst_item as _catalyst_item
from alt_agi.pipeline.skills.catalyst_classify import (
    _CATALYST_TYPE_OPTIONS,
    CATALYST_BOOST_BY_TYPE,
    FILING_WINDOW_SESSIONS,
    NEGATIVE_CATALYST_TYPES,
    SINGLE_LEG_NONE_CONFIDENCE,
    _filing_age_days,
    _filing_age_sessions,
    _is_earnings_8k,
    _is_fresh_for_session,
    _kw_match,
)
from alt_agi.pipeline.skills.catalyst_classify import classify_catalyst_type as _classify_catalyst_type
from alt_agi.pipeline.skills.common import ET_TZ as _ET_TZ
from alt_agi.pipeline.skills.common import SESSION_DATE_FMT as _SESSION_DATE_FMT
from alt_agi.pipeline.skills.common import PipelineDeadlineExceeded
from alt_agi.pipeline.skills.common import intel_id as _intel_id
from alt_agi.pipeline.skills.common import isoformat as _isoformat
from alt_agi.pipeline.skills.common import logger
from alt_agi.pipeline.skills.common import strategy_tag as _strategy_tag
from alt_agi.pipeline.skills.halts import HALT_LIFT_CONFIRM_SLOTS, HALT_LIFTS
from alt_agi.pipeline.skills.premarket import ScanParams
from alt_agi.pipeline.skills.ranking_features import (
    _REGIME_RETURN_MULT,
    _VOL_STOP_FACTOR,
    _ah_confirmation_score,
    _catalyst_gap_term,
    _degraded_input_limitations,
    _gap_quality_score,
    _predicted_return_pct,
    _premarket_vol_score,
    _risk_estimate_pct,
    _spy_gap_match_score,
)
from alt_agi.pipeline.skills.regime import classify_regime as _classify_regime
from alt_agi.pipeline.skills.regime import prior_bars as _prior_bars
from alt_agi.pipeline.skills.regime import prior_close as _prior_close
from alt_agi.pipeline.skills.regime import regime_timing_note as _regime_timing_note
from alt_agi.pipeline.skills.regime import tail_scenarios as _tail_scenarios
from alt_agi.pipeline.skills.regime import volatility_rule as _volatility_rule
from alt_agi.pipeline.transport import Transport, build_transport, run_recorder

__all__ = [
    "CATALYST_BOOST_BY_TYPE",
    "FILING_WINDOW_SESSIONS",
    "HALT_LIFT_CONFIRM_SLOTS",
    "NEGATIVE_CATALYST_TYPES",
    "SINGLE_LEG_NONE_CONFIDENCE",
    "_CATALYST_TYPE_OPTIONS",
    "_CATALYST_TYPE_TO_CATEGORY",
    "_ET_TZ",
    "_PENDING_HALT_LIFTS",
    "_REGIME_RETURN_MULT",
    "_SESSION_DATE_FMT",
    "_VOL_STOP_FACTOR",
    "DeterministicSkillRunner",
    "PipelineDeadlineExceeded",
    "_ah_confirmation_score",
    "_catalyst_gap_term",
    "_catalyst_item",
    "_classify_catalyst_type",
    "_classify_regime",
    "_degraded_input_limitations",
    "_filing_age_days",
    "_filing_age_sessions",
    "_gap_quality_score",
    "_intel_id",
    "_is_earnings_8k",
    "_is_fresh_for_session",
    "_isoformat",
    "_kw_match",
    "_now_utc",
    "_predicted_return_pct",
    "_premarket_vol_score",
    "_prior_bars",
    "_prior_close",
    "_regime_timing_note",
    "_risk_estimate_pct",
    "_spy_gap_match_score",
    "_strategy_tag",
    "_tail_scenarios",
    "_volatility_rule",
    "logger",
]

# session_date → {symbol: re-checks a halt lift was seen} (the tracker's dict, not a copy)
_PENDING_HALT_LIFTS = HALT_LIFTS.pending


def _now_utc() -> datetime:
    return datetime.now(UTC)


_EXTRACTOR_FROM_SETTINGS = object()  # sentinel: build the extractor from settings


class DeterministicSkillRunner:
    """Runs the deterministic skills for one scope (strategy context + session date)."""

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
        transport: Transport | None = None,
    ) -> None:
        self._base = base_url.rstrip("/")
        # time.monotonic() instant after which nothing may be published (circuit breaker).
        self._deadline = deadline
        self._cancelled = threading.Event()
        self._ctx = strategy_context
        self._session_date = session_date
        self._timeout = timeout
        self._nemotron = nemotron
        self._nemotron_threshold = nemotron_confidence_threshold
        # REST-shaped calls into alt-agi: HTTP, in-process or both (ALT_AGI_PIPELINE_TRANSPORT).
        self._transport: Transport = transport or build_transport(base_url, token, timeout)
        # ── LLM extractor hook (shadow only; alt_agi/extractors) ──────────────
        # Default: built from settings (None unless ALT_AGI_EXTRACTOR_ENABLED=true).
        # Pass extractor=None to force-disable, or an Extractor instance in tests.
        if extractor is _EXTRACTOR_FROM_SETTINGS:
            from alt_agi.extractors.factory import build_pipeline_extractor  # noqa: PLC0415

            extractor = build_pipeline_extractor(base_url, token, recorder=run_recorder(base_url, token))
        self._extractor = extractor

    # ── runtime the skills call back into ─────────────────────────────────────

    # Read paths that apply environment isolation server-side. Without an
    # environment they return PUBLIC_OBSERVATION only, so the runner always scopes
    # its reads to the environment it writes under.
    _ISOLATED_READ_PATHS = ("/v1/intelligence", "/v1/snapshots")

    def now(self) -> datetime:
        """The skills' clock (``_now_utc``, frozen by tests)."""
        return _now_utc()

    def _get(self, path: str, params: dict | None = None) -> dict[str, Any]:
        params = dict(params or {})
        if path in self._ISOLATED_READ_PATHS and "environment" not in params:
            env = self._ctx.get("environment")
            if env:
                params["environment"] = env
        return self._transport.get(path, params)

    def cancel(self) -> None:
        """Stop this runner from publishing anything further (circuit breaker tripped)."""
        self._cancelled.set()

    def _check_publish_allowed(self, path: str) -> None:
        if self._cancelled.is_set() or (self._deadline is not None and time.monotonic() > self._deadline):
            logger.warning("pipeline: discarding late publish to %s — circuit breaker deadline passed", path)
            raise PipelineDeadlineExceeded(f"publish to {path} after circuit-breaker deadline")

    def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        self._check_publish_allowed(path)
        return self._transport.post(path, body)

    def _supersedable(self, prev: dict[str, Any], skill_name: str) -> bool:
        return _common.supersedable(prev, self._ctx, skill_name)

    @staticmethod
    def _ranking_matches(rec: dict[str, Any], snap_id: str, content_digest: str) -> bool:
        return _common.ranking_matches(rec, snap_id, content_digest)

    def _stored(self, post_result: dict[str, Any], record: dict[str, Any]) -> dict[str, Any]:
        return _common.stored(self, post_result, record)

    def _publish_fixed_id(self, record: dict[str, Any]) -> dict[str, Any]:
        return _common.publish_fixed_id(self, record)

    def _latest_public(self, typed_output_type: str) -> dict[str, Any] | None:
        return _common.latest_public(self, typed_output_type)

    def _session_valid_until(self, now: datetime) -> str:
        return _common.session_valid_until(self._session_date, now)

    def _source_evidence(self, skill: str, sources: list[dict[str, Any]], as_of: datetime) -> list[dict[str, Any]]:
        return _common.source_evidence(self._session_date, skill, sources, as_of)

    def _annotate_with_extractor(
        self,
        catalysts: list[dict[str, Any]],
        inputs: dict[str, tuple[list[dict], list[dict]]],
        as_of: datetime,
        intel_id: str,
    ) -> dict[str, Any]:
        return _catalyst.annotate_with_extractor(self, catalysts, inputs, as_of, intel_id)

    def _eligibility_scan_rows(self) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        return _eligibility.eligibility_scan_rows(self)

    def _publish_eligibility(
        self,
        typed: dict[str, Any],
        limitations: list[str],
        halts_ok: bool,
        existing: dict[str, Any] | None,
    ) -> dict[str, Any]:
        return _eligibility.publish_eligibility(self, typed, limitations, halts_ok, existing)

    # ── skills ───────────────────────────────────────────────────────────────

    def run_market_regime(self) -> dict[str, Any]:
        """Deterministic market regime assessment from Yahoo Finance data."""
        return _regime.run_market_regime(self)

    def run_catalyst_research(self, symbols: list[str]) -> dict[str, Any]:
        """Deterministic catalyst research using SEC EDGAR filings (+ news when configured)."""
        return _catalyst.run_catalyst_research(self, symbols)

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
        return _ranking.run_opportunity_ranking(
            self, candidates_snapshot, regime_record, catalyst_record, upstream_errors
        )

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
        """Pre-market scanner: find catalyst movers before market open (08:00-09:28 ET)."""
        params = ScanParams(
            min_gap_pct=min_gap_pct,
            min_price=min_price,
            min_volume=min_volume,
            limit=limit,
            min_atr=min_atr,
            min_premarket_volume=min_premarket_volume,
            min_premarket_dollar_volume=min_premarket_dollar_volume,
            refresh=refresh,
        )
        return _premarket.run_premarket_scan(self, params)

    def run_event_calendar(self, refresh: bool = False, providers: Any = None) -> dict[str, Any]:
        """Publish the session's EventCalendar (macro events + scan-symbol earnings)."""
        return _event_calendar.run_event_calendar(self, refresh=refresh, providers=providers)

    def run_eligibility(self, providers: Any = None) -> dict[str, Any]:
        """Publish EligibilityAssessment for the session's premarket scans (log-only for the worker)."""
        return _eligibility.run_eligibility(self, providers=providers)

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
        return _halts.run_eligibility_halt_refresh(self, providers=providers)
