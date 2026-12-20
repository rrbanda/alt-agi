"""Pre-merge review fixes for the agent tier (H1–H3, M1–M5, lows).

H1  debrief inputs: TRADE_OUTCOME session_date fallback (+ migration 11 backfill) and the
    post-close backend import that gates the debrief.
H2  server-stamped run scope, expected-output verification, numeric grounding.
H3  harness run id persisted at submit, orphan stop, stray gateway runs.
M1  bounded retries for scheduled slots.  M2 legitimate no-op outcome.
M3  server-chosen data scope + token environments on /v1/agent/*.  M5 startup check.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta

import httpx
import pytest

from alt_agi.adapters.agent_harness import RunResult
from alt_agi.agent_tier import service
from alt_agi.services import post_close_import
from alt_agi.agent_tier.value import agent_value
from alt_agi.config import settings
from alt_agi.main import app
from alt_agi.storage.agent_findings import AgentFindingsRepo
from alt_agi.storage.agent_runs import AgentRunRepo
from alt_agi.storage.duckdb_database import DuckDatabase
from tests.integration.test_agent_tier import (  # noqa: F401 — fixtures
    ADMIN_TOK,
    ET,
    HERMES_TOK,
    PIPE_TOK,
    READ_TOK,
    TOKENS,
    H,
    _activate,
    _advisory,
    _challenge_body,
    _ledger_entry,
    _rendered,
    _seed_exec_snapshot,
    _wait_finished,
    auth_on,
    client,
    db,
    mcp_session,
)
from tests.integration.test_data_integrity import _snap


@pytest.fixture(autouse=True)
def _gateway_up(monkeypatch):
    """Scheduled starts are gated on a gateway probe; the fake harness is always 'up'."""
    from alt_agi.agent_tier import gateway as _gw

    async def _up(**_kw):
        return {"configured": True, "up": True, "error": None}

    monkeypatch.setattr(_gw, "probe", _up)


@pytest.fixture(autouse=True)
def _reset_state(monkeypatch, request):
    post_close_import.reset()
    service.state().deferrals.clear()
    service.state().confirmed_idle.clear()
    if "real_trade_outcome_wait" not in request.keywords:
        # The worker's TRADE_OUTCOME push is independent of the import under test: present
        # by default (tests of the TRADE_OUTCOME wait opt out with the marker).
        async def _present(session_date):
            return f"trade-outcome-{session_date}"

        monkeypatch.setattr(post_close_import, "_trade_outcome_for", _present)
    yield
    post_close_import.reset()
    service.state().deferrals.clear()


def _trade_outcome(snap_id: str, *, session_date: str = "2026-12-15", ctx_date: str | None = None) -> dict:
    body = _snap(
        snap_id,
        snapshot_type="TRADE_OUTCOME",
        payload={"session_date": session_date, "closed_trades": [{"symbol": "NVDA", "gross_pnl": "12.5"}]},
    )
    body["context"] = {k: v for k, v in body["context"].items() if k != "session_date"}
    if ctx_date:
        body["context"]["session_date"] = ctx_date
    return body


# ── H1a: TRADE_OUTCOME session_date fallback ─────────────────────────────────


async def test_trade_outcome_without_context_session_date_uses_payload_date(client):
    r = await client.post("/v1/snapshots", json=_trade_outcome("to-1"), headers=H(PIPE_TOK))
    assert r.status_code == 201, r.text
    got = (await client.get("/v1/snapshots/to-1", headers=H(READ_TOK))).json()
    assert got["context"]["session_date"] == "2026-12-15"
    listed = (
        await client.get(
            "/v1/snapshots",
            params={"snapshot_type": "TRADE_OUTCOME", "environment": "paper", "session_date": "2026-12-15"},
            headers=H(READ_TOK),
        )
    ).json()
    assert [s["snapshot_id"] for s in listed["items"]] == ["to-1"]
    # replay (still without context.session_date) is idempotent
    r = await client.post("/v1/snapshots", json=_trade_outcome("to-1"), headers=H(PIPE_TOK))
    assert r.status_code == 201 and r.json()["created"] is False
    # the fixed producer (alt-backend PR #48) sends the same date in context: same identity, no 409
    r = await client.post("/v1/snapshots", json=_trade_outcome("to-1", ctx_date="2026-12-15"), headers=H(PIPE_TOK))
    assert r.status_code == 201 and r.json()["created"] is False, r.text
    # a different context date is different content
    r = await client.post("/v1/snapshots", json=_trade_outcome("to-1", ctx_date="2026-12-14"), headers=H(PIPE_TOK))
    assert r.status_code == 409


async def test_invalid_payload_session_date_is_not_used(client):
    r = await client.post(
        "/v1/snapshots", json=_trade_outcome("to-bad", session_date="15/12/2026"), headers=H(PIPE_TOK)
    )
    assert r.status_code == 201, r.text
    assert (await client.get("/v1/snapshots/to-bad", headers=H(READ_TOK))).json()["context"]["session_date"] is None


async def test_context_session_date_still_wins(client):
    r = await client.post("/v1/snapshots", json=_trade_outcome("to-ctx", ctx_date="2026-12-14"), headers=H(PIPE_TOK))
    assert r.status_code == 201
    assert (await client.get("/v1/snapshots/to-ctx", headers=H(READ_TOK))).json()["context"][
        "session_date"
    ] == "2026-12-14"


async def test_migration_11_backfills_session_date_without_changing_digest(tmp_path):
    path = str(tmp_path / "m11.duckdb")
    database = DuckDatabase(path)
    database.connect()
    from alt_agi.api.snapshots import snapshot_row
    from alt_agi.storage.duckdb_repositories import SnapshotRepo

    row = snapshot_row(_trade_outcome("to-old"))
    row.update(session_date=None, session_date_inferred=False)  # stored the way the old code did
    assert await SnapshotRepo(database).insert(row) == "created"
    before = database._db.execute("SELECT canonical_digest FROM snapshots WHERE snapshot_id='to-old'").fetchone()[0]
    database._db.execute("UPDATE metadata SET value='10' WHERE key='schema_version'")
    database.close()

    database = DuckDatabase(path)
    database.connect()
    try:
        sd, digest = database._db.execute(
            "SELECT session_date, canonical_digest FROM snapshots WHERE snapshot_id='to-old'"
        ).fetchone()
        assert sd == "2026-12-15" and digest == before
        # a replay from the unfixed producer is still an idempotent "exists"
        assert await SnapshotRepo(database).insert(snapshot_row(_trade_outcome("to-old"))) == "exists"
        cols = {r[0] for r in database._db.execute("DESCRIBE agent_runs").fetchall()}
        assert {"outcome", "outcome_detail"} <= cols
        fcols = {r[0] for r in database._db.execute("DESCRIBE agent_findings").fetchall()}
        assert "environment" in fcols
    finally:
        database.close()


_LEGACY_FINDINGS_DDL = """
    CREATE TABLE agent_findings (
        finding_id VARCHAR PRIMARY KEY, run_id VARCHAR NOT NULL, intelligence_id VARCHAR NOT NULL,
        kind VARCHAR NOT NULL, statement VARCHAR NOT NULL, statement_hash VARCHAR NOT NULL,
        grounded_in JSON, status VARCHAR NOT NULL DEFAULT 'open', reviewer VARCHAR, review_note VARCHAR,
        actioned_ref VARCHAR, created_at TIMESTAMPTZ NOT NULL, reviewed_at TIMESTAMPTZ,
        occurrences INTEGER NOT NULL DEFAULT 1, last_seen_at TIMESTAMPTZ NOT NULL, last_run_id VARCHAR,
        last_intelligence_id VARCHAR, skill VARCHAR, session_date VARCHAR, strategy_id VARCHAR, details JSON
    )"""  # migration 10 as built by cb5625e: no environment, unique (kind, statement_hash)


async def test_v10_file_with_null_finding_keys_upgrades(tmp_path):
    """cb5625e-era v10 file: NULL strategy_id/skill findings broke migration 11 with
    'Cannot create index with outstanding updates'; the rebuild (migration 12) works and
    fills environment from the producing run, else paper."""
    path = str(tmp_path / "v10.duckdb")
    database = DuckDatabase(path)
    database.connect()
    c = database._db
    c.execute("DROP TABLE agent_findings")
    c.execute(_LEGACY_FINDINGS_DDL)
    c.execute("CREATE UNIQUE INDEX idx_agent_findings_hash ON agent_findings (kind, statement_hash)")
    c.execute(
        "INSERT INTO agent_runs (run_id, skill, trigger, args, session_date, status, started_at) "
        "VALUES ('agr_live1', 'session-debrief', 'schedule', '{\"environment\": \"live\"}', "
        "'2026-12-15', 'completed', now())"
    )
    for fid, run, kind in [("fnd_a", "agr_live1", "hypothesis"), ("fnd_b", "agr_gone", "disagreement")]:
        c.execute(
            "INSERT INTO agent_findings (finding_id, run_id, intelligence_id, kind, statement, "
            "statement_hash, status, created_at, last_seen_at, skill, strategy_id) "
            "VALUES (?, ?, 'int-1', ?, 's', 'h', 'confirmed', now(), now(), NULL, NULL)",
            [fid, run, kind],
        )
    c.execute("UPDATE metadata SET value='10' WHERE key='schema_version'")
    database.close()

    database = DuckDatabase(path)
    database.connect()
    try:
        from alt_agi.storage.duckdb_database import LATEST_SCHEMA_VERSION

        assert database.schema_version == LATEST_SCHEMA_VERSION >= 12
        rows = database._db.execute(
            "SELECT finding_id, strategy_id, skill, environment, status FROM agent_findings ORDER BY finding_id"
        ).fetchall()
        assert rows == [("fnd_a", "", "", "live", "confirmed"), ("fnd_b", "", "", "paper", "confirmed")]
        idx = {
            r[0]
            for r in database._db.execute(
                "SELECT index_name FROM duckdb_indexes() WHERE table_name='agent_findings'"
            ).fetchall()
        }
        assert "idx_agent_findings_key" in idx and "idx_agent_findings_hash" not in idx
        # the current repo writes into the rebuilt table
        await AgentFindingsRepo(database).record_from_advisory(
            intelligence_id="int-2",
            run_id="agr_live1",
            skill="session-debrief",
            session_date="2026-12-16",
            strategy_id="ALT-ORB-01",
            environment="paper",
            typed_output={"hypotheses": [{"statement": "new claim", "grounded_in": ["ev_1"]}]},
        )
        assert database._db.execute("SELECT count(*) FROM agent_findings").fetchone()[0] == 3
    finally:
        database.close()


async def test_migration_11_infers_only_post_session_types(tmp_path):
    path = str(tmp_path / "v10b.duckdb")
    database = DuckDatabase(path)
    database.connect()
    from alt_agi.api.snapshots import snapshot_row
    from alt_agi.storage.duckdb_repositories import SnapshotRepo

    for sid, stype in [
        ("to-1", "TRADE_OUTCOME"),
        ("ex-1", "EXECUTIONS"),
        ("pf-1", "PERFORMANCE"),
        ("cand-1", "CANDIDATES"),
    ]:
        body = _snap(sid, snapshot_type=stype, payload={"session_date": "2026-12-15"})
        body["context"] = {k: v for k, v in body["context"].items() if k != "session_date"}
        row = snapshot_row(body)
        row.update(session_date=None, session_date_inferred=False)
        assert await SnapshotRepo(database).insert(row) == "created"
    database._db.execute("UPDATE metadata SET value='10' WHERE key='schema_version'")
    database.close()
    database = DuckDatabase(path)
    database.connect()
    try:
        got = dict(database._db.execute("SELECT snapshot_id, session_date FROM snapshots").fetchall())
        assert got == {"to-1": "2026-12-15", "ex-1": "2026-12-15", "pf-1": "2026-12-15", "cand-1": None}
    finally:
        database.close()


async def test_candidates_without_context_session_date_are_not_inferred(client):
    body = _snap("cand-nodate", snapshot_type="CANDIDATES", payload={"session_date": "2026-12-15"})
    body["context"] = {k: v for k, v in body["context"].items() if k != "session_date"}
    r = await client.post("/v1/snapshots", json=body, headers=H(PIPE_TOK))
    assert r.status_code == 201, r.text
    got = (await client.get("/v1/snapshots/cand-nodate", headers=H(READ_TOK))).json()
    assert got["context"]["session_date"] is None


# ── H1b: post-close import ───────────────────────────────────────────────────


class FakeBackend:
    def __init__(self, phase="SESSION_COMPLETE", session_date="2026-12-15", production=True):
        self.phase, self.session_date, self.production = phase, session_date, production
        self.calls: list[str] = []
        self.n = 0

    async def capabilities(self):
        return {"is_production_deployment": self.production}

    async def current_session(self):
        self.calls.append("current")
        return {"payload": {"session_id": "sess-1", "session_date": self.session_date, "phase": self.phase}}

    def _export(self, kind: str, payload: dict) -> dict:
        self.n += 1
        body = _snap(f"{kind.lower()}-sess-1-{self.n}", snapshot_type=kind, payload=payload)
        body["context"] = {**body["context"], "session_id": "sess-1", "session_date": self.session_date}
        body["quality"] = "PARTIAL"
        return body

    async def get_executions(self, session_id):
        self.calls.append("executions")
        return self._export("EXECUTIONS", {"orders": []})

    async def get_performance(self, session_id):
        self.calls.append("performance")
        return self._export("PERFORMANCE", {"closed_trades": []})


async def test_post_close_import_waits_for_close_plus_10_and_session_complete(db, monkeypatch):
    monkeypatch.setattr(settings, "BACKEND_BASE_URL", "http://reader:8000")
    monkeypatch.setattr(post_close_import, "RETRY_SECONDS", 0.0)
    fake = FakeBackend(phase="SESSION_ACTIVE")
    assert await post_close_import.maybe_import(datetime(2026, 12, 15, 16, 9, tzinfo=ET), adapter=fake) is None
    st = await post_close_import.maybe_import(datetime(2026, 12, 15, 16, 10, tzinfo=ET), adapter=fake)
    # waiting for SESSION_COMPLETE is not a failed attempt
    assert st["status"] == "pending" and "SESSION_COMPLETE" in st["detail"]
    assert st["attempts"] == 0 and st["waits"] == 1
    assert "executions" not in fake.calls
    fake.phase = "SESSION_COMPLETE"
    st = await post_close_import.maybe_import(datetime(2026, 12, 15, 16, 12, tzinfo=ET), adapter=fake)
    assert st["status"] == "complete", st
    assert set(st["snapshot_ids"]) == {"EXECUTIONS", "PERFORMANCE"}
    # once per session: a later call (or a restart) does not create new export snapshots
    post_close_import.reset()
    st = await post_close_import.maybe_import(datetime(2026, 12, 15, 16, 30, tzinfo=ET), adapter=fake)
    assert st["status"] == "complete" and fake.calls.count("executions") == 1
    n = await db.run_async(
        lambda: db._db.execute("SELECT COUNT(*) FROM snapshots WHERE session_id='sess-1'").fetchone()[0]
    )
    assert n == 2


async def test_post_close_import_early_close_and_bounded_retries(db, monkeypatch):
    monkeypatch.setattr(settings, "BACKEND_BASE_URL", "http://reader:8000")
    monkeypatch.setattr(post_close_import, "RETRY_SECONDS", 0.0)
    fake = FakeBackend(phase="SESSION_ACTIVE", session_date="2026-11-27")  # day after Thanksgiving
    assert post_close_import.due_at("2026-11-27").strftime("%H:%M") == "13:10"
    assert post_close_import.give_up_at("2026-11-27").strftime("%H:%M") == "13:45"
    # waits for SESSION_COMPLETE never exhaust the import: it keeps polling until the cutoff
    t = datetime(2026, 11, 27, 13, 15, tzinfo=ET)
    for _ in range(post_close_import.MAX_ATTEMPTS + 5):
        st = await post_close_import.maybe_import(t, adapter=fake)
    assert st["status"] == "pending" and st["attempts"] == 0
    assert st["waits"] == post_close_import.MAX_ATTEMPTS + 5
    assert not post_close_import.settled("2026-11-27", t)
    # the worker finishes late (13:40, before the cutoff): imported
    fake.phase = "SESSION_COMPLETE"
    st = await post_close_import.maybe_import(datetime(2026, 11, 27, 13, 40, tzinfo=ET), adapter=fake)
    assert st["status"] == "complete", st


async def test_post_close_import_gives_up_at_wall_clock_cutoff(db, monkeypatch):
    monkeypatch.setattr(settings, "BACKEND_BASE_URL", "http://reader:8000")
    monkeypatch.setattr(post_close_import, "RETRY_SECONDS", 0.0)
    fake = FakeBackend(phase="SESSION_ACTIVE")
    assert post_close_import.give_up_at("2026-12-15").strftime("%H:%M") == "16:45"
    st = await post_close_import.maybe_import(datetime(2026, 12, 15, 16, 44, tzinfo=ET), adapter=fake)
    assert st["status"] == "pending"
    n_calls = len(fake.calls)
    st = await post_close_import.maybe_import(datetime(2026, 12, 15, 16, 45, tzinfo=ET), adapter=fake)
    assert st["status"] == "incomplete" and "16:45 ET cutoff" in st["detail"]
    assert len(fake.calls) == n_calls  # no attempt after the cutoff
    assert post_close_import.settled("2026-12-15", datetime(2026, 12, 15, 16, 45, tzinfo=ET))


async def test_post_close_import_real_failures_are_bounded(db, monkeypatch):
    monkeypatch.setattr(settings, "BACKEND_BASE_URL", "http://reader:8000")
    monkeypatch.setattr(post_close_import, "RETRY_SECONDS", 0.0)

    class Broken(FakeBackend):
        async def current_session(self):
            raise RuntimeError("reader 500")

    for _ in range(post_close_import.MAX_ATTEMPTS + 2):
        st = await post_close_import.maybe_import(datetime(2026, 12, 15, 16, 15, tzinfo=ET), adapter=Broken())
    assert st["status"] == "incomplete" and st["attempts"] == post_close_import.MAX_ATTEMPTS
    assert "reader 500" in st["detail"]


async def test_post_close_import_refuses_test_backend(db, monkeypatch):
    monkeypatch.setattr(settings, "BACKEND_BASE_URL", "http://reader:8000")
    st = await post_close_import.maybe_import(
        datetime(2026, 12, 15, 16, 20, tzinfo=ET), adapter=FakeBackend(production=False)
    )
    assert st["status"] == "incomplete" and "PROVENANCE" in st["detail"]


def test_inputs_status_not_configured(monkeypatch):
    monkeypatch.setattr(settings, "BACKEND_BASE_URL", "")
    assert post_close_import.inputs_status("2026-12-15")["status"] == "not_configured"


def _capture_run_skill(store: list):
    async def _fake(agent_url, api_key, skill, args, *, session_ref, **kw):
        store.append((skill, args))
        return RunResult(run_id=None, status="failed", error="boom")

    return _fake


async def test_debrief_waits_for_import_then_runs_with_inputs_status(db, monkeypatch):
    monkeypatch.setattr(settings, "BACKEND_BASE_URL", "http://reader:8000")
    monkeypatch.setattr(settings, "AGENT_SCHEDULE", "session-debrief@16:15")
    seen: list = []
    monkeypatch.setattr(service.agent_harness, "run_skill", _capture_run_skill(seen))
    # import still pending at the slot → deferred
    assert await service.maybe_start_scheduled(datetime(2026, 12, 15, 16, 16, tzinfo=ET)) is None
    assert "post-close import" in service.state().deferrals[("session-debrief", "2026-12-15")]
    # the debrief waits exactly as long as the import tries (its 16:45 cutoff) ...
    assert await service.maybe_start_scheduled(datetime(2026, 12, 15, 16, 44, tzinfo=ET)) is None
    assert seen == []
    # ... then runs anyway, told that the inputs are incomplete
    run_id = await service.maybe_start_scheduled(datetime(2026, 12, 15, 16, 45, tzinfo=ET))
    assert run_id
    await _wait_finished(run_id)
    assert seen[0][1]["inputs"]["status"] == "incomplete"


async def test_deferred_debrief_does_not_block_later_slots(db, monkeypatch):
    monkeypatch.setattr(settings, "BACKEND_BASE_URL", "http://reader:8000")
    monkeypatch.setattr(settings, "AGENT_SCHEDULE", "session-debrief@16:15,regime-review@16:20,catalyst-review@16:25")
    seen: list = []
    monkeypatch.setattr(service.agent_harness, "run_skill", _capture_run_skill(seen))
    at = datetime(2026, 12, 15, 16, 21, tzinfo=ET)
    run_id = await service.maybe_start_scheduled(at)  # debrief deferred → regime-review runs
    assert run_id
    await _wait_finished(run_id)
    assert [s for s, _ in seen] == ["regime-review"]
    assert "post-close import" in service.state().deferrals[("session-debrief", "2026-12-15")]
    # once the bounded wait is over the (earlier) debrief slot is picked before catalyst-review
    run_id = await service.maybe_start_scheduled(datetime(2026, 12, 15, 16, 45, tzinfo=ET))
    await _wait_finished(run_id)
    assert [s for s, _ in seen] == ["regime-review", "session-debrief"]


async def test_debrief_runs_immediately_once_import_complete(db, monkeypatch):
    monkeypatch.setattr(settings, "BACKEND_BASE_URL", "http://reader:8000")
    monkeypatch.setattr(settings, "AGENT_SCHEDULE", "session-debrief@16:15")
    seen: list = []
    monkeypatch.setattr(service.agent_harness, "run_skill", _capture_run_skill(seen))
    await post_close_import.maybe_import(datetime(2026, 12, 15, 16, 10, tzinfo=ET), adapter=FakeBackend())
    run_id = await service.maybe_start_scheduled(datetime(2026, 12, 15, 16, 15, tzinfo=ET))
    await _wait_finished(run_id)
    inputs = seen[0][1]["inputs"]
    assert inputs["status"] == "complete" and set(inputs["snapshot_ids"]) == {"EXECUTIONS", "PERFORMANCE"}


# ── H2 / M3: server-stamped scope (REST + MCP) ───────────────────────────────


async def test_rest_rejects_agent_records_outside_the_run_scope(client):
    run_id = await _activate()  # session-debrief, 2026-12-15, ALT-ORB-01, paper
    entry = await _ledger_entry(run_id)
    cases = {
        "skill_name": _advisory("s-1", run_id, entry, skill_name="regime-review"),
        "analysis_kind": _advisory("s-2", run_id, entry),
        "session_date": _advisory("s-3", run_id, entry),
        "strategy": _advisory("s-4", run_id, entry),
        "environment": _advisory("s-5", run_id, entry),
    }
    cases["analysis_kind"]["typed_output"] = {**cases["analysis_kind"]["typed_output"], "analysis_kind": "RESEARCH"}
    cases["session_date"]["context"] = {**cases["session_date"]["context"], "session_date": "2026-12-14"}
    cases["strategy"]["context"] = {**cases["strategy"]["context"], "strategy_id": "ALT-ORB-02"}
    cases["environment"]["context"] = {
        **cases["environment"]["context"],
        "environment": "public",
        "source_type": "PUBLIC_OBSERVATION",
    }
    expect = {
        "skill_name": "does not match the run's skill",
        "analysis_kind": "may publish only",
        "session_date": "session_date",
        "strategy": "strategy",
        "environment": "cannot publish public",
    }
    for name, body in cases.items():
        r = await client.post("/v1/intelligence", json=body, headers=H(HERMES_TOK))
        assert r.status_code == 422 and expect[name] in r.text, (name, r.text)


async def test_mcp_refuses_mismatched_scope_and_stamps_run_values(db, client):
    await _activate()
    await _seed_exec_snapshot(client)
    async with mcp_session(HERMES_TOK) as sess:
        ev = (await sess.call_tool("get_snapshot", {"snapshot_id": "snap-exec-1"})).structured_content["evidence_id"]
        for args, word in (
            ({"session_date": "2026-12-14"}, "session_date"),
            ({"strategy_id": "ALT-ORB-02"}, "strategy_id"),
        ):
            res = await sess.call_tool("publish_session_debrief", {"summary": "s", "evidence_ids": [ev], **args})
            assert res.is_error and word in res.content[0].text and "does not match this run" in res.content[0].text
        res = await sess.call_tool(
            "publish_advisory_analysis", {"summary": "s", "evidence_ids": [ev], "skill_name": "regime-review"}
        )
        assert res.is_error and "skill_name" in res.content[0].text
        res = await sess.call_tool(
            "publish_advisory_analysis", {"summary": "s", "evidence_ids": [ev], "analysis_kind": "RESEARCH"}
        )
        assert res.is_error and "not an output of skill" in res.content[0].text
        res = await sess.call_tool("publish_session_debrief", {"summary": "s", "evidence_ids": [ev]})
        assert not res.is_error, res.content
        out = res.structured_content
        assert (out["skill_name"], out["session_date"], out["strategy_id"], out["environment"]) == (
            "session-debrief",
            "2026-12-15",
            "ALT-ORB-01",
            "paper",
        )


async def test_numbers_must_come_from_cited_evidence(db, client, caplog):
    import logging

    caplog.set_level(logging.INFO, logger="alt_agi.mcp_server.server")
    run_id = await _activate()
    r = await client.post(
        "/v1/snapshots",
        json=_snap(
            "snap-perf-n", snapshot_type="PERFORMANCE", payload={"win_rate": "0.5234", "trades": 4, "pnl": "-182.40"}
        ),
        headers=H(PIPE_TOK),
    )
    assert r.status_code == 201
    await _seed_exec_snapshot(client)
    async with mcp_session(HERMES_TOK) as sess:
        perf = (await sess.call_tool("get_snapshot", {"snapshot_id": "snap-perf-n"})).structured_content["evidence_id"]
        exe = (await sess.call_tool("get_snapshot", {"snapshot_id": "snap-exec-1"})).structured_content["evidence_id"]
        res = await sess.call_tool(
            "publish_session_debrief", {"summary": "Win rate 61% on 4 trades.", "evidence_ids": [perf]}
        )
        assert res.is_error and "summary: number(s) ['61%']" in res.content[0].text
        # the rejection is logged at INFO with the run id and the reason (A8)
        logged = [r for r in caplog.records if "agent write rejected" in r.getMessage()]
        assert logged and logged[-1].levelno == logging.INFO
        assert run_id in logged[-1].getMessage() and "61%" in logged[-1].getMessage()
        assert HERMES_TOK not in caplog.text
        # a claim must cite the evidence its numbers come from (not just any evidence of the record)
        res = await sess.call_tool(
            "publish_session_debrief",
            {
                "summary": "Win rate 52% on 4 trades; P&L -$182.40 on 2026-12-15.",
                "observations": [{"statement": "Net P&L was -182.40", "grounded_in": [exe]}],
                "evidence_ids": [perf],
            },
        )
        assert res.is_error and "observations[0].statement" in res.content[0].text
        res = await sess.call_tool(
            "publish_session_debrief",
            {
                "summary": "Win rate 52% on 4 trades; P&L -$182.40 on 2026-12-15 (ALT-ORB-01, 8-K none).",
                "observations": [{"statement": "Net P&L was -182.40 across 4 trades", "grounded_in": [perf]}],
                "evidence_ids": [perf, exe],
            },
        )
        assert not res.is_error, res.content


async def test_execution_analysis_numbers_come_from_the_analytics_evidence(db, client):
    run_id = await _activate(skill="execution-analysis")
    r = await client.post(
        "/v1/snapshots",
        json=_snap(
            "snap-exec-2",
            snapshot_type="EXECUTIONS",
            payload={
                "orders": [
                    {
                        "order_id": "o1",
                        "symbol": "NVDA",
                        "side": "buy",
                        "status": "filled",
                        "requested_qty": "10",
                        "filled_qty": "10",
                        "reference_price": "100",
                        "fill_price": "100.05",
                    }
                ]
            },
        ),
        headers=H(PIPE_TOK),
    )
    assert r.status_code == 201, r.text
    async with mcp_session(HERMES_TOK) as sess:
        snap_ev = (await sess.call_tool("get_snapshot", {"snapshot_id": "snap-exec-2"})).structured_content[
            "evidence_id"
        ]
        res = await sess.call_tool("publish_execution_analysis", {"summary": "s", "analytics_evidence_id": snap_ev})
        assert res.is_error and "get_execution_analytics" in res.content[0].text
        an = (
            await sess.call_tool("get_execution_analytics", {"executions_snapshot_id": "snap-exec-2"})
        ).structured_content
        res = await sess.call_tool(
            "publish_execution_analysis", {"summary": "One order, filled.", "analytics_evidence_id": an["evidence_id"]}
        )
        assert not res.is_error, res.content
        rec = (await client.get(f"/v1/intelligence/{res.structured_content['id']}", headers=H(READ_TOK))).json()
        assert rec["typed_output"]["total_orders"] == 1 and rec["input_snapshot_ids"] == ["snap-exec-2"]
    # REST: an agent ExecutionAnalysis whose numbers differ from the cited analytics → 422
    from alt_agi.agent_tier.evidence import ledger

    entry = (await ledger().get_many([an["evidence_id"]]))[an["evidence_id"]]
    body = _advisory(
        "ea-tampered",
        run_id,
        None,
        skill_name="execution-analysis",
        typed_output_type="ExecutionAnalysis",
        typed_output={
            **an["analytics"],
            "total_orders": 1,
            "filled": 0,
            "rejected": 1,
            "orders": [],
            "evidence_ids": [an["evidence_id"]],
        },
    )
    body["evidence"] = [_rendered(entry)]
    now = datetime.now(ET)
    body["as_of"] = now.isoformat()
    body["valid_until"] = (now + timedelta(days=1)).isoformat()
    r = await client.post("/v1/intelligence", json=body, headers=H(HERMES_TOK))
    assert r.status_code == 422 and "differ from the cited get_execution_analytics output" in r.text


# ── H2 / M2: verification requires the expected output (or a justified no-op) ─


async def _gw_completed(*a, **k):
    return {"status": "completed"}


def _fake_publish_experiment_only():
    async def _fake(agent_url, api_key, skill, args, *, session_ref, **kw):
        entry = await _ledger_entry(session_ref)
        exp = {
            "experiment_id": f"exp-{session_ref[-6:]}",
            "hypothesis": "h",
            "baseline_strategy_id": "ALT-ORB-01",
            "created_at": "2026-12-15T21:00:00Z",
            "model_id": "agent:hermes-agent",
            "producer_run_id": session_ref,
            "supporting_evidence": [entry["evidence_id"]],
            **_challenge_body(entry["evidence_id"]),
        }
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            r = await c.post("/v1/experiments", json=exp, headers=H(HERMES_TOK))
            assert r.status_code == 201, r.text
        return RunResult(run_id="run_fake1", status="completed", skill_loaded=True)

    return _fake


async def test_run_publishing_only_unrelated_records_is_unverified(db, monkeypatch):
    monkeypatch.setattr(service.agent_harness, "run_skill", _fake_publish_experiment_only())
    monkeypatch.setattr(service.agent_harness, "get_run_status", _gw_completed)
    run_id = await service.start_run(
        "session-debrief", {}, trigger="on_demand", requested_by="op", session_date="2026-12-15"
    )
    row = await _wait_finished(run_id)
    assert row["status"] == "completed" and row["verified"] is False
    assert "not its skill's expected output" in row["error"] and row["outcome"] is None


def _fake_no_op(*, filter_skill="market-regime", include_expired=True, seed_record=False):
    async def _fake(agent_url, api_key, skill, args, *, session_ref, **kw):
        async with mcp_session(HERMES_TOK) as sess:
            lst = (
                await sess.call_tool(
                    "list_intelligence",
                    {"session_date": "2026-12-15", "skill_name": filter_skill, "include_expired": include_expired},
                )
            ).structured_content
            res = await sess.call_tool(
                "report_no_op", {"reason": "no regime record for the date", "evidence_ids": [lst["evidence_id"]]}
            )
            _fake.result = res
        return RunResult(run_id="run_fake1", status="completed", skill_loaded=True)

    return _fake


async def test_justified_no_op_is_verified_with_outcome_no_op(db, monkeypatch):
    fake = _fake_no_op()
    monkeypatch.setattr(service.agent_harness, "run_skill", fake)
    monkeypatch.setattr(service.agent_harness, "get_run_status", _gw_completed)
    run_id = await service.start_run(
        "regime-review", {}, trigger="on_demand", requested_by="op", session_date="2026-12-15"
    )
    row = await _wait_finished(run_id)
    assert not fake.result.is_error, fake.result.content
    assert row["status"] == "completed" and row["verified"] is True and row["outcome"] == "no_op", row
    assert row["outcome_detail"]["reason"] == "no regime record for the date"
    value = await agent_value(30)
    assert value["runs"]["verified_no_op"] == 1 and value["runs"]["verified_published"] == 0


@pytest.mark.parametrize(
    "kw,skill",
    [
        ({"filter_skill": "catalyst-research"}, "regime-review"),
        ({"include_expired": False}, "regime-review"),
        ({}, "quantitative-research"),
    ],
)
async def test_unjustified_no_op_is_refused(db, monkeypatch, kw, skill):
    fake = _fake_no_op(**kw)
    monkeypatch.setattr(service.agent_harness, "run_skill", fake)
    monkeypatch.setattr(service.agent_harness, "get_run_status", _gw_completed)
    run_id = await service.start_run(skill, {}, trigger="on_demand", requested_by="op", session_date="2026-12-15")
    row = await _wait_finished(run_id)
    assert fake.result.is_error and "no-op refused" in fake.result.content[0].text
    assert row["verified"] is False and row["outcome"] is None


async def test_no_op_refused_when_the_list_had_rows(db, client, monkeypatch):
    from tests.integration.test_data_integrity import _intel

    r = await client.post("/v1/intelligence", json=_intel("mr-1", skill_name="market-regime"), headers=H(PIPE_TOK))
    assert r.status_code == 201, r.text
    sd = (await client.get("/v1/intelligence/mr-1", headers=H(READ_TOK))).json()["context"]["session_date"]
    monkeypatch.setattr(service.agent_harness, "get_run_status", _gw_completed)
    out = {}

    async def _fake(agent_url, api_key, skill, args, *, session_ref, **kw):
        async with mcp_session(HERMES_TOK) as sess:
            lst = (
                await sess.call_tool(
                    "list_intelligence", {"session_date": sd, "skill_name": "market-regime", "include_expired": True}
                )
            ).structured_content
            out["count"] = lst["count"]
            out["res"] = await sess.call_tool("report_no_op", {"reason": "x", "evidence_ids": [lst["evidence_id"]]})
        return RunResult(run_id="run_fake1", status="completed", skill_loaded=True)

    monkeypatch.setattr(service.agent_harness, "run_skill", _fake)
    run_id = await service.start_run("regime-review", {}, trigger="on_demand", requested_by="op", session_date=sd)
    row = await _wait_finished(run_id)
    assert out["count"] == 1
    assert out["res"].is_error and "zero-row" in out["res"].content[0].text
    assert row["verified"] is False


# ── H3: attribution ──────────────────────────────────────────────────────────


async def test_harness_run_id_is_persisted_at_submit(db, monkeypatch):
    seen = {}

    async def _fake(agent_url, api_key, skill, args, *, session_ref, on_submitted=None, **kw):
        await on_submitted("run_submitted1")
        seen["row"] = await AgentRunRepo(db).get(session_ref)
        return RunResult(run_id="run_submitted1", status="failed", error="boom")

    monkeypatch.setattr(service.agent_harness, "run_skill", _fake)
    run_id = await service.start_run("session-debrief", {}, trigger="on_demand", requested_by="op")
    await _wait_finished(run_id)
    assert seen["row"]["status"] == "running" and seen["row"]["harness_run_id"] == "run_submitted1"


async def test_orphans_are_marked_and_stopped_on_the_gateway(db, monkeypatch):
    repo = AgentRunRepo(db)
    await repo.create(
        run_id="agr_orph1",
        skill="session-debrief",
        trigger="schedule",
        args={},
        session_date="2026-12-15",
        requested_by="scheduler",
    )
    await repo.update("agr_orph1", status="running", harness_run_id="run_orph1")
    await repo.create(
        run_id="agr_orph2",
        skill="regime-review",
        trigger="schedule",
        args={},
        session_date="2026-12-15",
        requested_by="scheduler",
    )
    stopped = []

    async def _stop(url, key, hid, runs_path="/v1/runs", transport=None):
        stopped.append(hid)
        return True

    monkeypatch.setattr(service.agent_harness, "stop_run", _stop)
    assert await service.stop_orphans() == 2
    assert stopped == ["run_orph1"]
    row = await repo.get("agr_orph1")
    assert row["status"] == "error" and row["error"].startswith("orphaned:")


async def test_graceful_shutdown_mid_run_is_a_retryable_attempt(db, monkeypatch):
    from alt_agi.storage.agent_runs import is_retryable_attempt

    started = asyncio.Event()

    async def _hang(agent_url, api_key, skill, args, *, session_ref, on_submitted=None, **kw):
        await on_submitted("run_hang1")
        started.set()
        await asyncio.sleep(3600)

    monkeypatch.setattr(settings, "AGENT_SCHEDULE", "regime-review@16:20")
    monkeypatch.setattr(service.agent_harness, "run_skill", _hang)
    now = datetime(2026, 12, 15, 16, 21, tzinfo=ET)
    run_id = await service.maybe_start_scheduled(now)
    await asyncio.wait_for(started.wait(), 5)
    await service.shutdown()
    row = await AgentRunRepo(db).get(run_id)
    assert row["status"] == "error" and row["error"].startswith("shutdown:"), row
    assert row["harness_run_id"] == "run_hang1"
    assert is_retryable_attempt(row) and service.current_run() is None
    assert service.slot_state([row], now)[0] in ("open", "retry_wait")  # not "taken"


async def test_start_refused_while_gateway_still_runs_an_earlier_harness_run(db, client, monkeypatch):
    repo = AgentRunRepo(db)
    await repo.create(
        run_id="agr_old1",
        skill="session-debrief",
        trigger="on_demand",
        args={},
        session_date="2026-12-15",
        requested_by="op",
    )
    await repo.finish("agr_old1", status="timeout", harness_run_id="run_still_going")
    stopped = []

    async def _status(url, key, hid, runs_path="/v1/runs", transport=None):
        return {"status": "running" if hid == "run_still_going" and not stopped else "cancelled"}

    async def _stop(url, key, hid, runs_path="/v1/runs", transport=None):
        stopped.append(hid)
        return True

    monkeypatch.setattr(service.agent_harness, "get_run_status", _status)
    monkeypatch.setattr(service.agent_harness, "stop_run", _stop)
    r = await client.post("/v1/agent/runs", json={"skill": "session-debrief"}, headers=H(ADMIN_TOK))
    assert r.status_code == 409 and "run_still_going" in r.text
    assert stopped == ["run_still_going"]
    # once the gateway reports it terminal, runs start again
    monkeypatch.setattr(service.agent_harness, "run_skill", _capture_run_skill([]))
    r = await client.post("/v1/agent/runs", json={"skill": "session-debrief"}, headers=H(ADMIN_TOK))
    assert r.status_code == 202, r.text
    await _wait_finished(r.json()["run_id"])


async def test_end_to_end_with_fake_gateway_stream_drop(db, monkeypatch):
    """Service + real harness + fake Hermes: harness id persisted, status polled after a drop."""
    from alt_agi.adapters import agent_harness
    from tests.fakes.fake_hermes import API_KEY, FakeHermes

    fake = FakeHermes().start()
    try:
        monkeypatch.setattr(settings, "AGENT_URL", fake.base_url)
        monkeypatch.setattr(settings, "AGENT_API_KEY", API_KEY)
        monkeypatch.setattr(agent_harness, "STATUS_POLL_SECONDS", 0.05)
        fake.scenario = [
            ("event", "tool.started", {"tool": "mcp_altagi_get_session_summary", "preview": ""}),
            ("close", "completed"),
        ]
        run_id = await service.start_run(
            "session-debrief", {}, trigger="on_demand", requested_by="op", session_date="2026-12-15"
        )
        row = None
        for _ in range(300):
            row = await AgentRunRepo(db).get(run_id)
            if row["status"] not in ("queued", "running"):
                break
            await asyncio.sleep(0.02)
        assert row["status"] == "completed" and row["harness_run_id"].startswith("run_")
        assert row["runtime"]["terminal_via"] == "status_poll"
        assert row["verified"] is False and "no records" in row["error"]
        body = fake.submissions[0]
        assert json.loads(body["input"].split("```json\n", 1)[1].split("\n```", 1)[0])["environment"] == "paper"
    finally:
        fake.stop_server()


# ── M1: bounded retries of scheduled slots ───────────────────────────────────


async def _finished_at(db, run_id: str, ts: datetime) -> None:
    await db.run_async(
        lambda: db._db.execute("UPDATE agent_runs SET started_at=?, finished_at=? WHERE run_id=?", [ts, ts, run_id])
    )


def _submit_fails():
    async def _fake(agent_url, api_key, skill, args, *, session_ref, **kw):
        return RunResult(run_id=None, status="error", error="submit failed: ConnectError")

    return _fake


async def test_pre_gateway_failures_are_retried_with_backoff_and_bounded(db, monkeypatch):
    monkeypatch.setattr(settings, "AGENT_SCHEDULE", "regime-review@16:20")
    monkeypatch.setattr(service.agent_harness, "run_skill", _submit_fails())
    monkeypatch.setattr(service, "SCHEDULE_RETRY_BACKOFF_SECONDS", (0, 0))
    now = datetime(2026, 12, 15, 16, 30, tzinfo=ET)
    started = []
    for _ in range(6):
        rid = await service.maybe_start_scheduled(now)
        if rid:
            started.append(rid)
            await _wait_finished(rid)
            await _finished_at(db, rid, now - timedelta(minutes=1))
    assert len(started) == service.SCHEDULE_MAX_ATTEMPTS
    state = await service.schedule_state(now)
    entry = state["entries"][0]
    assert entry["attempts"] == 3 and entry["slot"] == "exhausted" and entry["retry_pending"] is False


async def test_retry_waits_for_backoff_and_stops_at_cutoff(db, monkeypatch):
    monkeypatch.setattr(settings, "AGENT_SCHEDULE", "regime-review@16:20")
    monkeypatch.setattr(service.agent_harness, "run_skill", _submit_fails())
    now = datetime(2026, 12, 15, 16, 30, tzinfo=ET)
    rid = await service.maybe_start_scheduled(now)
    await _wait_finished(rid)
    await _finished_at(db, rid, now)
    row = await AgentRunRepo(db).get(rid)
    finished = datetime.fromisoformat(row["finished_at"])
    soon = finished.astimezone(ET) + timedelta(seconds=30)
    assert await service.maybe_start_scheduled(soon) is None  # within the 120 s backoff
    later = finished.astimezone(ET) + timedelta(seconds=130)
    assert service.slot_state([row], later)[0] == "open"
    assert service.slot_state([row], later.replace(hour=20, minute=1))[0] == "exhausted"


async def test_orphaned_and_worked_on_attempts(db):
    from alt_agi.storage.agent_runs import is_retryable_attempt

    assert is_retryable_attempt({"status": "error", "error": "orphaned: restart", "harness_run_id": "run_1"})
    assert is_retryable_attempt({"status": "error", "error": "submit returned HTTP 503: x"})
    assert not is_retryable_attempt({"status": "error", "error": "event stream failed", "harness_run_id": "run_1"})
    assert not is_retryable_attempt({"status": "failed", "error": "boom"})
    assert not is_retryable_attempt({"status": "skipped", "error": "budget"})


# ── M3: token environments on /v1/agent/* ────────────────────────────────────


@pytest.fixture
def paper_only_reader(monkeypatch):
    tok = "paper-reader-0123456789abcdef"
    entries = json.loads(TOKENS) + [{"name": "paper-ui", "token": tok, "scopes": ["read"], "environments": ["paper"]}]
    monkeypatch.setattr(settings, "API_TOKENS", json.dumps(entries))
    return tok


async def test_agent_endpoints_honour_token_environments(db, client, paper_only_reader):
    repo = AgentRunRepo(db)
    for rid, env in (("agr_paper1", "paper"), ("agr_live1", "live")):
        await repo.create(
            run_id=rid,
            skill="session-debrief",
            trigger="on_demand",
            args={"environment": env},
            session_date="2026-12-15",
            requested_by="op",
        )
        await repo.finish(rid, status="completed", verified=True)
    f = AgentFindingsRepo(db)
    for rid, env in (("agr_paper1", "paper"), ("agr_live1", "live")):
        await f.record_from_advisory(
            intelligence_id=f"i-{rid}",
            run_id=rid,
            skill="session-debrief",
            typed_output={"disagreements": [{"statement": f"claim {env}", "grounded_in": ["ev_1"]}]},
            session_date="2026-12-15",
            strategy_id="ALT-ORB-01",
            environment=env,
        )
    tok = paper_only_reader
    runs = (await client.get("/v1/agent/runs", headers=H(tok))).json()["items"]
    assert [r["run_id"] for r in runs] == ["agr_paper1"]
    assert (await client.get("/v1/agent/runs/agr_live1", headers=H(tok))).status_code == 403
    assert (await client.get("/v1/agent/runs", params={"environment": "live"}, headers=H(tok))).status_code == 403
    findings = (await client.get("/v1/agent/findings", headers=H(tok))).json()["items"]
    assert [x["environment"] for x in findings] == ["paper"]
    live_fid = next(x["finding_id"] for x in await f.list() if x["environment"] == "live")
    r = await client.get(f"/v1/agent/findings/{live_fid}", headers=H(tok))
    assert r.status_code == 403 and r.json()["detail"]["error"] == "ENVIRONMENT_FORBIDDEN"
    value = (await client.get("/v1/agent/value", headers=H(tok))).json()
    assert value["runs"]["total"] == 1 and value["findings"]["total"] == 1
    # unrestricted token sees both
    assert (await client.get("/v1/agent/value", headers=H(READ_TOK))).json()["runs"]["total"] == 2


async def test_on_demand_run_outside_agent_environments_is_422(db, client, monkeypatch):
    entries = [e if e["name"] != "hermes" else {**e, "environments": ["paper"]} for e in json.loads(TOKENS)]
    monkeypatch.setattr(settings, "API_TOKENS", json.dumps(entries))
    r = await client.post(
        "/v1/agent/runs", json={"skill": "session-debrief", "args": {"environment": "live"}}, headers=H(ADMIN_TOK)
    )
    assert r.status_code == 422 and "outside the agent principal" in r.text


# ── M5: startup check ────────────────────────────────────────────────────────


def test_schedule_environment_must_be_within_agent_environments(monkeypatch):
    from alt_agi import main as main_mod
    from alt_agi.api.auth import configured_tokens

    entries = [e if e["name"] != "hermes" else {**e, "environments": ["live"]} for e in json.loads(TOKENS)]
    monkeypatch.setattr(settings, "API_TOKENS", json.dumps(entries))
    monkeypatch.setattr(settings, "AGENT_SCHEDULE_ENVIRONMENT", "paper")
    problems = main_mod._agent_tier_problems(configured_tokens())
    assert any("AGENT_SCHEDULE_ENVIRONMENT='paper' is outside" in p for p in problems)
    monkeypatch.setattr(settings, "AGENT_SCHEDULE_ENVIRONMENT", "live")
    assert not any("AGENT_SCHEDULE_ENVIRONMENT" in p for p in main_mod._agent_tier_problems(configured_tokens()))


def test_production_refuses_schedule_environment_outside_agent_list(monkeypatch):
    from alt_agi import main as main_mod

    entries = [e if e["name"] != "hermes" else {**e, "environments": ["live"]} for e in json.loads(TOKENS)]
    for k, v in {
        "ENVIRONMENT": "production",
        "API_TOKENS": json.dumps(entries),
        "CORS_ORIGINS": "https://x",
        "PIPELINE_ENABLED": False,
        "AGENT_REQUIRED": None,
        "AGENT_API_KEY": "gw-key-0123456789abcdef",
        "AGENT_SCHEDULE_ENVIRONMENT": "paper",
    }.items():
        monkeypatch.setattr(settings, k, v)
    with pytest.raises(RuntimeError, match="AGENT_SCHEDULE_ENVIRONMENT"):
        main_mod._validate_startup_config()


def test_unreachable_gateway_never_blocks_startup(monkeypatch):
    """Misconfiguration refuses production; an unreachable gateway does not (no probe at startup)."""
    from alt_agi import main as main_mod

    for k, v in {
        "ENVIRONMENT": "production",
        "CORS_ORIGINS": "https://x",
        "PIPELINE_ENABLED": False,
        "AGENT_REQUIRED": None,
        "AGENT_URL": "http://127.0.0.1:9",
        "AGENT_API_KEY": "gw-key-0123456789abcdef",
        "AGENT_SCHEDULE_ENVIRONMENT": "paper",
    }.items():
        monkeypatch.setattr(settings, k, v)
    main_mod._validate_startup_config()  # does not raise


# ── lows: value report headline ──────────────────────────────────────────────


async def test_value_headline_excludes_unverified_runs_open_questions_and_duplicates(db):
    runs = AgentRunRepo(db)
    for rid, ok in (("agr_v1", True), ("agr_u1", False)):
        await runs.create(
            run_id=rid,
            skill="session-debrief",
            trigger="schedule",
            args={},
            session_date="2026-12-15",
            requested_by="s",
        )
        await runs.finish(rid, status="completed", verified=ok)
    f = AgentFindingsRepo(db)
    for rid in ("agr_v1", "agr_u1"):
        await f.record_from_advisory(
            intelligence_id=f"i-{rid}",
            run_id=rid,
            skill="session-debrief",
            session_date="2026-12-15",
            strategy_id="ALT-ORB-01",
            environment="paper",
            typed_output={
                "disagreements": [
                    {"statement": f"d1 {rid}", "grounded_in": ["ev"]},
                    {"statement": f"d2 {rid}", "grounded_in": ["ev"]},
                    {"statement": f"d3 {rid}", "grounded_in": ["ev"]},
                ],
                "open_questions": [f"q {rid}?"],
            },
        )
    items = {x["statement"]: x["finding_id"] for x in await f.list()}
    await f.review(items["d1 agr_v1"], verdict="confirmed", note="ok", reviewer="op", actioned_ref=None)
    await f.review(items["d2 agr_v1"], verdict="duplicate", note="dup", reviewer="op", actioned_ref=None)
    await f.review(items["d3 agr_v1"], verdict="rejected", note="no", reviewer="op", actioned_ref=None)
    v = (await agent_value(30))["findings"]
    assert v["total"] == 3 and "open_question" not in v["by_kind"]
    assert v["excluded"] == {"from_unverified_runs": 3, "ungrounded_open_questions": 2}
    assert v["reviewed"] == 3 and v["reviewed_excluding_duplicates"] == 2
    assert v["confirmed_rate"] == 0.5  # 1 confirmed of 2 (the duplicate is not a verdict on merit)


def test_skill_specs_cover_every_agent_skill():
    from alt_agi.agent_tier.skill_outputs import SKILL_SPECS

    assert set(SKILL_SPECS) == set(service.AGENT_SKILLS)
    assert SKILL_SPECS["session-debrief"].kinds == ("SESSION_DEBRIEF",)
    assert SKILL_SPECS["regime-review"].scope == SKILL_SPECS["catalyst-review"].scope == "public"


async def test_scheduled_slot_not_spent_while_gateway_down(db, monkeypatch):
    """Restart before Hermes resolves: the slot is deferred, no attempt is recorded."""
    from datetime import datetime as _dt
    from zoneinfo import ZoneInfo as _Z

    from alt_agi.agent_tier import gateway as _gw
    from alt_agi.agent_tier import service as _svc

    async def _down(**_kw):
        return {"configured": True, "up": False, "error": "ConnectError: Name or service not known"}

    monkeypatch.setattr(_gw, "probe", _down)
    monkeypatch.setattr(_svc.settings, "AGENT_URL", "http://hermes:8642")
    monkeypatch.setattr(_svc.settings, "AGENT_SCHEDULE", "regime-review@16:20")
    called = []

    async def _no_start(*a, **k):
        called.append(a)
        raise AssertionError("must not start while the gateway is down")

    monkeypatch.setattr(_svc, "start_run", _no_start)
    now = _dt(2026, 12, 16, 16, 33, tzinfo=_Z("America/New_York"))
    assert await _svc.maybe_start_scheduled(now) is None
    assert called == []
    assert "gateway down" in _svc.state().deferrals[("regime-review", "2026-12-16")]
    assert await _svc._repo().attempts_for(skill="regime-review", trigger="schedule", session_date="2026-12-16") == []
    _svc.state().deferrals.clear()


async def test_never_attempted_slot_after_cutoff_is_recorded_missed_not_run(db, monkeypatch):
    """A redeploy at 22:33 ET must not start today's slots late: each never-attempted slot
    is recorded skipped("missed: after cutoff"), once, and nothing starts."""
    monkeypatch.setattr(settings, "AGENT_SCHEDULE", "session-debrief@16:15,regime-review@16:20")
    started: list = []

    async def _no_start(*a, **k):
        started.append(a)
        raise AssertionError("must not start after the cutoff")

    monkeypatch.setattr(service, "start_run", _no_start)
    late = datetime(2026, 12, 16, 22, 33, tzinfo=ET)
    assert service.slot_state([], late) == ("missed", service.MISSED_REASON)
    assert service.slot_state([], late.replace(hour=19, minute=59))[0] == "open"
    assert await service.maybe_start_scheduled(late) is None
    assert await service.maybe_start_scheduled(late.replace(minute=40)) is None  # idempotent
    assert started == []
    for skill in ("session-debrief", "regime-review"):
        rows = await service._repo().attempts_for(skill=skill, trigger="schedule", session_date="2026-12-16")
        assert [(r["status"], r["error"]) for r in rows] == [("skipped", "missed: after cutoff 20:00 ET")], rows
    state = await service.schedule_state(late)
    assert {e["slot"] for e in state["entries"]} == {"taken"}


def test_schedule_rejects_times_at_or_after_the_cutoff():
    with pytest.raises(ValueError, match="cutoff"):
        service.parse_schedule("regime-review@20:00")


# ── public agent principal (Hermes public profile) at startup ────────────────

_PUBLIC_TOK = "hermes-public-token-0123456789abcdef"


def _with_public(environments):
    entries = [e if e["name"] != "hermes" else {**e, "environments": ["paper"]} for e in json.loads(TOKENS)]
    return json.dumps(
        entries
        + [
            {
                "name": "hermes-public",
                "token": _PUBLIC_TOK,
                "scopes": ["write"],
                **({"environments": environments} if environments is not None else {}),
            }
        ]
    )


def _prod(monkeypatch, tokens, **extra):
    for k, v in {
        "ENVIRONMENT": "production",
        "API_TOKENS": tokens,
        "CORS_ORIGINS": "https://x",
        "PIPELINE_ENABLED": False,
        "AGENT_REQUIRED": None,
        "AGENT_API_KEY": "gw-key-0123456789abcdef",
        "AGENT_SCHEDULE_ENVIRONMENT": "paper",
        "AGENT_SCHEDULE": "",
        "AGENT_PRINCIPALS": "hermes,hermes-public",
        "AGENT_PUBLIC_PRINCIPALS": "hermes-public",
        **extra,
    }.items():
        monkeypatch.setattr(settings, k, v)


def test_production_starts_with_the_public_profile_principal(monkeypatch):
    """The alt-infra wiring (deploy rolled back 2026-12-19): hermes ["paper"] + hermes-public
    ["public"], empty AGENT_SCHEDULE — must start; the public principal is exempt."""
    from alt_agi import main as main_mod

    _prod(monkeypatch, _with_public(["public"]))
    main_mod._validate_startup_config()  # does not raise


@pytest.mark.parametrize("envs", [None, ["paper"], ["public", "paper"], ["live"]])
def test_production_refuses_a_public_principal_that_can_read_account_data(monkeypatch, envs):
    from alt_agi import main as main_mod

    _prod(monkeypatch, _with_public(envs))
    with pytest.raises(RuntimeError, match=r'must have environments \["public"\]'):
        main_mod._validate_startup_config()


def test_production_refuses_only_public_agent_principals(monkeypatch):
    from alt_agi import main as main_mod

    _prod(monkeypatch, _with_public(["public"]), AGENT_PRINCIPALS="hermes-public")
    with pytest.raises(RuntimeError, match="no non-public agent principal"):
        main_mod._validate_startup_config()


def test_account_principal_outside_schedule_environment_still_refused(monkeypatch):
    from alt_agi import main as main_mod

    tokens = json.loads(_with_public(["public"]))
    tokens = [e if e["name"] != "hermes" else {**e, "environments": ["live"]} for e in tokens]
    _prod(monkeypatch, json.dumps(tokens))
    with pytest.raises(RuntimeError, match=r"outside the environments list of agent principal\(s\) \['hermes'\]"):
        main_mod._validate_startup_config()
