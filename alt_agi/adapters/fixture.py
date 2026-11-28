"""Synthetic fixture adapter — produces unmistakably synthetic observations.

All records carry source_type=SYNTHETIC_FIXTURE.
Must never be used in operational intelligence retrieval.
Required for independent development and behavioral testing.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone, timedelta
from decimal import Decimal

from alt_agi.contracts.core import (
    CandidatesPayload, CandidateEntry, PortfolioPayload, PortfolioPosition,
    ExecutionsPayload, OrderRecord, PerformancePayload, ClosedTrade,
    DataQuality, SourceType, StrategyContext, SnapshotType,
)


FIXTURE_CONTEXT = StrategyContext(
    installation_id="fixture-install-01",
    environment="test",
    account_ref="fixture-account",
    strategy_id="ALT-ORB-01",
    strategy_version="1.0.0",
    config_digest="fixture-digest",
    session_id="fixture-session-20260101",
    session_date="2026-01-01",
    data_feed="iex",
    source_type=SourceType.SYNTHETIC_FIXTURE,
)


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _freeze(dt: datetime) -> str:
    return dt.isoformat()


class FixtureAdapter:
    """Provides complete synthetic snapshots for testing."""

    SOURCE_TYPE = SourceType.SYNTHETIC_FIXTURE

    def session_snapshot(self, session_date: str = "2026-01-01") -> dict:
        now = _now_utc()
        payload = {
            "session_date": session_date,
            "session_id": f"fixture-session-{session_date}",
            "market_open": f"{session_date}T14:30:00+00:00",
            "market_close": f"{session_date}T21:00:00+00:00",
            "session_type": "SYNTHETIC_FIXTURE",
        }
        dig = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        return {
            "snapshot_id": f"fixture-session-{session_date}",
            "snapshot_type": SnapshotType.SESSION.value,
            "context": FIXTURE_CONTEXT.model_dump(),
            "source_ref": "fixture",
            "content_digest": dig,
            "observed_at": now.isoformat(),
            "available_at": now.isoformat(),
            "quality": DataQuality.COMPLETE.value,
            "payload": payload,
            "limitations": ["SYNTHETIC_FIXTURE — not from a real trading session"],
        }

    def market_snapshot(self, session_date: str = "2026-01-01") -> dict:
        now = _now_utc()
        payload = {
            "spy_open": "520.00",
            "spy_close_prev": "518.50",
            "spy_gap_pct": "0.0029",
            "spy_realized_vol_14d": "0.14",
            "qqq_relative_strength": "0.012",
            "advance_decline_ratio": "1.8",
            "session_date": session_date,
        }
        dig = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        return {
            "snapshot_id": f"fixture-market-{session_date}",
            "snapshot_type": SnapshotType.MARKET.value,
            "context": FIXTURE_CONTEXT.model_dump(),
            "source_ref": "fixture",
            "content_digest": dig,
            "observed_at": now.isoformat(),
            "available_at": now.isoformat(),
            "quality": DataQuality.PARTIAL.value,
            "payload": payload,
            "limitations": ["SYNTHETIC_FIXTURE — not real market data"],
        }

    def candidates_snapshot(self, session_date: str = "2026-01-01") -> dict:
        now = _now_utc()
        freeze_ts = now.replace(hour=14, minute=35, second=0, microsecond=0)
        candidates = [
            {
                "symbol": "AAPL",
                "baseline_rank": 1,
                "or_open": "175.00",
                "or_high": "176.50",
                "or_low": "174.80",
                "or_close": "176.20",
                "or_volume": 450000,
                "relative_volume": "3.2",
                "atr": "2.10",
                "static_eligible": True,
                "freeze_timestamp": freeze_ts.isoformat(),
                "strategy_version": "1.0.0",
                "candidate_digest": "aapldigest01",
            },
            {
                "symbol": "NVDA",
                "baseline_rank": 2,
                "or_open": "880.00",
                "or_high": "892.00",
                "or_low": "878.50",
                "or_close": "891.00",
                "or_volume": 320000,
                "relative_volume": "2.8",
                "atr": "15.40",
                "static_eligible": True,
                "freeze_timestamp": freeze_ts.isoformat(),
                "strategy_version": "1.0.0",
                "candidate_digest": "nvdadigest01",
            },
            {
                "symbol": "TSLA",
                "baseline_rank": 3,
                "or_open": "240.00",
                "or_high": "244.50",
                "or_low": "239.50",
                "or_close": "243.80",
                "or_volume": 280000,
                "relative_volume": "2.1",
                "atr": "8.90",
                "static_eligible": True,
                "freeze_timestamp": freeze_ts.isoformat(),
                "strategy_version": "1.0.0",
                "candidate_digest": "tsladigest01",
            },
        ]
        payload = {
            "session_date": session_date,
            "freeze_timestamp": freeze_ts.isoformat(),
            "candidates": candidates,
            "candidate_count": len(candidates),
        }
        dig = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        payload["content_digest"] = dig
        return {
            "snapshot_id": f"fixture-candidates-{session_date}",
            "snapshot_type": SnapshotType.CANDIDATES.value,
            "context": FIXTURE_CONTEXT.model_dump(),
            "source_ref": "fixture",
            "content_digest": dig,
            "observed_at": freeze_ts.isoformat(),
            "available_at": freeze_ts.isoformat(),
            "quality": DataQuality.COMPLETE.value,
            "payload": payload,
            "limitations": ["SYNTHETIC_FIXTURE"],
        }

    def portfolio_snapshot(self, session_date: str = "2026-01-01") -> dict:
        now = _now_utc()
        payload = {
            "account_equity": "100000.00",
            "cash": "75000.00",
            "strategy_exposure": "25000.00",
            "unrelated_exposure": "0.00",
            "pending_commitments": "0.00",
            "protection_coverage": None,
            "positions": [
                {
                    "symbol": "AAPL",
                    "quantity": 100,
                    "side": "long",
                    "cost_basis": "175.00",
                    "current_price": "176.20",
                    "unrealized_pnl": "120.00",
                    "strategy_owned": True,
                }
            ],
            "completeness": "PARTIAL",
        }
        dig = hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()
        return {
            "snapshot_id": f"fixture-portfolio-{session_date}",
            "snapshot_type": SnapshotType.PORTFOLIO.value,
            "context": FIXTURE_CONTEXT.model_dump(),
            "source_ref": "fixture",
            "content_digest": dig,
            "observed_at": now.isoformat(),
            "available_at": now.isoformat(),
            "quality": DataQuality.PARTIAL.value,
            "payload": payload,
            "limitations": ["SYNTHETIC_FIXTURE", "Protection coverage unknown"],
        }

    def executions_snapshot(self, session_date: str = "2026-01-01") -> dict:
        now = _now_utc()
        payload = {
            "orders": [
                {
                    "order_id": "fixture-order-001",
                    "client_order_id": "fixture-coid-001",
                    "position_id": "fixture-pos-001",
                    "symbol": "AAPL",
                    "side": "buy",
                    "status": "filled",
                    "requested_qty": "100",
                    "filled_qty": "100",
                    "fill_price": "175.10",
                    "submitted_at": now.isoformat(),
                    "filled_at": (now + timedelta(seconds=1)).isoformat(),
                    "cost_estimate": None,
                }
            ],
            "completeness": "PARTIAL",
        }
        dig = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        return {
            "snapshot_id": f"fixture-executions-{session_date}",
            "snapshot_type": SnapshotType.EXECUTIONS.value,
            "context": FIXTURE_CONTEXT.model_dump(),
            "source_ref": "fixture",
            "content_digest": dig,
            "observed_at": now.isoformat(),
            "available_at": now.isoformat(),
            "quality": DataQuality.PARTIAL.value,
            "payload": payload,
            "limitations": ["SYNTHETIC_FIXTURE", "Cost estimates unavailable"],
        }

    def performance_snapshot(self, session_date: str = "2026-01-01") -> dict:
        now = _now_utc()
        entry_t = now.replace(hour=14, minute=36, second=0, microsecond=0)
        exit_t = now.replace(hour=20, minute=0, second=0, microsecond=0)
        payload = {
            "closed_trades": [
                {
                    "trade_id": "fixture-trade-001",
                    "symbol": "AAPL",
                    "entry_price": "175.10",
                    "exit_price": "178.00",
                    "quantity": "100",
                    "gross_pnl": "290.00",
                    "net_pnl": None,
                    "costs_known": False,
                    "entry_time": entry_t.isoformat(),
                    "exit_time": exit_t.isoformat(),
                }
            ],
            "realized_gross_pnl": "290.00",
            "realized_net_pnl": None,
            "unrealized_pnl": None,
            "equity_start": "100000.00",
            "equity_end": "100290.00",
            "deposits": "0.00",
            "withdrawals": "0.00",
            "source_type": "SYNTHETIC_FIXTURE",
            "completeness": "PARTIAL",
        }
        dig = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        return {
            "snapshot_id": f"fixture-performance-{session_date}",
            "snapshot_type": SnapshotType.PERFORMANCE.value,
            "context": FIXTURE_CONTEXT.model_dump(),
            "source_ref": "fixture",
            "content_digest": dig,
            "observed_at": now.isoformat(),
            "available_at": now.isoformat(),
            "quality": DataQuality.PARTIAL.value,
            "payload": payload,
            "limitations": ["SYNTHETIC_FIXTURE", "Net P&L unknown — costs unavailable"],
        }
