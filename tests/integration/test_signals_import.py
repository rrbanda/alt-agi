"""Best-effort post-close SIGNALS import and the lever registry counts it unlocks
(entries a lever blocked outright, breakouts a skip lever vetoed). Synthetic data."""
from __future__ import annotations

import copy

import pytest

from alt_agi.agent_tier import post_close_import
from alt_agi.analytics.lever_value import signal_counts
from alt_agi.config import settings
from alt_agi.storage.duckdb_repositories import SnapshotRepo
from tests.integration.test_agent_review_fixes import _reset_state  # noqa: F401 — fixture
from tests.integration.test_agent_tier import READ_TOK, H, auth_on, client, db  # noqa: F401
from tests.integration.test_decision_import import AT, FX, SD, SID, DecisionBackend

BLOCK = [{"lever_id": "doubtful_sizing", "source": "alt-agi", "mode": "active", "applied": True,
          "qty_before": 2, "qty_after": 1, "factor": "0.5", "detail": "tier=doubtful"}]
SIGNALS = [
    {"signal_id": "s1", "symbol": "AAAA", "decision": "ENTRY_SUBMITTED", "lever_effects": []},
    {"signal_id": "s2", "symbol": "BBBB", "decision": "CATALYST_VETO:OFFERING_PRICED", "lever_effects": []},
    {"signal_id": "s3", "symbol": "CCCC", "decision": "ELIGIBILITY_EXCLUDED:HALTED", "lever_effects": []},
    {"signal_id": "s4", "symbol": "DDDD", "decision": "BELOW_MIN_QUANTITY_AFTER_INTEL:1", "lever_effects": BLOCK},
    {"signal_id": "s5", "symbol": "EEEE", "decision": "MAX_OPEN_POSITIONS", "lever_effects": []},
]


class SignalsBackend(DecisionBackend):
    def __init__(self, signals=None, **kw):
        super().__init__(**kw)
        self.signals = SIGNALS if signals is None else signals

    async def get_signals(self, session_id):
        self.calls.append("signals")
        snap = copy.deepcopy(FX["decision_export"])
        snap["snapshot_type"] = "SIGNALS"
        snap["snapshot_id"] = snap["content_digest"] = f"backend-sig-{len(self.calls)}"
        snap["payload"] = {"signals": copy.deepcopy(self.signals), "signal_count": len(self.signals)}
        return snap


async def _rows(db):
    return await db.run_async(lambda: db._db.execute(
        "SELECT snapshot_id, session_id FROM snapshots WHERE snapshot_type='SIGNALS'").fetchall())


async def test_signals_imported_once_deterministic(db, monkeypatch):
    monkeypatch.setattr(settings, "BACKEND_BASE_URL", "http://reader:8000")
    fake = SignalsBackend()
    st = await post_close_import.maybe_import(AT, adapter=fake)
    assert st["status"] == "complete"
    expected = post_close_import.signals_snapshot_id(SID, SIGNALS)
    assert await _rows(db) == [(expected, SID)]
    stored = await SnapshotRepo(db).get_by_id(expected)
    assert stored["payload"]["signals"][3]["lever_effects"] == BLOCK
    # a second import finds it (no duplicate)
    st2 = post_close_import._initial(SD)
    assert await post_close_import.import_signals(st2, fake) in ("exists", "stored")
    assert len(await _rows(db)) == 1


async def test_empty_and_unavailable_signals(db, monkeypatch):
    st = {"session_id": SID}
    assert await post_close_import.import_signals(st, SignalsBackend(signals=[])) == "empty"
    assert await _rows(db) == []

    class Broken(SignalsBackend):
        async def get_signals(self, session_id):
            return {"snapshot_type": "OTHER"}
    st = {"session_id": SID}
    assert await post_close_import.import_signals(st, Broken()) == "unavailable"


def test_signal_counts():
    snaps = [{"snapshot_id": "x", "environment": "paper", "session_date": SD, "recorded_at": "1",
              "payload": {"session_date": SD, "signals": SIGNALS}}]
    blocked, skipped, n = signal_counts(snaps)
    assert blocked == {"doubtful_sizing": 1}
    assert skipped == {"catalyst_veto": 1, "eligibility_exclusion": 1} and n == 1


async def test_registry_reports_blocked_and_skipped(db, client, monkeypatch):
    monkeypatch.setattr(settings, "BACKEND_BASE_URL", "http://reader:8000")
    await post_close_import.maybe_import(AT, adapter=SignalsBackend())
    body = (await client.get("/v1/analytics/levers", headers=H(READ_TOK))).json()
    lv = {x["lever_id"]: x for x in body["levers"]}
    assert lv["doubtful_sizing"]["n_blocked_entries"] == 1
    assert lv["catalyst_veto"]["n_skipped_signals"] == 1
    assert lv["eligibility_exclusion"]["n_skipped_signals"] == 1
    assert body["data_availability"]["signal_sessions"] == 1


@pytest.mark.real_trade_outcome_wait
async def test_import_waits_for_trade_outcome_without_consuming_attempts(db, monkeypatch):
    from alt_agi.api.snapshots import snapshot_row
    monkeypatch.setattr(settings, "BACKEND_BASE_URL", "http://reader:8000")
    monkeypatch.setattr(post_close_import, "RETRY_SECONDS", 0.0)

    async def _filled(_sid):
        return True
    monkeypatch.setattr(post_close_import, "_executions_had_fills", _filled)
    fake = SignalsBackend()
    st = await post_close_import.maybe_import(AT, adapter=fake)
    state = post_close_import._initial(SD)
    assert state["status"] == "pending" and "TRADE_OUTCOME" in state["detail"]
    assert state["attempts"] == 0 and state.get("waits", 0) >= 1
    assert st["status"] != "complete"
    body = {"snapshot_id": "to-wait", "snapshot_type": "TRADE_OUTCOME",
            "context": {**FX["decision_export"]["context"], "session_date": SD},
            "observed_at": f"{SD}T21:06:00Z", "available_at": f"{SD}T21:06:00Z", "quality": "COMPLETE",
            "payload": {"session_date": SD, "closed_trades": []}, "source_ref": "test"}
    assert await SnapshotRepo(db).insert(snapshot_row(body)) == "created"
    st = await post_close_import.maybe_import(AT, adapter=fake)
    state = post_close_import._initial(SD)
    assert state["status"] == "complete" and state["trade_outcome_id"] == "to-wait"



@pytest.mark.real_trade_outcome_wait
async def test_no_fill_day_does_not_wait_for_trade_outcome(db, monkeypatch):
    monkeypatch.setattr(settings, "BACKEND_BASE_URL", "http://reader:8000")

    async def _none(_sid):
        return False
    monkeypatch.setattr(post_close_import, "_executions_had_fills", _none)
    await post_close_import.maybe_import(AT, adapter=SignalsBackend())
    state = post_close_import._initial(SD)
    assert state["status"] == "complete" and "no fills" in state["detail"]


async def test_executions_had_fills_reads_orders(db):
    from alt_agi.api.snapshots import snapshot_row

    async def _store(sid, orders):
        body = {"snapshot_id": sid, "snapshot_type": "EXECUTIONS",
                "context": {**FX["decision_export"]["context"], "session_date": SD},
                "observed_at": f"{SD}T21:06:00Z", "available_at": f"{SD}T21:06:00Z", "quality": "COMPLETE",
                "payload": {"session_date": SD, "orders": orders}, "source_ref": "test"}
        assert await SnapshotRepo(db).insert(snapshot_row(body)) == "created"
    await _store("ex-none", [{"symbol": "AAAA", "filled_qty": "0"}])
    await _store("ex-fill", [{"symbol": "AAAA", "filled_qty": "0"}, {"symbol": "BBBB", "filled_qty": "12"}])
    assert await post_close_import._executions_had_fills("ex-none") is False
    assert await post_close_import._executions_had_fills("ex-fill") is True
    assert await post_close_import._executions_had_fills(None) is True       # unknown → wait
