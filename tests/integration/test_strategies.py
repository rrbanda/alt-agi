"""The strategy shelf and ALT-ORB-01's tear sheet: assembled only from evidence alt-agi holds —
the catalog, the current configuration's own backtest, the forward paper record — every number cited."""

from __future__ import annotations

from alt_agi.config import settings
from alt_agi.services.snapshots import snapshot_row
from alt_agi.storage.repos.snapshots import SnapshotRepo
from tests.integration.test_agent_tier import client, db, mcp_session  # noqa: F401 — fixtures
from tests.integration.test_experiment_loop import (  # noqa: F401 — fixtures
    ALL_PHASES,
    HERMES_TOK,
    READ_TOK,
    RESEARCH_TOK,
    RUNNER_TOK,
    H,
    _claim,
    _corner_result,
    _exp,
    _publish_catalog,
    auth_on,
    clock,
)


async def _trades(db, day: str, pnls: list[float], sid: str | None = None) -> None:  # noqa: F811
    body = {"snapshot_id": sid or f"to-{day}", "snapshot_type": "TRADE_OUTCOME",
            "context": {"installation_id": "alt-backend", "environment": "paper", "account_ref": "ACCT",
                        "strategy_id": "ALT-ORB-01", "strategy_version": "1", "config_digest": "d",
                        "session_id": f"s-{day}", "session_date": day, "data_feed": "iex",
                        "source_type": "PAPER_ACTUAL"},
            "observed_at": f"{day}T21:10:00Z", "available_at": f"{day}T21:10:00Z", "quality": "COMPLETE",
            "source_ref": "test", "payload": {"session_date": day, "closed_trades": [
                {"symbol": f"S{i}", "gross_pnl": p, "quantity": 10} for i, p in enumerate(pnls)]}}  # fmt: skip
    assert await SnapshotRepo(db).insert(snapshot_row(body)) == "created"


async def test_the_shelf_names_orb_at_its_stage(client, db):  # noqa: F811
    r = await client.get("/v1/strategies", headers=H(READ_TOK))
    assert r.status_code == 200
    [orb] = r.json()["strategies"]
    assert orb["strategy_id"] == "ALT-ORB-01" and orb["stage"] == "paper" and orb["mode"] == "autonomous"
    assert orb["executed_by"] == "alt-backend" and "paper" in orb["stage_meaning"].lower()


async def test_an_empty_tear_sheet_says_what_is_missing(client, db):  # noqa: F811
    sheet = (await client.get("/v1/strategies/ALT-ORB-01", headers=H(READ_TOK))).json()
    assert sheet["configuration"] is None and sheet["backtest"]["available"] is False
    assert sheet["forward"]["sessions"] == 0
    missing = " ".join(sheet["evidence_status"]["missing"])
    assert "no backtest" in missing and "forward record 0 sessions" in missing
    assert sheet["evidence_status"]["complete"] is False and "not a recommendation" in sheet["disclaimer"]
    assert (await client.get("/v1/strategies/NOPE", headers=H(READ_TOK))).status_code == 404
    assert (await client.get("/v1/strategies/ALT-ORB-01", params={"environment": "public"},
                             headers=H(READ_TOK))).status_code == 422


async def test_the_tear_sheet_cites_the_configurations_own_backtest_and_the_forward_record(client, db, clock):  # noqa: F811
    await _publish_catalog(client)
    r = await client.post("/v1/experiments", json=_exp("e-ts", {"overrides": {"rvol_min": 1.5}}), headers=H(RESEARCH_TOK))
    assert r.status_code == 201, r.text
    for _phase in ("primary", "replication"):
        claim = await _claim(client, ALL_PHASES)
        await client.post("/v1/experiments/e-ts/runner-result", json=_corner_result(claim), headers=H(RUNNER_TOK))
    await _trades(db, "2030-01-02", [30.0, -80.0])
    await _trades(db, "2030-01-03", [50.0])
    await _trades(db, "2030-01-03", [50.0, 20.0], sid="to-2030-01-03-v2")  # the latest per session wins
    sheet = (await client.get("/v1/strategies/ALT-ORB-01", headers=H(READ_TOK))).json()

    conf = sheet["configuration"]
    assert conf["catalog_version"] and {p["name"] for p in conf["parameters"]} >= {"rvol_min"}
    assert "status" in conf["fidelity"]
    bt = sheet["backtest"]
    assert bt["available"] is True and {"primary", "replication"} <= set(bt)
    base = bt["primary"]["baseline"]
    assert {"full", "in_sample", "out_of_sample"} <= set(base) and base["out_of_sample"]["n_trades"] > 0
    assert bt["primary"]["result_id"].startswith("e-ts-") and bt["primary"]["recorded_at"]

    fwd = sheet["forward"]
    assert fwd["sessions"] == 2 and fwd["first_session"] == "2030-01-02" and fwd["last_session"] == "2030-01-03"
    assert fwd["statistics"]["closed_trade_count"] == 4          # 2 + 2 (the corrected 01-03 snapshot)
    assert fwd["cumulative_gross_pnl"] == "20.0" and fwd["max_drawdown_gross"] == "-50.0"
    assert fwd["worst_sessions"] == [{"session_date": "2030-01-02", "gross_pnl": "-50.0"}]
    assert fwd["source_snapshot_ids"] == ["to-2030-01-02", "to-2030-01-03-v2"]

    assert "intelligence_gate" in sheet["ai_layer"] and isinstance(sheet["ai_layer"]["levers"], list)
    assert sheet["experiments"]["total"] >= 1
    missing = " ".join(sheet["evidence_status"]["missing"])
    assert f"< {settings.EXPERIMENT_FORWARD_MIN_DAYS}" in missing   # 2 forward sessions is not a record yet


async def test_agents_read_the_tear_sheet_through_mcp(client, db):  # noqa: F811
    async with mcp_session(HERMES_TOK) as sess:
        shelf = await sess.call_tool("get_strategy", {})
        assert not shelf.is_error and shelf.structured_content["strategies"][0]["strategy_id"] == "ALT-ORB-01"
        sheet = await sess.call_tool("get_strategy", {"strategy_id": "ALT-ORB-01"})
        assert not sheet.is_error and sheet.structured_content["strategy"]["stage"] == "paper"


async def test_the_person_sets_live_criteria_and_the_card_checks_them(client, db):  # noqa: F811
    from tests.integration.test_experiment_loop import ADMIN_TOK  # noqa: PLC0415

    body = {"min_forward_sessions": 2, "min_forward_trades": 3, "max_drawdown_gross": 100,
            "require_replication": True, "note": "my bar"}  # fmt: skip
    assert (await client.put("/v1/strategies/ALT-ORB-01/live-criteria", json=body, headers=H(HERMES_TOK))).status_code == 403
    assert (await client.put("/v1/strategies/ALT-ORB-01/live-criteria", json=body, headers=H(READ_TOK))).status_code == 403
    assert (await client.put("/v1/strategies/NOPE/live-criteria", json=body, headers=H(ADMIN_TOK))).status_code == 404
    assert (await client.put("/v1/strategies/ALT-ORB-01/live-criteria", json={"min_forward_sessions": 0},
                             headers=H(ADMIN_TOK))).status_code == 422
    r = await client.put("/v1/strategies/ALT-ORB-01/live-criteria", json=body, headers=H(ADMIN_TOK))
    assert r.status_code == 200 and r.json()["created"] is True
    assert (await client.get("/v1/strategies/ALT-ORB-01", headers=H(READ_TOK))).json()["readiness"]["all_met"] is False
    await _trades(db, "2030-01-02", [30.0, -80.0])
    await _trades(db, "2030-01-03", [50.0, 20.0])
    card = (await client.get("/v1/strategies/ALT-ORB-01", headers=H(READ_TOK))).json()["readiness"]
    by = {x["criterion"]: x["met"] for x in card["results"]}
    assert by == {"min_forward_sessions": True, "min_forward_trades": True, "max_drawdown_gross": True,
                  "require_replication": False}  # fmt: skip   (no replicated backtest yet)
    assert card["unmet"] == ["require_replication"] and card["set_by"] == "operator"
    assert "your decision" in card["note"]
