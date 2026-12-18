"""premarket-scan: the session's PremktScanResult (market-wide gap movers, 08:00–09:28 ET).

fetch (existing record + quality gate, TradingView scan) → compute (clean rows →
candidates → record, pure) → publish (``<id>-r<ts>`` when replacing a bad / early record).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

from alt_agi.pipeline.skills.common import (
    intel_id,
    isoformat,
    logger,
    producer_run_id,
    session_valid_until_or_fallback,
)

if TYPE_CHECKING:
    from alt_agi.pipeline.deterministic import DeterministicSkillRunner

# Scan-row fields copied onto each candidate (in this order).
CANDIDATE_FIELDS = (
    "gap_pct",
    "gap_basis",
    "prior_session_gap_pct",
    "premarket_change_pct",
    "premarket_gap_pct",
    "premarket_volume",
    "relative_volume",
    "prior_session_relative_volume",
    "close",
    "atr",
    "market_cap",
    "avg_volume_10d",
    "premarket_rvol",
    "premarket_dollar_volume",
    "sector",
)


class ScanFiltersBroken(RuntimeError):
    """Upstream filters were dropped (most rows under the price floor): never publish."""

    def __init__(self) -> None:
        super().__init__("premarket-scan: most rows under price floor — upstream filters not applied")


@dataclass(frozen=True)
class ScanParams:
    min_gap_pct: float = 1.5
    min_price: float = 5.0
    min_volume: int = 1_000_000  # PUBLISHED_RULE universe_adv_min_shares
    limit: int = 200
    min_atr: float = 0.50  # matches the worker's ATR > $0.50 floor
    min_premarket_volume: int = 50_000
    min_premarket_dollar_volume: float = 1_000_000.0
    refresh: bool = False


@dataclass
class PriorScan:
    record: dict[str, Any] | None = None
    supersedes_id: str | None = None
    replacing: bool = False
    done: dict[str, Any] | None = None


def _prior_scan(rt: DeterministicSkillRunner, p: ScanParams) -> PriorScan:
    """Reuse today's record only if it passes the quality gate. A bad record (e.g. junk
    from silently dropped filters) is superseded instead of being locked in all session."""
    from alt_agi.adapters.tradingview_screener import scan_filters_look_broken  # noqa: PLC0415

    existing = rt._get(
        "/v1/intelligence",
        params={
            "typed_output_type": "PremktScanResult",
            "strategy_id": rt._ctx.get("strategy_id", ""),
            "session_date": rt._session_date,
            "exclude_expired": "true",
            "limit": "1",
        },
    )
    if not existing.get("items"):
        return PriorScan()
    prev = existing["items"][0]
    prev_candidates = (prev.get("typed_output") or {}).get("candidates", [])
    broken = scan_filters_look_broken(prev_candidates, min_price=p.min_price)
    prev_slot = (prev.get("metrics") or {}).get("scan_slot", "early")
    if prev.get("status") == "COMPLETE" and not broken and (not p.refresh or prev_slot == "late"):
        logger.info("pipeline: premarket-scan already exists session=%s", rt._session_date)
        return PriorScan(prev, done={"created": False, "existing": prev})
    supersedes_id = prev.get("intelligence_id") if rt._supersedable(prev, "premarket-scan") else None
    reason = (
        "filters looked broken"
        if broken
        else ("late pre-open refresh" if p.refresh else f"status={prev.get('status')}")
    )
    logger.warning("pipeline: premarket-scan existing record %s superseded (%s)", prev.get("intelligence_id"), reason)
    return PriorScan(prev, supersedes_id, replacing=True)


def _run_scan(p: ScanParams) -> dict[str, Any]:
    from alt_agi.adapters.tradingview_screener import _run_scan_sync  # noqa: PLC0415

    return _run_scan_sync(
        min_gap_pct=p.min_gap_pct,
        min_rvol=1.0,  # regular phase only; premarket RVOL is applied by the worker at 09:35
        min_price=p.min_price,
        min_volume=p.min_volume,
        limit=p.limit,
        exchanges=["NASDAQ", "NYSE", "AMEX"],
        min_premarket_volume=p.min_premarket_volume,
        min_atr=p.min_atr,
        min_premarket_dollar_volume=p.min_premarket_dollar_volume,
        sort_by="premarket_rvol",
    )


def scan_candidates(scan_result: dict[str, Any], p: ScanParams, limitations: list[str]) -> list[dict[str, Any]]:
    """Ranked candidates from the scan rows (pure). Raises ``ScanFiltersBroken`` when the
    upstream filters were dropped — publishing would hand the worker junk, so the runner
    retries on the next poll."""
    from alt_agi.adapters.tradingview_screener import clean_scan_rows, scan_filters_look_broken  # noqa: PLC0415

    if not scan_result.get("available", False):
        limitations.append("TradingView scan unavailable — alt-backend will use ADV-based universe fallback")
        return []
    raw_rows = scan_result.get("results", [])
    if scan_filters_look_broken(raw_rows, min_price=p.min_price):
        raise ScanFiltersBroken
    rows, dropped = clean_scan_rows(raw_rows, min_price=p.min_price)
    if any(dropped.values()):
        limitations.append(f"SCAN_ROWS_DROPPED: {dropped}")
    candidates: list[dict[str, Any]] = []
    for i, row in enumerate(rows, start=1):
        sym = row.get("symbol")
        if not sym:
            continue
        candidates.append(
            {
                "symbol": sym,
                "rank": i,
                **{k: row.get(k) for k in CANDIDATE_FIELDS},
                "static_eligible": True,  # alt-backend uses this field to filter eligible candidates
            }
        )
    return candidates


@dataclass
class ScanOutcome:
    session_date: str
    now: datetime
    context: dict[str, Any]
    params: ScanParams
    scan_result: dict[str, Any]
    candidates: list[dict[str, Any]]
    limitations: list[str]
    prior: PriorScan

    @property
    def tv_available(self) -> bool:
        return bool(self.scan_result.get("available", False))

    @property
    def status(self) -> str:
        return "COMPLETE" if self.tv_available and self.candidates else "INSUFFICIENT_DATA"


def _scan_metrics(o: ScanOutcome) -> dict[str, Any]:
    p = o.params
    return {
        "total_candidates": len(o.candidates),
        "tv_available": o.tv_available,
        "min_gap_pct": p.min_gap_pct,
        "min_price": p.min_price,
        "min_volume": p.min_volume,
        "min_atr": p.min_atr,
        "min_premarket_volume": p.min_premarket_volume,
        "min_premarket_dollar_volume": p.min_premarket_dollar_volume,
        "sorted_by": o.scan_result.get("sorted_by"),
        "scan_slot": "late" if p.refresh else "early",
    }


def build_scan_record(o: ScanOutcome) -> dict[str, Any]:
    """The PremktScanResult record (pure)."""
    p, sd = o.params, o.session_date
    as_of = isoformat(o.now)
    base_id = intel_id("premarket-scan", sd)
    return {
        "intelligence_id": base_id if not o.prior.replacing else f"{base_id}-r{int(o.now.timestamp())}",
        "supersedes_id": o.prior.supersedes_id,
        "producer_run_id": producer_run_id(sd),
        "skill_name": "premarket-scan",
        "skill_version": "1.0.0",
        "model_id": "deterministic",
        "context": o.context,
        "input_snapshot_ids": [],
        "as_of": as_of,
        # 16:30 ET on the session date (or as_of + 10h if the session already ended)
        "valid_until": session_valid_until_or_fallback(sd, o.now, 10),
        "status": o.status,
        "evidence": [
            {
                "evidence_id": f"ev-premarket-scan-{sd}",
                "source": "tradingview-screener",
                "source_reference": "public-scanner-api",
                "observed_at": as_of,
                "available_at": as_of,
                "description": (
                    f"TradingView gap scanner ({o.scan_result.get('session_phase', 'unknown')} phase, "
                    f"gap basis {o.scan_result.get('gap_basis', 'gap')}): {len(o.candidates)} candidates "
                    f"gapping ≥{p.min_gap_pct}% with min_price=${p.min_price}, "
                    f"min_volume={p.min_volume:,}"
                ),
            }
        ],
        "findings": [
            {
                "finding": (
                    f"Pre-market scan found {len(o.candidates)} candidates "
                    f"({'TradingView available' if o.tv_available else 'TradingView unavailable'})."
                ),
                "evidence_ids": [f"ev-premarket-scan-{sd}"],
            }
        ],
        "metrics": _scan_metrics(o),
        "typed_output": {
            "session_date": sd,
            "scan_time": as_of,
            "candidates": o.candidates,
            "total_scanned": o.scan_result.get("total_matching", len(o.candidates)),
        },
        "typed_output_type": "PremktScanResult",
        "summary": (
            f"Pre-market scanner: {len(o.candidates)} gap candidates for {sd}. "
            f"Top 3: {', '.join(c['symbol'] for c in o.candidates[:3]) if o.candidates else 'none'}."
        ),
        "limitations": o.limitations,
    }


def run_premarket_scan(rt: DeterministicSkillRunner, p: ScanParams) -> dict[str, Any]:
    """Pre-market scanner: find catalyst movers before market open (08:00-09:28 ET).

    Uses TradingView screener (free, no auth) to identify stocks gapping up with elevated
    relative volume. Publishes a PremktScanResult valid through 16:30 ET. Idempotent;
    status=INSUFFICIENT_DATA when TradingView is unavailable.
    """
    logger.info("pipeline: running premarket-scan session=%s", rt._session_date)
    now = rt.now()
    prior = _prior_scan(rt, p)
    if prior.done is not None:
        return prior.done
    scan_result = _run_scan(p)
    limitations: list[str] = list(scan_result.get("limitations", []))
    candidates = scan_candidates(scan_result, p, limitations)
    o = ScanOutcome(rt._session_date, now, rt._ctx, p, scan_result, candidates, limitations, prior)
    prev = prior.record
    if p.refresh and o.status != "COMPLETE" and prev is not None and prev.get("status") == "COMPLETE":
        logger.warning(
            "pipeline: late premarket re-scan produced no candidates — keeping %s", prev.get("intelligence_id")
        )
        return {"created": False, "existing": prev}
    result = rt._post("/v1/intelligence", build_scan_record(o))
    logger.info(
        "pipeline: premarket-scan published session=%s candidates=%d status=%s",
        rt._session_date,
        len(candidates),
        o.status,
    )
    return result
