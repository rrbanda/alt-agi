"""MCP adapter — Hermes-compatible tool bridge for Altoguarda Intelligence Engine.

Provides tools for all eight agent skills. Calls analytics functions directly
(no HTTP hop for local math). Only intelligence store operations go through HTTP.

No broker orders, shell execution, or deployment capabilities are exposed.

Usage (stdio MCP server):
    python -m alt_agi.tools.mcp_adapter

Configuration (in ~/.hermes/config.yaml):
    mcp_servers:
      alt-agi:
        command: python
        args: ["-m", "alt_agi.tools.mcp_adapter"]
        env:
          ALT_AGI_API_URL: "http://localhost:8090"
          ALT_AGI_API_TOKEN: ""
"""
from __future__ import annotations

import inspect
import json
import sys
from decimal import Decimal
from typing import Any

try:
    from mcp.server.mcpserver import MCPServer as _MCPServer
    _MCP_AVAILABLE = True
except ImportError:
    _MCP_AVAILABLE = False

import httpx

from alt_agi.config import settings
from alt_agi.analytics import market as mkt_analytics
from alt_agi.analytics import ranking as rnk_analytics
from alt_agi.analytics import portfolio as pfl_analytics
from alt_agi.analytics import execution as exc_analytics
from alt_agi.analytics import performance as perf_analytics
from alt_agi.adapters.sec_edgar import SecEdgarAdapter
from alt_agi.adapters.marketaux import MarketauxAdapter


def _d(x: Any) -> Decimal:
    return Decimal(str(x))


def _str_or_none(v: Any) -> Any:
    if isinstance(v, Decimal):
        return str(v)
    return v


def _serialize(obj: Any) -> Any:
    """Recursively serialize Decimal and None for JSON output."""
    if isinstance(obj, dict):
        return {k: _serialize(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_serialize(v) for v in obj]
    if isinstance(obj, Decimal):
        return str(obj)
    return obj


def _api_headers() -> dict[str, str]:
    h = {"Content-Type": "application/json"}
    if settings.API_TOKEN:
        h["Authorization"] = f"Bearer {settings.API_TOKEN}"
    return h


async def _api_get(path: str, params: dict | None = None) -> Any:
    async with httpx.AsyncClient(timeout=settings.HTTP_TIMEOUT_SECONDS) as client:
        resp = await client.get(
            f"{settings.API_URL}{path}",
            headers=_api_headers(),
            params=params or {},
        )
        resp.raise_for_status()
        return resp.json()


async def _api_post(path: str, body: dict) -> Any:
    async with httpx.AsyncClient(timeout=settings.HTTP_TIMEOUT_SECONDS) as client:
        resp = await client.post(
            f"{settings.API_URL}{path}",
            json=body,
            headers=_api_headers(),
        )
        resp.raise_for_status()
        return resp.json()


# ── Tool definitions ──────────────────────────────────────────────────────────

_TOOLS = [
    # ── Intelligence store: snapshots ─────────────────────────────────────────
    {
        "name": "get_snapshot",
        "description": "Retrieve a source snapshot by ID from the intelligence store.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "snapshot_id": {"type": "string"}
            },
            "required": ["snapshot_id"],
        },
    },
    {
        "name": "list_snapshots",
        "description": "List source snapshots. Filter by snapshot_type (SESSION, MARKET, CANDIDATES, PORTFOLIO, EXECUTIONS, PERFORMANCE), session_date (YYYY-MM-DD), or source_type.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "snapshot_type": {"type": "string"},
                "session_date": {"type": "string"},
                "source_type": {"type": "string"},
                "limit": {"type": "integer", "default": 20},
            },
        },
    },
    # ── Intelligence store: intelligence records ───────────────────────────────
    {
        "name": "list_intelligence",
        "description": "List intelligence records. Filter by skill_name, typed_output_type (MarketRegimeAssessment, CatalystAssessment, CandidateRanking, PortfolioContext, PerformanceEvaluation, ExperimentSpecification, ExperimentResult), session_date, strategy_id. Set exclude_expired=false to include expired records.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "skill_name": {"type": "string"},
                "typed_output_type": {"type": "string"},
                "session_date": {"type": "string"},
                "strategy_id": {"type": "string"},
                "exclude_expired": {"type": "boolean", "default": True},
                "exclude_fixtures": {"type": "boolean", "default": True},
                "limit": {"type": "integer", "default": 20},
            },
        },
    },
    {
        "name": "get_intelligence",
        "description": "Retrieve an intelligence record by ID.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "intelligence_id": {"type": "string"}
            },
            "required": ["intelligence_id"],
        },
    },
    {
        "name": "publish_intelligence",
        "description": "Publish a validated typed intelligence record to the store. Required: intelligence_id, skill_name, skill_version, model_id, context, input_snapshot_ids, as_of, valid_until, status (COMPLETE|INSUFFICIENT_DATA), evidence, findings, metrics, typed_output, typed_output_type, summary.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "record": {
                    "type": "object",
                    "description": "Full intelligence record conforming to the IntelligenceRecord schema.",
                }
            },
            "required": ["record"],
        },
    },
    # ── Deterministic analytics (direct function calls, no HTTP) ──────────────
    {
        "name": "calculate_market_analytics",
        "description": "Compute deterministic market features from raw observations: realized volatility, relative strength, opening gap, breadth, intraday trend. All inputs are optional; missing inputs return NaN for that feature.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "spy_returns": {
                    "type": "array",
                    "items": {"type": "number"},
                    "description": "Daily log/simple returns for SPY (list of floats)",
                },
                "qqq_returns": {
                    "type": "array",
                    "items": {"type": "number"},
                    "description": "Daily returns for QQQ (same length as spy_returns)",
                },
                "advance": {"type": "integer", "description": "Advancing issues count"},
                "decline": {"type": "integer", "description": "Declining issues count"},
                "unchanged": {"type": "integer", "description": "Unchanged issues count"},
                "or_open": {"type": "number", "description": "SPY opening range open price"},
                "prev_close": {"type": "number", "description": "SPY prior session close"},
                "bar_opens": {
                    "type": "array",
                    "items": {"type": "number"},
                    "description": "Intraday bar open prices",
                },
                "bar_closes": {
                    "type": "array",
                    "items": {"type": "number"},
                    "description": "Intraday bar close prices (same length as bar_opens)",
                },
            },
        },
    },
    {
        "name": "calculate_ranking",
        "description": "Rank strategy candidates deterministically using weighted scoring. Returns contextual_rank per candidate with feature contributions. Required: candidates list (each with symbol, baseline_rank, and feature values). Optional: weights dict (feature_name -> float).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "candidates": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "symbol": {"type": "string"},
                            "baseline_rank": {"type": "integer"},
                            "relative_volume": {"type": "number"},
                            "or_volume": {"type": "number"},
                            "atr": {"type": "number"},
                            "catalyst_boost": {
                                "type": "number",
                                "description": "Agent-derived contextual feature: 0.15 for CONFIRMED catalyst, 0.05 for UNVERIFIED with corroboration, 0 otherwise. Must be supported by CatalystAssessment evidence_id.",
                            },
                        },
                        "required": ["symbol", "baseline_rank"],
                    },
                },
                "weights": {
                    "type": "object",
                    "description": "Feature weights dict (feature_name -> float). Defaults: {relative_volume:1.0, or_volume:0.5, atr_inverted:0.3, catalyst_boost:0.2}. These are FIXTURE DEFAULTS — reference a validated experiment_result_id for production use.",
                },
                "catalyst_evidence_ids": {
                    "type": "object",
                    "description": "Map of symbol -> evidence_id for non-zero catalyst_boost values. Required for auditability.",
                },
            },
            "required": ["candidates"],
        },
    },
    {
        "name": "calculate_portfolio_metrics",
        "description": "Compute portfolio exposure, position weights, sector weights, and max concentration from a list of positions.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "positions": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "List of position dicts with symbol, quantity, side, price (or notional), strategy_owned.",
                },
                "equity": {"type": "number", "description": "Account equity for weight calculation"},
                "sectors": {
                    "type": "object",
                    "description": "Optional symbol -> sector classification map",
                },
            },
            "required": ["positions"],
        },
    },
    {
        "name": "calculate_execution_metrics",
        "description": "Compute fill ratios, signed adverse slippage (bps), latency, and order outcome summary from order records. BUY adverse slippage = fill > reference price; SELL adverse = fill < reference price.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "orders": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "Order records with symbol, side, status, requested_qty, filled_qty (cumulative), fill_price (optional), reference_price (optional), submitted_at (optional), filled_at (optional).",
                }
            },
            "required": ["orders"],
        },
    },
    {
        "name": "calculate_performance_metrics",
        "description": "Compute closed-trade performance statistics: win/loss counts, gross P&L, expectancy, profit factor, max drawdown, modified Dietz return. Unknown costs remain null — never coerced to zero.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "trades": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "Closed trades with gross_pnl (string or float), net_pnl (optional), costs_known (bool).",
                },
                "equity_curve": {
                    "type": "array",
                    "items": {"type": "number"},
                    "description": "Equity observations for drawdown calculation.",
                },
                "equity_start": {"type": "number"},
                "equity_end": {"type": "number"},
                "deposits": {"type": "number", "default": 0},
                "withdrawals": {"type": "number", "default": 0},
            },
            "required": ["trades"],
        },
    },
    # ── External data adapters ────────────────────────────────────────────────
    {
        "name": "get_sec_filings",
        "description": "Retrieve recent SEC EDGAR filings for a company by ticker symbol. Returns accession_no, form type, filed_at, description. Forms default to 8-K and earnings-related filings.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string", "description": "Ticker symbol (e.g. AAPL)"},
                "forms": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Form types to filter (default: 8-K). E.g. ['8-K', '10-Q']",
                },
                "max_results": {"type": "integer", "default": 10},
            },
            "required": ["symbol"],
        },
    },
    {
        "name": "get_financial_news",
        "description": "Retrieve recent financial news for symbols via Marketaux (requires MARKETAUX_API_TOKEN). Returns available, stale, articles list, and limitations. Returns available=False with explanation when token is not configured.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbols": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Ticker symbols to search news for",
                },
                "max_articles": {"type": "integer", "default": 10},
                "published_after": {
                    "type": "string",
                    "description": "ISO 8601 datetime — only articles after this time",
                },
            },
            "required": ["symbols"],
        },
    },
    # ── Experiment operations ─────────────────────────────────────────────────
    {
        "name": "create_experiment",
        "description": "Register an ExperimentSpecification in the intelligence store. Required: experiment_id, hypothesis, baseline_strategy_id, baseline_strategy_version, baseline_config_digest, observed_problem, proposed_change, acceptance_criteria, out_of_sample_methodology, created_at.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "spec": {
                    "type": "object",
                    "description": "ExperimentSpecification object",
                }
            },
            "required": ["spec"],
        },
    },
    {
        "name": "get_experiment",
        "description": "Retrieve an experiment specification and its results by experiment_id.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "experiment_id": {"type": "string"}
            },
            "required": ["experiment_id"],
        },
    },
    {
        "name": "submit_experiment_results",
        "description": "Submit and store experiment results. Automatically computes metric comparison and checks acceptance criteria. Required: result_id, experiment_id, source_type, baseline_metrics, variant_metrics, metrics_to_compare, is_bar_modeled, volume_approximated, no_intraday_capital_reuse.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "result": {
                    "type": "object",
                    "description": "ExperimentResult fields",
                }
            },
            "required": ["result"],
        },
    },
    # ── DuckDB analytical queries ──────────────────────────────────────────────
    {
        "name": "query_performance_history",
        "description": "Query historical performance evaluation records from DuckDB for a strategy. Returns session-level performance metrics across all recorded sessions.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "strategy_id": {"type": "string", "default": "ALT-ORB-01"},
                "session_date_from": {"type": "string", "description": "YYYY-MM-DD start date"},
                "session_date_to": {"type": "string", "description": "YYYY-MM-DD end date"},
            },
        },
    },
    {
        "name": "query_skill_coverage",
        "description": "Query which skills have intelligence records in DuckDB, their record counts, and first/last run times. Use to audit which skills have been executed for a strategy.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "strategy_id": {"type": "string", "default": "ALT-ORB-01"},
            },
        },
    },
]


# ── Dispatch ──────────────────────────────────────────────────────────────────

async def _dispatch(tool_name: str, arguments: dict[str, Any]) -> Any:
    """Route tool calls to appropriate handler. Never raises — returns error dict on failure."""

    # ── Snapshot store ────────────────────────────────────────────────────────
    if tool_name == "get_snapshot":
        return await _api_get(f"/v1/snapshots/{arguments['snapshot_id']}")

    if tool_name == "list_snapshots":
        params = {k: v for k, v in arguments.items() if v is not None}
        return await _api_get("/v1/snapshots", params)

    # ── Intelligence store ────────────────────────────────────────────────────
    if tool_name == "list_intelligence":
        params = {k: v for k, v in arguments.items() if v is not None}
        return await _api_get("/v1/intelligence", params)

    if tool_name == "get_intelligence":
        return await _api_get(f"/v1/intelligence/{arguments['intelligence_id']}")

    if tool_name == "publish_intelligence":
        return await _api_post("/v1/intelligence", arguments["record"])

    # ── Market analytics (direct call — no HTTP hop) ──────────────────────────
    if tool_name == "calculate_market_analytics":
        result: dict[str, Any] = {}
        spy_returns = [_d(r) for r in arguments.get("spy_returns") or []]
        qqq_returns = [_d(r) for r in arguments.get("qqq_returns") or []]

        if len(spy_returns) >= 2:
            result["spy_realized_vol_annualized"] = str(
                mkt_analytics.realized_volatility_annualized(spy_returns)
            )
        else:
            result["spy_realized_vol_annualized"] = None

        if spy_returns and qqq_returns and len(spy_returns) == len(qqq_returns):
            result["qqq_relative_strength"] = str(
                mkt_analytics.relative_strength(qqq_returns, spy_returns)
            )

        advance = arguments.get("advance")
        decline = arguments.get("decline")
        if advance is not None and decline is not None:
            b = mkt_analytics.market_breadth(
                int(advance), int(decline), int(arguments.get("unchanged") or 0)
            )
            result["breadth"] = {k: str(v) if isinstance(v, Decimal) else v for k, v in b.items()}

        if arguments.get("or_open") is not None and arguments.get("prev_close") is not None:
            result["opening_gap"] = str(
                mkt_analytics.opening_gap(_d(arguments["prev_close"]), _d(arguments["or_open"]))
            )

        bar_opens = arguments.get("bar_opens")
        bar_closes = arguments.get("bar_closes")
        if bar_opens and bar_closes:
            opens = [_d(o) for o in bar_opens]
            closes = [_d(c) for c in bar_closes]
            trend = mkt_analytics.intraday_trend(opens, closes)
            result["intraday_trend"] = {
                k: str(v) if isinstance(v, Decimal) else v for k, v in trend.items()
            }

        return result

    # ── Ranking (direct call — no HTTP hop) ──────────────────────────────────
    if tool_name == "calculate_ranking":
        candidates = arguments["candidates"]
        weight_input = arguments.get("weights") or {
            "relative_volume": 1.0,
            "or_volume": 0.5,
            "atr_inverted": 0.3,
            "catalyst_boost": 0.2,
        }
        weights = {k: _d(v) for k, v in weight_input.items()}

        # Separate positive and inverted features
        extractors = {
            "relative_volume": lambda c: float(c.get("relative_volume") or 0),
            "or_volume": lambda c: float(c.get("or_volume") or 0),
            "atr_inverted": lambda c: -float(c.get("atr") or 0),
            "catalyst_boost": lambda c: float(c.get("catalyst_boost") or 0),
        }

        ranked = rnk_analytics.rank_candidates(candidates, weights, extractors)
        catalyst_evidence = arguments.get("catalyst_evidence_ids") or {}

        # Annotate catalyst contributions with evidence
        for entry in ranked:
            sym = entry["symbol"]
            if entry.get("raw_features", {}).get("catalyst_boost", 0) != 0:
                entry["catalyst_evidence_id"] = catalyst_evidence.get(sym)

        return {"rankings": _serialize(ranked), "candidate_count": len(ranked)}

    # ── Portfolio metrics (direct call) ───────────────────────────────────────
    if tool_name == "calculate_portfolio_metrics":
        positions = arguments["positions"]
        equity = _d(arguments.get("equity") or 0)
        sectors = arguments.get("sectors") or {}
        result: dict[str, Any] = {}
        if positions and equity > 0:
            result["gross_exposure"] = str(pfl_analytics.gross_exposure(positions))
            result["net_exposure"] = str(pfl_analytics.net_exposure(positions))
            w = pfl_analytics.position_weights(positions, equity)
            result["position_weights"] = {k: str(v) for k, v in w.items()}
            result["max_concentration"] = str(pfl_analytics.max_concentration(w))
            sw = pfl_analytics.sector_weights(positions, sectors, equity)
            result["sector_weights"] = {k: str(v) for k, v in sw.items()}
        else:
            result["note"] = "No positions or zero equity"
        return result

    # ── Execution metrics (direct call) ───────────────────────────────────────
    if tool_name == "calculate_execution_metrics":
        orders = arguments["orders"]
        summary = exc_analytics.order_outcome_summary(orders)
        return {k: str(v) if isinstance(v, Decimal) else v for k, v in summary.items()}

    # ── Performance metrics (direct call) ─────────────────────────────────────
    if tool_name == "calculate_performance_metrics":
        trades = arguments.get("trades") or []
        for t in trades:
            t.setdefault("costs_known", False)

        stats = perf_analytics.trade_statistics(trades)

        equity_curve = [_d(e) for e in (arguments.get("equity_curve") or [])]
        if equity_curve:
            stats["max_drawdown"] = perf_analytics.maximum_drawdown(equity_curve)

        if arguments.get("equity_start") is not None and arguments.get("equity_end") is not None:
            mdr = perf_analytics.cash_flow_aware_return(
                _d(arguments["equity_start"]),
                _d(arguments["equity_end"]),
                _d(arguments.get("deposits") or 0),
                _d(arguments.get("withdrawals") or 0),
            )
            stats["modified_dietz_return"] = mdr

        return {k: str(v) if isinstance(v, Decimal) else v for k, v in stats.items()}

    # ── SEC EDGAR adapter ─────────────────────────────────────────────────────
    if tool_name == "get_sec_filings":
        import asyncio
        edgar = SecEdgarAdapter()
        symbol = arguments["symbol"]
        forms = arguments.get("forms") or ["8-K"]
        max_results = int(arguments.get("max_results") or 10)
        cik = await edgar.cik_for_ticker(symbol)
        if not cik:
            return {
                "available": False,
                "symbol": symbol,
                "filings": [],
                "limitation": f"CIK not found for symbol {symbol!r}",
            }
        filings = await edgar.recent_filings(cik, forms=forms, max_results=max_results)
        return {"available": True, "symbol": symbol, "cik": cik, "filings": filings}

    # ── Marketaux adapter ─────────────────────────────────────────────────────
    if tool_name == "get_financial_news":
        from datetime import datetime, timezone
        marketaux = MarketauxAdapter()
        symbols = arguments["symbols"]
        max_articles = int(arguments.get("max_articles") or 10)
        published_after_str = arguments.get("published_after")
        published_after = None
        if published_after_str:
            published_after = datetime.fromisoformat(published_after_str)
        return await marketaux.news_for_symbols(
            symbols, max_articles=max_articles, published_after=published_after
        )

    # ── Experiment operations ─────────────────────────────────────────────────
    if tool_name == "create_experiment":
        return await _api_post("/v1/experiments", arguments["spec"])

    if tool_name == "get_experiment":
        return await _api_get(f"/v1/experiments/{arguments['experiment_id']}")

    if tool_name == "submit_experiment_results":
        result = arguments["result"]
        experiment_id = result.get("experiment_id")
        if not experiment_id:
            return {"error": "result.experiment_id is required"}
        return await _api_post(f"/v1/experiments/{experiment_id}/results", result)

    # ── DuckDB historical queries — routed through HTTP API (MCP runs in separate process) ──
    if tool_name == "query_performance_history":
        params: dict = {
            "strategy_id": arguments.get("strategy_id", "ALT-ORB-01"),
            "skill_name": "performance-evaluation",
            "typed_output_type": "PerformanceEvaluation",
            "limit": 200,
        }
        if arguments.get("session_date_from"):
            params["recorded_after"] = arguments["session_date_from"]
        if arguments.get("session_date_to"):
            params["recorded_before"] = arguments["session_date_to"]
        return await _api_get("/v1/intelligence/history", params)

    if tool_name == "query_skill_coverage":
        return await _api_get("/v1/intelligence/skill-coverage", {
            "strategy_id": arguments.get("strategy_id", "ALT-ORB-01"),
        })

    return {"error": f"Unknown tool: {tool_name}"}


# ── MCP server entry ──────────────────────────────────────────────────────────

def run_mcp_server():
    """Start the MCP stdio server using the MCPServer 2.x API."""
    if not _MCP_AVAILABLE:
        print("ERROR: mcp package not installed. Run: pip install mcp>=2.0.0", file=sys.stderr)
        sys.exit(1)

    import asyncio

    server = _MCPServer("alt-agi-intelligence")

    # Register each tool as an async callable with its description
    for tool_def in _TOOLS:
        tool_name = tool_def["name"]
        tool_desc = tool_def["description"]

        # Build a handler whose signature mirrors the tool's declared inputSchema.
        # MCPServer 2.x (func_metadata) derives its argument-validation model from
        # the handler signature — a bare **kwargs handler becomes a required field
        # literally named "kwargs", so every tool call fails validation. Explicit
        # per-property parameters keep advertised schemas and validation correct.
        def _make_handler(name: str, tool_def: dict[str, Any]):
            schema = tool_def.get("inputSchema", {})
            properties: dict[str, Any] = schema.get("properties", {})
            required: set[str] = set(schema.get("required", []))

            parameters = [
                inspect.Parameter(
                    prop,
                    inspect.Parameter.KEYWORD_ONLY,
                    default=(inspect.Parameter.empty if prop in required else None),
                    annotation=Any,
                )
                for prop in sorted(properties)
            ]

            async def _handler(**kwargs: Any) -> str:
                try:
                    result = await _dispatch(name, kwargs)
                except Exception as exc:
                    result = {"error": str(exc), "tool": name}
                return json.dumps(result, default=str, indent=2)

            _handler.__signature__ = inspect.Signature(parameters, return_annotation=str)
            _handler.__name__ = name
            _handler.__doc__ = tool_def["description"]
            return _handler

        server.add_tool(_make_handler(tool_name, tool_def), name=tool_name, description=tool_desc)

    asyncio.run(server.run_stdio_async())


if __name__ == "__main__":
    run_mcp_server()
