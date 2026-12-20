"""Agent-tier cost: token usage reporting (no budget) and trimmed MCP payloads.

Live reference: a regime-review run used ~72k tokens (an earlier untrimmed run 278k).
Read-tool payloads are re-sent to the model every turn, so their size is the main
cost lever — these tests pin typical payload sizes under explicit thresholds.
"""
from __future__ import annotations

import json

import pytest

from alt_agi.adapters.agent_harness import RunResult
from alt_agi.agent_tier import service
from alt_agi.agent_tier.usage import usage_state
from alt_agi.config import settings
from alt_agi.storage.agent_runs import AgentRunRepo, run_tokens
from tests.integration.test_agent_tier import (  # noqa: F401 — fixtures
    ADMIN_TOK, ET, HERMES_TOK, PIPE_TOK, H, _activate, _fake_run_skill, _gw_completed, _wait_finished,
    auth_on, client, db, mcp_session,
)
from tests.integration.test_data_integrity import _intel, _snap



@pytest.fixture(autouse=True)
def _gateway_up(monkeypatch):
    """Scheduled starts are gated on a gateway probe; the fake harness is always 'up'."""
    from alt_agi.agent_tier import gateway as _gw

    async def _up(**_kw):
        return {"configured": True, "up": True, "error": None}
    monkeypatch.setattr(_gw, "probe", _up)

async def _spend(db, tokens: int, *, run_id: str = "agr_spent0001", skill: str = "session-debrief") -> None:
    """A finished run started today (ET) that used ``tokens``."""
    repo = AgentRunRepo(db)
    await repo.create(run_id=run_id, skill=skill, trigger="on_demand", args={}, session_date=None,
                      requested_by="op")
    await repo.finish(run_id, status="completed", usage={"total_tokens": tokens})


def _counter(metric, **labels) -> float:
    return (metric.labels(**labels) if labels else metric)._value.get()


@pytest.mark.parametrize("usage,expected", [
    ({"total_tokens": 72000}, 72000),
    ({"input_tokens": 60000, "output_tokens": 12000}, 72000),
    ({"prompt_tokens": 100, "completion_tokens": 20}, 120),
    ({}, 0), (None, 0), ({"total_tokens": "bad"}, 0),
])
def test_run_tokens(usage, expected):
    assert run_tokens(usage) == expected


# ── token usage (reported; no budget) ────────────────────────────────────────

async def test_usage_state_counts_todays_usage_with_constant_unlimited_limits(db):
    await _spend(db, 72_000, run_id="agr_a")
    await _spend(db, 50_000, run_id="agr_b")
    state = await usage_state()
    assert state["used_tokens"] == 122_000 and state["runs_today"] == 2
    # the former budget fields stay (payload compatibility) with constant values
    assert state["unlimited"] is True and state["can_start_run"] is True
    assert state["daily_budget_tokens"] is None and state["max_tokens_per_run"] is None
    assert state["remaining_tokens"] is None


async def test_heavy_usage_never_refuses_or_skips_a_run(db, monkeypatch):
    """No token budget: a day with heavy usage still starts on-demand and scheduled runs."""
    monkeypatch.setattr(service.agent_harness, "run_skill", _fake_run_skill(publish=False, status="failed"))
    await _spend(db, 50_000_000)
    run_id = await service.start_run("session-debrief", {}, trigger="on_demand", requested_by="op")
    row = await _wait_finished(run_id)
    assert row["status"] == "failed"  # started and ran (the fake run fails), not skipped


async def test_run_usage_is_recorded_without_a_cap_flag(db, monkeypatch):
    from alt_agi.observability import AGENT_TOKENS
    inner = _fake_run_skill(publish=True)

    async def _costly(*a, **k):
        result = await inner(*a, **k)
        result.usage = {"input_tokens": 190_000, "output_tokens": 10_000}
        return result
    monkeypatch.setattr(service.agent_harness, "run_skill", _costly)
    monkeypatch.setattr(service.agent_harness, "get_run_status", _gw_completed)
    tokens = _counter(AGENT_TOKENS)
    run_id = await service.start_run("session-debrief", {"session_date": "2026-12-15"},
                                     trigger="on_demand", requested_by="op")
    row = await _wait_finished(run_id)
    assert row["verified"] is True
    assert row["runtime"]["tokens"] == 200_000
    assert "over_token_cap" not in row["runtime"] and "token_cap" not in row["runtime"]
    assert _counter(AGENT_TOKENS) == tokens + 200_000


def test_retired_budget_env_vars_are_ignored(monkeypatch, caplog):
    """alt-backend may still set the retired env vars: they parse to nothing and startup
    only logs a note."""
    import logging

    from alt_agi import main
    from alt_agi.config import Settings
    from alt_agi.config.retired import RETIRED_ENV_VARS

    for name in RETIRED_ENV_VARS:
        monkeypatch.setenv(name, "400000")
    fresh = Settings()
    assert not hasattr(fresh, "AGENT_DAILY_TOKEN_BUDGET") and not hasattr(fresh, "AGENT_MAX_TOKENS_PER_RUN")
    caplog.set_level(logging.INFO, logger="alt_agi.main")
    main._validate_startup_config()
    notes = [r.getMessage() for r in caplog.records if "retired" in r.getMessage()]
    assert notes and all(name in notes[0] for name in RETIRED_ENV_VARS)


# ── MCP payload trimming ─────────────────────────────────────────────────────

def _text(res) -> str:
    assert not res.is_error, res.content
    return res.content[0].text


async def _seed_records(client, n: int = 10) -> None:
    for i in range(n):
        body = _intel(f"det-regime-{i:02d}", skill_name=f"skill-{i:02d}",
                      summary="Regime BULLISH: breadth strong, VIX subdued. " * 8,
                      findings=[{"finding": f"finding {j} " * 10, "evidence_ids": []} for j in range(15)],
                      metrics={f"m{j}": j * 1.5 for j in range(40)},
                      limitations=[f"limitation {j}" for j in range(10)])
        r = await client.post("/v1/intelligence", json=body, headers=H(PIPE_TOK))
        assert r.status_code == 201, r.text


async def test_list_intelligence_returns_compact_summaries(db, client):
    run_id = await _activate()
    await _seed_records(client)
    async with mcp_session(HERMES_TOK) as sess:
        res = await sess.call_tool("list_intelligence", {"limit": 10})
        full = await sess.call_tool("list_intelligence", {"limit": 10, "include_full": True})
    text, full_text = _text(res), _text(full)
    data = res.structured_content
    assert len(data["items"]) == 10 and data["summarized"] is True
    item = data["items"][0]
    assert {"intelligence_id", "typed_output_type", "status", "as_of", "summary", "key_fields"} <= set(item)
    assert item["key_fields"]["direction"] and "findings" not in item and "metrics" not in item
    assert "\n" not in text and ": " not in text[:200]            # compact JSON, not indent=2
    assert json.loads(text) == data                                # text == structured content
    assert len(text.encode()) < 8_000, len(text.encode())          # typical payload threshold
    assert len(text) < len(full_text) / 3
    # the ledger holds the digest of exactly what was shown
    from alt_agi.agent_tier.evidence import ledger
    from alt_agi.storage.evidence_ledger import payload_digest
    rows = await ledger().list_for_run(run_id, include_payload=True)
    shown = {k: v for k, v in data.items() if k not in ("evidence_id", "evidence_payload_sha256")}
    assert rows[0]["payload_sha256"] == payload_digest(shown) and rows[0]["args"]["include_full"] is False


async def test_list_snapshots_returns_metadata_and_shape(db, client):
    await _activate()
    cands = [{"symbol": f"S{i}", "gap_pct": "2.5", "rvol": "3.1", "premarket_volume": 120000,
              "float_shares": 50_000_000, "notes": "x" * 80} for i in range(60)]
    for i in range(5):
        r = await client.post("/v1/snapshots", json=_snap(f"snap-c-{i}", payload={"candidates": cands}),
                              headers=H(PIPE_TOK))
        assert r.status_code == 201, r.text
    async with mcp_session(HERMES_TOK) as sess:
        res = await sess.call_tool("list_snapshots", {"snapshot_type": "CANDIDATES"})
        full = await sess.call_tool("list_snapshots", {"snapshot_type": "CANDIDATES", "include_payload": True})
    text = _text(res)
    items = res.structured_content["items"]
    assert len(items) == 5 and items[0]["payload_shape"] == {"candidates": 60}
    assert "payload" not in items[0]
    assert len(text.encode()) < 3_000, len(text.encode())
    assert len(_text(full)) > 10 * len(text)


async def test_daily_market_data_drops_unused_columns(db, monkeypatch):
    await _activate(skill="pipeline-audit")
    from alt_agi.api import market_data

    seen = {}

    async def _bars(symbols, days, before=None):
        seen["days"] = days
        n = days
        return {"symbols": {s: {"available": True, "symbol": s, "bar_count": n,
                                "dates": [f"2026-12-{d:02d}" for d in range(1, n + 1)],
                                "closes": ["601.123456"] * n, "opens": ["600.1"] * n, "highs": ["603.2"] * n,
                                "lows": ["599.9"] * n, "volumes": [81234567] * n,
                                "returns": ["0.001234567890123456789012345678"] * (n - 1), "latest_close": "601.12",
                                "sma_50": "590.1", "sma_200": "560.2"} for s in symbols},
                "source_type": "PUBLIC_OBSERVATION", "retrieved_at": "2026-12-16T21:00:00Z",
                "limitations": [], "data_errors": [], "data_status": "ok"}
    monkeypatch.setattr(market_data._yahoo, "daily_bars", _bars)
    async with mcp_session(HERMES_TOK) as sess:
        res = await sess.call_tool("get_market_data", {"kind": "daily", "symbols": ["SPY", "QQQ", "IWM", "VIX"]})
        wide = await sess.call_tool("get_market_data", {"kind": "daily", "symbols": ["SPY", "QQQ", "IWM", "VIX"],
                                                        "include_ohlcv": True})
    assert seen["days"] == 10                                      # minimal default window
    spy = res.structured_content["symbols"]["SPY"]
    assert {"dates", "closes", "returns", "latest_close"} <= set(spy)
    assert not {"opens", "highs", "lows", "volumes"} & set(spy)
    assert "opens" in wide.structured_content["symbols"]["SPY"]
    assert len(_text(res).encode()) < 4_000, len(_text(res).encode())
    assert spy["returns"][0] == "0.001235" and spy["closes"][0] == "601.1235"
    assert len(_text(res)) < 0.7 * len(_text(wide))


async def test_news_payload_is_clipped(db, monkeypatch):
    await _activate(skill="catalyst-review")
    from alt_agi.api import market_data

    async def _news(symbols, max_articles):
        return {"available": True, "articles": [
            {"uuid": f"u{i}", "title": "Headline", "description": "d" * 5000, "published_at": "2026-12-16",
             "source": "wire", "url": "https://example.com/a", "symbols": symbols, "relevance_score": 1}
            for i in range(max_articles)], "limitations": [], "data_errors": []}
    monkeypatch.setattr(market_data._marketaux, "news_for_symbols", _news)
    async with mcp_session(HERMES_TOK) as sess:
        res = await sess.call_tool("get_market_data", {"kind": "news", "symbols": ["NVDA"]})
    arts = res.structured_content["articles"]
    assert len(arts) == 5 and len(arts[0]["description"]) <= 400 and "uuid" not in arts[0]
    assert len(_text(res).encode()) < 4_000


def test_skills_only_use_mcp_limits_the_tools_accept():
    """Skill procedures must not ask for list sizes the trimmed tools refuse."""
    import pathlib
    import re
    for path in pathlib.Path("skills").glob("*/SKILL.md"):
        for m in re.finditer(r"\blimit=(\d+)", path.read_text()):
            assert int(m.group(1)) <= 25, (path, m.group(0))
        for m in re.finditer(r"\bmax_results=(\d+)", path.read_text()):
            assert int(m.group(1)) <= 20, (path, m.group(0))
