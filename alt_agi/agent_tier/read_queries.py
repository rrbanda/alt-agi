"""Typed requests of the agent read tools and the REST queries they map to.

Each MCP read tool keeps its exact signature (the tool schemas are mirrored by the Hermes
profile) but immediately builds one of these request objects; the object owns the
mapping to REST query parameters and to the evidence-ledger ``args``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, UTC
from typing import Any

from alt_agi.agent_tier.scope import AgentToolRefused


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True)
class IntelligenceListRequest:
    strategy_id: str
    environment: str
    session_date: str | None = None
    skill_name: str | None = None
    typed_output_type: str | None = None
    known_at: datetime | None = None
    include_expired: bool = False
    include_superseded: bool = False
    include_full: bool = False
    limit: int = 10

    def params(self) -> dict[str, Any]:
        return {
            "strategy_id": self.strategy_id,
            "environment": self.environment,
            "session_date": self.session_date,
            "skill_name": self.skill_name,
            "typed_output_type": self.typed_output_type,
            "known_at": _iso(self.known_at) if self.known_at else None,
            "exclude_expired": "false" if self.include_expired else "true",
            "exclude_superseded": "false" if self.include_superseded else None,
            "limit": str(self.limit),
        }


@dataclass(frozen=True)
class SnapshotListRequest:
    snapshot_type: str
    session_date: str | None = None
    environment: str = "paper"
    strategy_id: str | None = None
    include_payload: bool = False
    limit: int = 10

    def params(self) -> dict[str, Any]:
        return {
            "snapshot_type": self.snapshot_type,
            "session_date": self.session_date,
            "environment": self.environment,
            "strategy_id": self.strategy_id,
            "limit": str(self.limit),
        }


@dataclass(frozen=True)
class ValueCheckRequest:
    """get_lever_registry / get_intelligence_gate_value."""

    environment: str
    strategy_id: str
    start: str | None = None
    end: str | None = None
    lever_id: str | None = None
    include_trades: bool = False

    def params(self, *, with_lever: bool) -> dict[str, Any]:
        params = {
            "environment": self.environment,
            "strategy_id": self.strategy_id,
            "start": self.start,
            "end": self.end,
        }
        if with_lever:
            params["lever_id"] = self.lever_id
        return params


MARKET_SOURCE = {
    "daily": "yahoo-finance",
    "regime-inputs": "yahoo-finance",
    "news": "market-news",  # Marketaux or the Yahoo RSS fallback — each article names its provider
    "sec-filings": "sec-edgar",
    "intraday": "yahoo-finance",
    "event-calendar": "alt-agi:event-calendar",
    "eligibility": "alt-agi:eligibility",
}

# Session-scoped kinds default to the run's session date (set by the tool).
SESSION_KINDS = frozenset({"intraday", "event-calendar", "eligibility"})
_INTRADAY_ONE_SYMBOL = "kind=intraday takes exactly one symbol (call it once per symbol)"


@dataclass(frozen=True)
class MarketDataRequest:
    kind: str
    symbols: list[str] | None = None
    days: int = 10
    forms: str = "8-K,10-Q,10-K"
    max_results: int = 5
    include_ohlcv: bool = False
    session_date: str | None = None
    interval: str = "5m"

    def query(self) -> tuple[str, dict[str, Any]]:
        """(REST path, query parameters); news / sec-filings / intraday need symbols."""
        syms = ",".join(self.symbols or [])
        if self.kind == "daily":
            return "/v1/market-data/daily", {"symbols": syms or None, "days": str(self.days)}
        if self.kind == "regime-inputs":
            return "/v1/market-data/regime-inputs", {"days": str(self.days)}
        if self.kind in SESSION_KINDS:
            return self._session_query(syms)
        if not syms:
            raise AgentToolRefused(f"kind={self.kind} requires symbols")
        if self.kind == "news":
            return "/v1/market-data/news", {"symbols": syms, "max_articles": str(self.max_results)}
        if len(self.symbols or []) != 1:
            raise AgentToolRefused("kind=sec-filings takes exactly one symbol")
        return "/v1/market-data/sec-filings", {
            "symbol": syms,
            "forms": self.forms,
            "max_results": str(self.max_results),
        }

    def _session_query(self, syms: str) -> tuple[str, dict[str, Any]]:
        if self.kind != "intraday":  # event-calendar / eligibility
            return f"/v1/market-data/{self.kind}", {"session_date": self.session_date, "symbols": syms or None}
        if len(self.symbols or []) != 1:
            raise AgentToolRefused(_INTRADAY_ONE_SYMBOL)
        # The last 5 trading days; the tool keeps only ``session_date``'s bars.
        return "/v1/market-data/intraday", {"symbol": syms, "interval": self.interval, "days": "5"}

    def evidence_args(self, params: dict[str, Any]) -> dict[str, Any]:
        extra: dict[str, Any] = {"include_ohlcv": True} if self.include_ohlcv else {}
        if self.kind == "intraday":
            extra["session_date"] = self.session_date
        return {"kind": self.kind, **params, **extra}
