"""Deterministic replay of one premarket → open session through the real app.

The real FastAPI app runs in-process on an in-memory DuckDB, with auth ON and the
production principals (``pipeline`` writes, ``orb-worker`` reads/writes its own
snapshots). ``DeterministicSkillRunner`` publishes through the app exactly as in
production (``/v1/intelligence``, ``/v1/analytics/*`` are the real routes); only the
upstream providers are replaced by fixed recorded-shape responses:

* ``/v1/market-data/*`` (Yahoo, SEC EDGAR) → ``FakeMarketData`` below
* TradingView scan, Marketaux news, Yahoo SPY premarket gap / after-hours → patched
* event calendar / eligibility sources → ``tests.fixtures.event_payloads`` (recorded
  2026-12-16 payloads)

Every clock is frozen per step (``pipeline.deterministic._now_utc`` and
``storage.repos.common.now_utc``, which assigns ``recorded_at``), so record
ids, ``recorded_at`` and content digests are reproducible.
"""
from __future__ import annotations

import contextlib
import json
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import patch
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from alt_agi.pipeline.deterministic import DeterministicSkillRunner
from tests.fixtures.event_payloads import fixture_providers

ET = ZoneInfo("America/New_York")
SESSION = "2026-12-16"          # Wednesday, FOMC day in the recorded event payloads
STRATEGY = "ALT-ORB-01"

PIPE_TOK = "pipeline-token-0123456789abcdef"
WORKER_TOK = "orb-worker-token-0123456789abcdef"
READ_TOK = "dashboard-token-0123456789abcdef"
ADMIN_TOK = "operator-token-0123456789abcdef"
HERMES_TOK = "hermes-token-0123456789abcdef"
TOKENS = json.dumps([
    {"name": "pipeline", "token": PIPE_TOK, "scopes": ["write"]},
    {"name": "orb-worker", "token": WORKER_TOK, "scopes": ["write"], "environments": ["paper"]},
    {"name": "dashboard", "token": READ_TOK, "scopes": ["read"]},
    {"name": "operator", "token": ADMIN_TOK, "scopes": ["admin"]},
    {"name": "hermes", "token": HERMES_TOK, "scopes": ["write"], "environments": ["paper"]},
])


def H(tok: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {tok}"}


def et(hh: int, mm: int, ss: int = 0) -> datetime:
    """A UTC instant at HH:MM:SS ET on SESSION."""
    return datetime(2026, 12, 16, hh, mm, ss, tzinfo=ET).astimezone(timezone.utc)


def apply_settings(monkeypatch) -> None:
    from alt_agi.config import settings
    monkeypatch.setattr(settings, "ENVIRONMENT", "development")
    monkeypatch.setattr(settings, "API_TOKENS", TOKENS)
    monkeypatch.setattr(settings, "API_TOKEN", "")
    monkeypatch.setattr(settings, "DETERMINISTIC_PRODUCERS", "pipeline")
    monkeypatch.setattr(settings, "AGENT_PRINCIPALS", "hermes")
    monkeypatch.setattr(settings, "BACKEND_BASE_URL", "")
    monkeypatch.setattr(settings, "MARKETAUX_API_TOKEN", "")
    monkeypatch.setattr(settings, "EXTRACTOR_ENABLED", False)
    monkeypatch.setattr(settings, "PIPELINE_NEMOTRON_URL", "")


_SQL_NOW: list[datetime | None] = [None]


class FrozenSqlClockConnection:
    """Wraps the DuckDB connection: while a step is frozen, ``CURRENT_TIMESTAMP`` in
    SQL (the repositories' ``valid_until > CURRENT_TIMESTAMP`` expiry filter) reads the
    frozen instant instead of the wall clock. Everything else is passed through."""

    def __init__(self, conn: Any) -> None:
        self._conn = conn

    def execute(self, sql: str, *args: Any, **kwargs: Any) -> Any:
        at = _SQL_NOW[0]
        if at is not None and "CURRENT_TIMESTAMP" in sql:
            sql = sql.replace("CURRENT_TIMESTAMP", f"TIMESTAMPTZ '{at.isoformat()}'")
        return self._conn.execute(sql, *args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)


def install_sql_clock(db) -> None:
    """Pin the session TimeZone to UTC (as in the production container; DuckDB otherwise
    renders TIMESTAMPTZ values in the host's local zone) and install the SQL clock."""
    db._conn.execute("SET TimeZone='UTC'")
    db._conn = FrozenSqlClockConnection(db._conn)


@contextlib.contextmanager
def frozen(at: datetime) -> Iterator[None]:
    """Freeze every clock the pipeline and the repositories read (Python and SQL)."""
    _SQL_NOW[0] = at
    try:
        with patch("alt_agi.pipeline.deterministic._now_utc", return_value=at), \
             patch("alt_agi.storage.repos.common.now_utc", return_value=at):
            yield
    finally:
        _SQL_NOW[0] = None


# ── recorded-shape provider responses ────────────────────────────────────────

def _series(n: int, start: float, step: float) -> list[str]:
    # gently rising with a fixed saw-tooth: deterministic and not perfectly linear
    return [f"{start + i * step + (0.8 if i % 3 == 0 else -0.4):.2f}" for i in range(n)]


SPY_CLOSES = _series(60, 640.0, 0.55)
SPY_DATES = [(datetime(2026, 9, 21) + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(60)]


class FakeMarketData:
    """Answers the runner's ``/v1/market-data/*`` reads; any other path is a test bug."""

    FILINGS = {
        # earnings 8-K accepted the evening before the session → CONFIRMED EARNINGS
        "NVDA": [{"form": "8-K", "filed_at": "2026-12-15", "accepted_at": "2026-12-15T21:05:00+00:00",
                  "items": ["2.02", "9.01"], "accession_no": "0001045810-26-000101",
                  "url": "https://www.sec.gov/Archives/edgar/data/1045810/000104581026000101/"}],
        # registered-offering 8-K → negative catalyst
        "MEGL": [{"form": "8-K", "filed_at": "2026-12-15", "accepted_at": "2026-12-15T22:10:00+00:00",
                  "items": ["3.02", "8.01"], "accession_no": "0001213900-26-000202",
                  "url": "https://www.sec.gov/Archives/edgar/data/1/000121390026000202/"}],
        "JBL": [],
    }

    def __call__(self, path: str, params: dict | None = None) -> dict[str, Any]:
        params = dict(params or {})
        if path == "/v1/market-data/regime-inputs":
            closes = [float(c) for c in SPY_CLOSES]
            rets = [f"{closes[i] / closes[i - 1] - 1:.6f}" for i in range(len(closes) - 9, len(closes))]
            return {"spy_available": True, "spy_returns": rets,
                    "qqq_returns": [f"{float(r) * 1.2:.6f}" for r in rets],
                    "spy_latest_close": SPY_CLOSES[-1], "spy_latest_date": "2026-12-15",
                    "spy_above_sma_50": True, "spy_above_sma_200": True,
                    "vix_latest_close": "14.80", "limitations": []}
        if path == "/v1/market-data/daily":
            return {"symbols": {"SPY": {
                "dates": SPY_DATES, "closes": SPY_CLOSES,
                "highs": [f"{float(c) + 1.1:.2f}" for c in SPY_CLOSES],
                "lows": [f"{float(c) - 1.3:.2f}" for c in SPY_CLOSES]}}}
        if path == "/v1/market-data/intraday":
            base = float(SPY_CLOSES[-1]) + 2.0
            bars = [{"t": f"{SESSION}T14:{30 + i:02d}:00+00:00", "o": f"{base + i * 0.1:.2f}",
                     "h": f"{base + i * 0.1 + 0.3:.2f}", "l": f"{base + i * 0.1 - 0.2:.2f}",
                     "c": f"{base + i * 0.1 + 0.1:.2f}", "v": 100000 + i} for i in range(6)]
            return {"bars": bars}
        if path == "/v1/market-data/sec-filings":
            return {"available": True, "filings": self.FILINGS.get(params.get("symbol"), [])}
        if path == "/v1/market-data/earnings-calendar":
            return {"results": [{"symbol": "NVDA", "available": True, "earnings_date": "2026-12-15"}]}
        raise AssertionError(f"unexpected provider read {path} {params}")


TV_SCAN = {
    "available": True, "total_matching": 3, "limitations": [],
    "results": [
        {"symbol": "JBL", "gap_pct": 6.2, "relative_volume": 5.1, "close": 220.0, "atr": 6.4,
         "market_cap": 2.4e10, "avg_volume_10d": 1_500_000, "premarket_change_pct": 6.2,
         "premarket_volume": 420_000, "premarket_dollar_volume": 98_000_000.0, "exchange": "NYSE",
         "sector": "Electronic Technology"},
        {"symbol": "NVDA", "gap_pct": 3.4, "relative_volume": 2.2, "close": 180.0, "atr": 5.1,
         "market_cap": 4.4e12, "avg_volume_10d": 200_000_000, "premarket_change_pct": 3.4,
         "premarket_volume": 9_000_000, "premarket_dollar_volume": 1_650_000_000.0, "exchange": "NASDAQ",
         "sector": "Electronic Technology"},
        {"symbol": "MEGL", "gap_pct": 12.5, "relative_volume": 9.0, "close": 8.0, "atr": 1.2,
         "market_cap": 1.5e8, "avg_volume_10d": 5_000_000, "premarket_change_pct": 12.5,
         "premarket_volume": 2_500_000, "premarket_dollar_volume": 21_000_000.0, "exchange": "NASDAQ",
         "sector": "Finance"},
    ],
}
SPY_GAP = {"available": True, "direction": "up", "gap_pct": 0.31, "prev_close": SPY_CLOSES[-1]}
AH_DATA = {
    "NVDA": {"available": True, "ah_change_pct": 2.1, "ah_volume": 4_200_000},
    "JBL": {"available": True, "ah_change_pct": 0.4, "ah_volume": 52_000},
    "MEGL": {"available": False},
}
NEWS_OFF = {"available": False, "articles": [], "limitations": [],
            "data_errors": [{"provider": "marketaux", "reason": "not_configured"}]}


@contextlib.contextmanager
def providers_patched() -> Iterator[None]:
    with patch("alt_agi.adapters.tradingview_screener._run_scan_sync", return_value=TV_SCAN), \
         patch("alt_agi.adapters.marketaux.MarketauxAdapter.news_for_symbols_sync", return_value=NEWS_OFF), \
         patch("alt_agi.adapters.yahoo_finance._fetch_spy_premarket_gap_sync", return_value=SPY_GAP), \
         patch("alt_agi.adapters.yahoo_finance.fetch_ah_data_batch_sync",
               side_effect=lambda syms, sd: {s: AH_DATA.get(s, {"available": False}) for s in syms}):
        yield


# ── contexts (exactly what pipeline/runner.py builds) ────────────────────────

def public_ctx() -> dict[str, Any]:
    return {"installation_id": "pipeline-runner-01", "environment": "public", "account_ref": "",
            "strategy_id": "__market__", "strategy_version": "1.1.0", "config_digest": "",
            "session_date": SESSION, "data_feed": "public", "source_type": "PUBLIC_OBSERVATION"}


def worker_ctx(source_type: str = "PAPER_ACTUAL") -> dict[str, Any]:
    return {"installation_id": "orb-worker-01", "environment": "paper", "account_ref": "PA-GOLDEN",
            "strategy_id": STRATEGY, "strategy_version": "1.1.0", "config_digest": "cfg-golden-0001",
            "session_date": SESSION, "data_feed": "iex", "source_type": source_type}


def candidates_snapshot() -> dict[str, Any]:
    freeze = et(9, 35).isoformat()
    rows = [("NVDA", 1, "183.10", "184.40", "182.70", "184.10", 2_400_000, "2.4", "5.10"),
            ("JBL", 2, "233.50", "235.90", "232.80", "235.20", 210_000, "4.8", "6.40"),
            ("MEGL", 3, "9.10", "9.60", "8.90", "9.40", 900_000, "7.5", "1.20")]
    cands = [{"symbol": s, "baseline_rank": r, "or_open": o, "or_high": h, "or_low": lo, "or_close": c,
              "or_volume": v, "relative_volume": rv, "atr": atr, "static_eligible": True,
              "freeze_timestamp": freeze, "strategy_version": "1.1.0", "candidate_digest": f"{s.lower()}-d1"}
             for s, r, o, h, lo, c, v, rv, atr in rows]
    return {
        "snapshot_id": f"candidates-{SESSION}-golden", "snapshot_type": "CANDIDATES",
        "context": worker_ctx(), "quality": "COMPLETE", "content_digest": "golden-candidates-digest-0001",
        "observed_at": freeze, "available_at": freeze,
        "payload": {"session_date": SESSION, "freeze_timestamp": freeze, "candidates": cands},
        "limitations": [], "source_ref": "orb-worker freeze",
    }


def trade_outcome_snapshot() -> dict[str, Any]:
    at = et(16, 5).isoformat()
    return {
        "snapshot_id": f"trade-outcome-{SESSION}-golden", "snapshot_type": "TRADE_OUTCOME",
        "context": worker_ctx(), "quality": "COMPLETE", "content_digest": "golden-trade-outcome-0001",
        "observed_at": at, "available_at": at,
        "payload": {"session_date": SESSION, "closed_trades": [
            {"symbol": "NVDA", "side": "long", "quantity": 40, "entry_price": 184.45, "exit_price": 187.10,
             "gross_pnl": 106.0, "close_reason": "EOD", "entered_at": et(9, 41).isoformat(),
             "exited_at": et(15, 55).isoformat()},
            {"symbol": "JBL", "side": "long", "quantity": 15, "entry_price": 236.0, "exit_price": 233.1,
             "gross_pnl": -43.5, "close_reason": "STOP", "entered_at": et(9, 47).isoformat(),
             "exited_at": et(10, 32).isoformat()}]},
        "limitations": [], "source_ref": "orb_eod",
    }


# ── runner wiring ────────────────────────────────────────────────────────────

def make_runner(client: TestClient, ctx: dict[str, Any], market: FakeMarketData) -> DeterministicSkillRunner:
    r = DeterministicSkillRunner(base_url="http://golden", token=PIPE_TOK, strategy_context=ctx,
                                 session_date=SESSION, timeout=5.0, extractor=None)

    def _get(path: str, params: dict | None = None) -> dict[str, Any]:
        params = dict(params or {})
        if path.startswith("/v1/market-data/"):
            return market(path, params)
        if path in r._ISOLATED_READ_PATHS and "environment" not in params and ctx.get("environment"):
            params["environment"] = ctx["environment"]
        resp = client.get(path, params=params, headers=H(PIPE_TOK))
        resp.raise_for_status()
        return resp.json()

    def _post(path: str, body: dict[str, Any]) -> dict[str, Any]:
        r._check_publish_allowed(path)
        resp = client.post(path, json=body, headers=H(PIPE_TOK))
        resp.raise_for_status()
        return resp.json()

    r._get = _get
    r._post = _post
    return r


def stored_record(client: TestClient, db, intelligence_id: str) -> dict[str, Any]:
    """The stored record as the API returns it, plus the server content digest."""
    resp = client.get(f"/v1/intelligence/{intelligence_id}", headers=H(READ_TOK))
    assert resp.status_code == 200, resp.text
    row = db._db.execute("SELECT content_digest, produced_by FROM intelligence WHERE intelligence_id=?",
                         [intelligence_id]).fetchone()
    return {"record": resp.json(), "content_digest": row[0], "produced_by": row[1]}


def run_session(client: TestClient, db, make=None) -> dict[str, Any]:
    """Replay the session timeline; returns {step: runner result} in order.

    ``make(client, ctx, market)`` builds each runner (default ``make_runner``; the
    transport dual-run test passes its own)."""
    make_runner_ = make or make_runner
    market = FakeMarketData()
    out: dict[str, Any] = {}
    with providers_patched():
        pub = make_runner_(client, public_ctx(), market)
        with frozen(et(8, 5)):
            out["premarket_regime"] = pub.run_market_regime()
        with frozen(et(8, 10)):
            out["premarket_scan_early"] = pub.run_premarket_scan()
        with frozen(et(8, 50)):
            out["event_calendar"] = pub.run_event_calendar(providers=fixture_providers())
        with frozen(et(9, 15)):
            out["premarket_scan_late"] = pub.run_premarket_scan(refresh=True)
        with frozen(et(9, 16)):
            out["event_calendar_refresh"] = pub.run_event_calendar(refresh=True, providers=fixture_providers())
        with frozen(et(9, 20)):
            out["eligibility"] = pub.run_eligibility(providers=fixture_providers())

        # 09:35 freeze: the worker posts CANDIDATES, the snapshot chain runs
        with frozen(et(9, 35, 5)):
            resp = client.post("/v1/snapshots", json=candidates_snapshot(), headers=H(WORKER_TOK))
            assert resp.status_code in (200, 201), resp.text
        snap = client.get(f"/v1/snapshots/candidates-{SESSION}-golden", headers=H(PIPE_TOK)).json()
        chain_ctx = {**worker_ctx(), "installation_id": "pipeline-runner-01"}
        public_chain = make_runner_(client, {**chain_ctx, "source_type": "PUBLIC_OBSERVATION"}, market)
        paper_chain = make_runner_(client, chain_ctx, market)
        symbols = [c["symbol"] for c in snap["payload"]["candidates"] if c.get("static_eligible", True)]
        with frozen(et(9, 36)):
            regime = public_chain.run_market_regime()
            out["open_regime"] = regime
        with frozen(et(9, 36, 10)):
            catalyst = public_chain.run_catalyst_research(symbols)
            out["catalyst_research"] = catalyst
        with frozen(et(9, 36, 30)):
            out["opportunity_ranking"] = paper_chain.run_opportunity_ranking(
                snap, regime.get("existing") if regime.get("created") is False else regime,
                catalyst.get("existing") if catalyst.get("created") is False else catalyst,
                upstream_errors={})
    return out
