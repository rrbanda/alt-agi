"""Attention lists from the stored premarket gap scan: a neutral flag in the decision check and
attention buys in the habits report. No scan stored → not classified (None / counted)."""

from __future__ import annotations

from datetime import UTC, datetime

from tests.integration.test_agent_tier import client, db, mcp_session  # noqa: F401 — fixtures
from tests.integration.test_decision_check import (  # noqa: F401 — fixtures
    POT,
    TODAY,
    UI_TOK,
    H,
    _q,
    _setup,
    auth_on,
    persons_on,
)
from tests.integration.test_experiment_loop import PIPE_TOK
from tests.integration.test_habits import D1, D2


async def _scan(client, day, symbols) -> None:  # noqa: F811
    now = datetime.now(UTC).isoformat()
    body = {
        "intelligence_id": f"premarket-scan-{day}", "producer_run_id": f"pipeline-runner-{day}",
        "skill_name": "premarket-scan", "skill_version": "1", "model_id": "deterministic",
        "context": {"installation_id": "it", "environment": "public", "account_ref": "acct", "strategy_id": "__market__",
                    "strategy_version": "1", "config_digest": "cd", "data_feed": "public",
                    "source_type": "PUBLIC_OBSERVATION", "session_date": day.isoformat()},
        "input_snapshot_ids": [], "as_of": now, "valid_until": "2099-01-01T00:00:00Z", "status": "COMPLETE",
        "evidence": [], "findings": [], "metrics": {}, "typed_output_type": "PremktScanResult", "summary": "s",
        "typed_output": {"session_date": day.isoformat(), "scan_time": now, "total_scanned": len(symbols),
                         "candidates": [{"symbol": s, "close": 10.0, "gap_pct": 5.0, "rank": i + 1,
                                         "static_eligible": True} for i, s in enumerate(symbols)]},
    }  # fmt: skip
    r = await client.post("/v1/intelligence", json=body, headers=H(PIPE_TOK))
    assert r.status_code == 201, r.text


async def test_the_decision_check_flags_a_name_on_todays_scan_neutrally(client, db):  # noqa: F811
    await _setup(client)
    assert (await client.get("/v1/persons/me/decision-check", params=_q(), headers=H(UI_TOK))).json()[
        "on_attention_list"
    ] is None  # no scan stored: not classified
    await _scan(client, TODAY, ["NVDA", "AMD"])
    check = (await client.get("/v1/persons/me/decision-check", params=_q(), headers=H(UI_TOK))).json()
    assert check["on_attention_list"] is True
    other = (await client.get("/v1/persons/me/decision-check", params={**_q(), "symbol": "MSFT"},
                              headers=H(UI_TOK))).json()  # fmt: skip
    assert other["on_attention_list"] is False


async def test_attention_buys_are_counted_from_the_stored_scans(client, db):  # noqa: F811
    await _setup(client)
    await _scan(client, D1, ["NVDA"])
    fills = [
        {"fill_id": "b1", "symbol": "NVDA", "side": "buy", "quantity": "10", "price": "200", "filled_at": f"{D1}T15:00:00Z"},
        {"fill_id": "s1", "symbol": "NVDA", "side": "sell", "quantity": "10", "price": "190", "filled_at": f"{D2}T15:00:00Z"},
        {"fill_id": "b2", "symbol": "MSFT", "side": "buy", "quantity": "1", "price": "400", "filled_at": f"{D2}T15:00:00Z"},
    ]  # fmt: skip
    r = await client.post("/v1/persons/me/changes/holdings", json={"strategy_id": POT, "fills_added": fills},
                          headers=H(UI_TOK))  # fmt: skip
    assert r.status_code == 200, r.text
    att = (await client.get("/v1/persons/me/habits", params={"strategy_id": POT}, headers=H(UI_TOK))).json()[
        "attention"
    ]
    assert (att["buys"], att["attention_buys"], att["buys_without_a_stored_list"]) == (2, 1, 1)
    assert att["attention_trips"] == 1 and att["attention_trips_pnl"] == "-100.00"
