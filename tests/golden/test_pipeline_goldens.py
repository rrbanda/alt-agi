"""Golden: every deterministic pipeline skill's published record (incl. intelligence id,
supersession, server ``recorded_at`` and content digest) for one fixed session, and the
worker-facing read endpoints over that session.

See tests/golden/harness.py for the replayed timeline and the faked providers, and
tests/golden/_golden.py for updating (ALT_AGI_UPDATE_GOLDENS=1)."""
from __future__ import annotations

from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from alt_agi.main import app
from alt_agi.storage.duckdb_database import DuckDatabase, set_duck
from tests.golden import harness as h
from tests.golden._golden import assert_golden


async def _noop_monitor(*a, **k):
    return None


@pytest.fixture
def golden_db(monkeypatch):
    h.apply_settings(monkeypatch)
    db = DuckDatabase(":memory:")
    db.connect()
    h.install_sql_clock(db)
    set_duck(db)
    yield db
    db.close()


@pytest.fixture
def client(golden_db):
    with patch("alt_agi.main.freshness_mod.run_monitor", new=_noop_monitor):
        yield TestClient(app)


@pytest.fixture
def session(client, golden_db):
    return client, golden_db, h.run_session(client, golden_db)


def _ids(result: dict) -> list[str]:
    rec = result.get("existing") if result.get("created") is False else result
    return [rec["intelligence_id"]] if rec and rec.get("intelligence_id") else []


def test_pipeline_skill_records_golden(session):
    client, db, out = session
    summary = {step: {"created": res.get("created", True), "intelligence_id": (_ids(res) or [None])[0],
                      "skipped": res.get("skipped")}
               for step, res in out.items()}
    assert_golden("pipeline/run_summary", summary)
    all_ids = [r[0] for r in db._db.execute(
        "SELECT intelligence_id FROM intelligence ORDER BY recorded_at, intelligence_id").fetchall()]
    assert_golden("pipeline/intelligence_ids", all_ids)
    for iid in all_ids:
        assert_golden(f"pipeline/records/{iid}", h.stored_record(client, db, iid))


def test_snapshot_digests_golden(session):
    _client, db, _out = session
    rows = db._db.execute(
        "SELECT snapshot_id, snapshot_type, source_type, content_digest, canonical_digest, "
        "CAST(recorded_at AS VARCHAR) FROM snapshots ORDER BY snapshot_id").fetchall()
    assert_golden("pipeline/snapshots", [list(r) for r in rows])


# ── worker-facing reads ───────────────────────────────────────────────────────

KNOWN_AT = h.et(9, 40).isoformat()        # the worker's decision instant after the freeze
OPERATIONAL_TYPES = ("MarketRegimeAssessment", "PremktScanResult", "CatalystAssessment",
                     "CandidateRanking", "EventCalendar", "EligibilityAssessment")


def _get(client, path, params=None, tok=h.WORKER_TOK):
    resp = client.get(path, params=params or {}, headers=h.H(tok))
    return {"status_code": resp.status_code, "body": resp.json()}


@pytest.mark.parametrize("typed_output_type", OPERATIONAL_TYPES)
def test_worker_intelligence_reads_golden(session, typed_output_type):
    client, _db, _out = session
    base = {"strategy_id": h.STRATEGY, "environment": "paper", "typed_output_type": typed_output_type}
    assert_golden(f"worker/intelligence_{typed_output_type}", {
        # the worker's query, point-in-time at its decision instant
        "known_at": _get(client, "/v1/intelligence", {**base, "known_at": KNOWN_AT}),
        # the same query against the current state (records are expired by wall time)
        "current_including_expired": _get(client, "/v1/intelligence", {**base, "exclude_expired": "false"}),
    })


def test_worker_premarket_scan_golden(session):
    client, _db, _out = session
    assert_golden("worker/premarket_scan", {
        "known_at_after_early": _get(client, "/v1/premarket-scan",
                                     {"session_date": h.SESSION, "known_at": h.et(8, 30).isoformat()}),
        "known_at_after_late": _get(client, "/v1/premarket-scan", {"session_date": h.SESSION, "known_at": KNOWN_AT}),
        "known_at_default_session": _get(client, "/v1/premarket-scan", {"known_at": KNOWN_AT}),
        "before_any_scan": _get(client, "/v1/premarket-scan",
                                {"session_date": h.SESSION, "known_at": h.et(8, 0).isoformat()}),
    })


def test_worker_event_calendar_and_eligibility_golden(session):
    client, _db, _out = session
    assert_golden("worker/event_calendar", _get(client, "/v1/market-data/event-calendar",
                                                {"session_date": h.SESSION}))
    assert_golden("worker/eligibility", _get(client, "/v1/market-data/eligibility",
                                             {"session_date": h.SESSION}))


def test_trade_outcome_snapshot_round_trip_golden(client, golden_db):
    snap = h.trade_outcome_snapshot()
    with h.frozen(h.et(16, 5, 30)):
        first = client.post("/v1/snapshots", json=snap, headers=h.H(h.WORKER_TOK))
        replay = client.post("/v1/snapshots", json=snap, headers=h.H(h.WORKER_TOK))
    conflict = client.post("/v1/snapshots", json={**snap, "payload": {**snap["payload"], "closed_trades": []}},
                           headers=h.H(h.WORKER_TOK))
    got = client.get(f"/v1/snapshots/{snap['snapshot_id']}", headers=h.H(h.WORKER_TOK))
    listed = client.get("/v1/snapshots", params={"snapshot_type": "TRADE_OUTCOME", "environment": "paper",
                                                 "strategy_id": h.STRATEGY}, headers=h.H(h.WORKER_TOK))
    row = golden_db._db.execute("SELECT content_digest, canonical_digest FROM snapshots WHERE snapshot_id=?",
                                [snap["snapshot_id"]]).fetchone()
    assert_golden("worker/trade_outcome_round_trip", {
        "post": {"status_code": first.status_code, "body": first.json()},
        "idempotent_replay": {"status_code": replay.status_code, "body": replay.json()},
        "conflicting_replay": {"status_code": conflict.status_code, "body": conflict.json()},
        "get": {"status_code": got.status_code, "body": got.json()},
        "list": {"status_code": listed.status_code, "body": listed.json()},
        "stored_digests": list(row),
    })


# ── catalyst vetoes (EDGAR stubbed) ───────────────────────────────────────────

class _FakeEdgar:
    CIKS = {"AAAA": "0000000001", "BBBB": "0000000002", "CCCC": "0000000003"}
    SUBMISSIONS = {
        "0000000001": ([  # priced offering + PIPE after yesterday's close → veto
            {"form": "424B5", "accepted_at": "2026-12-15T22:01:00+00:00", "items": [],
             "accession_no": "a-1"},
            {"form": "8-K", "accepted_at": "2026-12-16T12:30:00+00:00", "items": ["3.02", "9.01"],
             "accession_no": "a-2"}], {"sic": "3674"}),
        "0000000002": ([  # old filing (before the window) and a benign 8-K → no veto
            {"form": "S-3", "accepted_at": "2026-12-01T15:00:00+00:00", "items": [], "accession_no": "b-1"},
            {"form": "8-K", "accepted_at": "2026-12-16T11:00:00+00:00", "items": ["7.01"],
             "accession_no": "b-2"}], {"sic": "7372"}),
    }

    async def lookup_cik(self, symbol):
        if symbol == "DDDD":
            return None, {"provider": "sec-edgar", "kind": "timeout"}
        return self.CIKS.get(symbol), None

    async def fetch_submissions(self, cik):
        if cik == "0000000003":
            return None, None, {"provider": "sec-edgar", "kind": "http_503"}
        filings, meta = self.SUBMISSIONS[cik]
        return filings, meta, None


def test_catalyst_vetoes_golden(client, monkeypatch):
    from datetime import datetime as _dt

    from alt_agi.adapters import sec_edgar
    from alt_agi.pipeline import catalyst_veto

    frozen_now = h.et(10, 5)

    class _FrozenDatetime(_dt):
        @classmethod
        def now(cls, tz=None):
            return frozen_now if tz is None else frozen_now.astimezone(tz)

    monkeypatch.setattr(sec_edgar, "SecEdgarAdapter", _FakeEdgar)
    monkeypatch.setattr(catalyst_veto, "datetime", _FrozenDatetime)
    monkeypatch.setattr("alt_agi.api.event_risk.session_date_et", lambda *a, **k: h.SESSION)
    resp = client.get("/v1/market-data/catalyst-vetoes",
                      params={"symbols": "aaaa,BBBB,CCCC,DDDD,EEEE", "session_date": h.SESSION},
                      headers=h.H(h.WORKER_TOK))
    old = client.get("/v1/market-data/catalyst-vetoes",
                     params={"symbols": "AAAA", "session_date": "2026-12-01"}, headers=h.H(h.WORKER_TOK))
    assert_golden("worker/catalyst_vetoes", {
        "status_code": resp.status_code, "body": resp.json(),
        "outside_session_window": {"status_code": old.status_code, "body": old.json()},
    })
