"""Best-effort post-close DECISION import (services/post_close_import.py) and the
end-to-end intelligence-gate check it unlocks."""
from __future__ import annotations

import copy
import json
import pathlib
from datetime import datetime

from alt_agi.services import post_close_import
from alt_agi.config import settings
from alt_agi.observability import BACKEND_DECISION_IMPORTS
from alt_agi.storage.duckdb_repositories import SnapshotRepo
from tests.integration.test_agent_review_fixes import FakeBackend, _reset_state  # noqa: F401 — fixture
from tests.integration.test_agent_tier import (  # noqa: F401 — fixtures
    ET, READ_TOK, H, _gateway_up, auth_on, client, db,
)

FIXTURE = pathlib.Path(__file__).parents[1] / "fixtures" / "payloads" / "intel_gate_synthetic.json"
FX = json.loads(FIXTURE.read_text())
SID = FX["decision_export"]["context"]["session_id"]
SD = FX["decision_export"]["context"]["session_date"]   # synthetic 2030-01-02
AT = datetime(2030, 1, 2, 16, 12, tzinfo=ET)


class DecisionBackend(FakeBackend):
    """FakeBackend whose /decisions returns the (synthetic) export payload.
    Every export call gets a fresh backend id and observed_at, as alt-backend does."""

    def __init__(self, fail: Exception | None = None, decisions: list | None = None):
        super().__init__(session_date=SD)
        self.fail, self.decisions, self.k = fail, decisions, 0

    async def current_session(self):
        self.calls.append("current")
        return {"payload": {"session_id": SID, "session_date": SD, "phase": "SESSION_COMPLETE"}}

    async def get_decisions(self, session_id):
        self.calls.append("decisions")
        assert session_id == SID
        if self.fail:
            raise self.fail
        self.k += 1
        snap = copy.deepcopy(FX["decision_export"])
        snap["snapshot_id"] = snap["content_digest"] = f"backend-random-{self.k}"
        snap["observed_at"] = snap["available_at"] = f"{SD}T21:1{self.k}:00+00:00"
        if self.decisions is not None:
            snap["payload"]["decisions"] = self.decisions
        return snap


def _metric(outcome: str) -> float:
    return BACKEND_DECISION_IMPORTS.labels(outcome=outcome)._value.get()


async def _decision_rows(db):
    return await db.run_async(lambda: db._db.execute(
        "SELECT snapshot_id, source_type, environment, session_id, session_date FROM snapshots "
        "WHERE snapshot_type='DECISION'").fetchall())


async def test_decisions_imported_and_stored(db, monkeypatch):
    monkeypatch.setattr(settings, "BACKEND_BASE_URL", "http://reader:8000")
    fake = DecisionBackend()
    before = _metric("stored")
    st = await post_close_import.maybe_import(AT, adapter=fake)
    assert st["status"] == "complete" and set(st["snapshot_ids"]) == {"EXECUTIONS", "PERFORMANCE"}
    assert "decision" not in st                                  # debrief inputs unchanged
    rows = await _decision_rows(db)
    expected_id = post_close_import.decision_snapshot_id(SID, FX["decision_export"]["payload"]["decisions"])
    assert rows == [(expected_id, "PAPER_ACTUAL", "paper", SID, SD)]
    assert _metric("stored") == before + 1
    stored = await SnapshotRepo(db).get_by_id(expected_id)
    assert len(stored["payload"]["decisions"]) == 5


async def test_export_error_does_not_affect_import_and_is_retried_bounded(db, monkeypatch):
    monkeypatch.setattr(settings, "BACKEND_BASE_URL", "http://reader:8000")
    monkeypatch.setattr(post_close_import, "RETRY_SECONDS", 0.0)
    fake = DecisionBackend(fail=RuntimeError("reader 500"))
    before = _metric("error")
    st = await post_close_import.maybe_import(AT, adapter=fake)
    assert st["status"] == "complete" and set(st["snapshot_ids"]) == {"EXECUTIONS", "PERFORMANCE"}
    assert st["attempts"] == 0 and "imported/found" in st["detail"] and _metric("error") == before + 1
    assert await _decision_rows(db) == []
    # later polls retry the DECISION import only (bounded), never touching the completed import
    for _ in range(5):
        st = await post_close_import.maybe_import(AT, adapter=fake)
        assert st["status"] == "complete"
    assert fake.calls.count("decisions") == post_close_import.DECISION_MAX_ATTEMPTS
    assert fake.calls.count("executions") == 1


async def test_transient_error_then_success_after_completion(db, monkeypatch):
    monkeypatch.setattr(settings, "BACKEND_BASE_URL", "http://reader:8000")
    monkeypatch.setattr(post_close_import, "RETRY_SECONDS", 0.0)
    fake = DecisionBackend(fail=RuntimeError("timeout"))
    await post_close_import.maybe_import(AT, adapter=fake)
    fake.fail = None
    st = await post_close_import.maybe_import(AT, adapter=fake)
    assert st["status"] == "complete" and len(await _decision_rows(db)) == 1


async def test_empty_or_unavailable_export_stores_nothing(db, monkeypatch):
    monkeypatch.setattr(settings, "BACKEND_BASE_URL", "http://reader:8000")
    st = await post_close_import.maybe_import(AT, adapter=DecisionBackend(decisions=[]))
    assert st["status"] == "complete" and await _decision_rows(db) == []
    post_close_import.reset()

    class Unavailable(DecisionBackend):
        async def get_decisions(self, session_id):
            return {"snapshot_type": "DECISION", "quality": "UNAVAILABLE", "payload": {"decisions": []}}
    st = await post_close_import.maybe_import(AT, adapter=Unavailable())
    assert st["status"] == "complete" and await _decision_rows(db) == []


async def test_idempotent_replay(db, monkeypatch):
    monkeypatch.setattr(settings, "BACKEND_BASE_URL", "http://reader:8000")
    fake = DecisionBackend()
    await post_close_import.maybe_import(AT, adapter=fake)
    # restart: in-memory state lost; the store-level check finds the stored DECISION
    post_close_import.reset()
    await post_close_import.maybe_import(AT, adapter=fake)
    assert len(await _decision_rows(db)) == 1
    # direct replay of a new export of the same decisions (new backend id + observed_at): same id
    st = {"session_id": SID, "decision": {"status": "pending", "attempts": 0}}
    monkeypatch.setattr(post_close_import, "_existing", _no_existing)
    assert await post_close_import.import_decisions(st, fake) == "exists"
    assert len(await _decision_rows(db)) == 1


async def _no_existing(snapshot_type, session_id):
    return None


async def test_end_to_end_session_becomes_evaluable(db, client, monkeypatch):
    from alt_agi.api.snapshots import snapshot_row
    monkeypatch.setattr(settings, "BACKEND_BASE_URL", "http://reader:8000")
    to = FX["trade_outcome"]
    body = {"snapshot_id": to["snapshot_id"], "snapshot_type": "TRADE_OUTCOME",
            "context": {**FX["decision_export"]["context"], "installation_id": "alt-backend-orb-worker"},
            "observed_at": f"{SD}T22:10:35+00:00", "available_at": f"{SD}T22:10:35+00:00",
            "quality": "COMPLETE", "payload": to["payload"], "source_ref": f"orb-session-{SD}"}
    assert await SnapshotRepo(db).insert(snapshot_row(body)) == "created"

    before = (await client.get("/v1/analytics/intelligence-gate", headers=H(READ_TOK))).json()
    assert before["verdict"]["evaluable_sessions"] == 0 and before["data_availability"]["decision_sessions"] == 0

    await post_close_import.maybe_import(AT, adapter=DecisionBackend())
    r = await client.get("/v1/analytics/intelligence-gate", headers=H(READ_TOK))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["data_availability"]["decision_sessions"] == 1
    assert body["data_availability"]["trades_tier_from_decision"] == 4
    assert body["sessions"][0]["complete"] is True
    assert body["verdict"]["evaluable_sessions"] == 1 and body["verdict"]["gated_trades"] == 1
    assert body["verdict"]["verdict"] == "COLLECTING"
    d = next(t for t in body["trades"] if t["symbol"] == "DDDD")
    # 30.0 gross; net of the default 15 bps/side round-trip cost on the trade's entry price (spec 0021)
    assert d["counterfactual_source"] == "recorded" and d["gate_effect"] == 31.8
