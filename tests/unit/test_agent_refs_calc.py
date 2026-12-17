"""Compute-by-reference path resolution and the safe calc evaluator."""
from __future__ import annotations

import asyncio
import statistics
from datetime import datetime, timezone

import pytest

from alt_agi.agent_tier.refs import InputRef, RefError, as_numbers, resolve_inputs, resolve_path
from alt_agi.agent_tier.safe_calc import CalcError, evaluate
from alt_agi.storage.duckdb_database import DuckDatabase, set_duck
from alt_agi.storage.evidence_ledger import EvidenceLedgerRepo

PAYLOAD = {"payload": {"closed_trades": [{"net_pnl": "1.5"}, {"net_pnl": "-2"}, {"net_pnl": "4"}],
                       "returns": [0.01, -0.02, 0.03, 0.005]}}


def test_resolve_path_fields_indexes_slices_and_map():
    assert resolve_path(PAYLOAD, "payload.returns[-2:]") == [0.03, 0.005]
    assert resolve_path(PAYLOAD, "payload.returns[0]") == 0.01
    assert resolve_path(PAYLOAD, ".payload.closed_trades[*].net_pnl") == ["1.5", "-2", "4"]
    assert resolve_path(PAYLOAD, "payload.closed_trades[-2:].net_pnl") == ["-2", "4"]
    assert resolve_path(PAYLOAD, "") is PAYLOAD


@pytest.mark.parametrize("path", ["payload.nope", "payload.returns[9]", "payload.returns.x",
                                  "payload.returns[1:2:3]", "payload;drop", "a" * 201])
def test_resolve_path_rejects_bad_paths(path):
    with pytest.raises(RefError):
        resolve_path(PAYLOAD, path)


def test_as_numbers_rejects_non_numeric():
    assert as_numbers("x", ["1.5", 2]) == [1.5, 2.0]
    for bad in (["abc"], [None], [True], [float("nan")]):
        with pytest.raises(RefError):
            as_numbers("x", bad)


def test_input_ref_is_ref_xor_given():
    InputRef(ref="ev_x_1_ab", path="payload.returns")
    InputRef(given=[0.1, 0.2])
    for bad in ({}, {"ref": "ev_x_1_ab", "given": 1.0}, {"given": 1.0, "path": "a"}, {"ref": "e", "x": 1}):
        with pytest.raises(ValueError):
            InputRef(**bad)


@pytest.fixture
def ledger_db():
    db = DuckDatabase(":memory:")
    db.connect()
    set_duck(db)
    yield EvidenceLedgerRepo(db)
    db.close()


def _record(repo, run_id, payload=PAYLOAD):
    now = datetime(2026, 12, 15, 21, 0, tzinfo=timezone.utc)
    return asyncio.run(repo.record(run_id=run_id, tool="get_snapshot", args={}, payload=payload,
                                   source="alt-agi:snapshot", source_reference="snap-1",
                                   as_of=now, known_at=now))


def test_resolve_inputs_refs_given_and_refusals(ledger_db):
    entry = _record(ledger_db, "agr_aaaa")
    other = _record(ledger_db, "agr_bbbb")
    named = {"r": InputRef(ref=entry["evidence_id"], path="payload.returns[-2:]"),
             "x": InputRef(given=[1.0, 2.0])}
    values, inputs, derived = asyncio.run(resolve_inputs(named, run_id="agr_aaaa", floor_seq=1))
    assert values == {"r": [0.03, 0.005], "x": [1.0, 2.0]}
    assert inputs[0] == {"name": "r", "ref": entry["evidence_id"], "path": "payload.returns[-2:]", "from": "ref",
                         "value": None}   # lists are not repeated; scalars are recorded
    assert inputs[1]["from"] == "given" and "not derived" in inputs[1]["flag"]
    assert derived == [entry["evidence_id"]]

    def refused(named, floor=1, run="agr_aaaa"):
        with pytest.raises(RefError) as exc:
            asyncio.run(resolve_inputs(named, run_id=run, floor_seq=floor))
        return str(exc.value)

    # recorded after this call started (seq 1 > floor 0): a same-step result
    assert "same step" in refused({"r": InputRef(ref=entry["evidence_id"])}, floor=0)
    assert "another agent run" in refused({"r": InputRef(ref=other["evidence_id"])})
    assert "unknown evidence id" in refused({"r": InputRef(ref="ev_aaaa_9_ffff")})
    assert "inside an alt-agi agent run" in refused({"r": InputRef(ref=entry["evidence_id"])}, run=None)


def test_oversized_payload_cannot_be_referenced(ledger_db, monkeypatch):
    from alt_agi.config import settings
    monkeypatch.setattr(settings, "EVIDENCE_MAX_PAYLOAD_BYTES", 10)
    entry = _record(ledger_db, "agr_aaaa")
    assert entry["payload_kept"] is False
    with pytest.raises(RefError, match="per-entry cap of 10 bytes"):
        asyncio.run(resolve_inputs({"r": InputRef(ref=entry["evidence_id"])}, run_id="agr_aaaa", floor_seq=5))


def test_ledger_default_caps():
    from alt_agi.config import Settings
    s = Settings(_env_file=None)
    assert s.EVIDENCE_MAX_PAYLOAD_BYTES == 256 * 1024
    assert s.EVIDENCE_MAX_ENTRIES_PER_RUN == 2_000
    assert s.EVIDENCE_MAX_RUN_PAYLOAD_BYTES == 10_000_000


def test_payload_over_256kb_is_digest_only(ledger_db):
    big = {"rows": ["x" * 1000] * 300}          # ~300 KB > 256 KB, < old 1 MB cap
    entry = _record(ledger_db, "agr_big", payload=big)
    assert entry["payload_kept"] is False and entry["payload"] is None
    assert entry["payload_sha256"] and entry["payload_bytes"] > 256 * 1024
    stored = asyncio.run(ledger_db.get_many([entry["evidence_id"]]))[entry["evidence_id"]]
    assert stored["payload"] is None and stored["payload_kept"] is False
    assert "per-entry cap" in stored["drop_reason"]
    with pytest.raises(RefError, match="can still be cited"):
        asyncio.run(resolve_inputs({"r": InputRef(ref=entry["evidence_id"], path="rows[0]")},
                                   run_id="agr_big", floor_seq=5))


def test_run_entry_cap_records_digest_only(ledger_db, monkeypatch):
    from alt_agi.config import settings
    monkeypatch.setattr(settings, "EVIDENCE_MAX_ENTRIES_PER_RUN", 3)
    entries = [_record(ledger_db, "agr_cap") for _ in range(5)]
    assert [e["payload_kept"] for e in entries] == [True, True, True, False, False]
    assert entries[3]["payload_sha256"] == entries[0]["payload_sha256"]   # digest still recorded
    assert "3 evidence entries" in entries[3]["drop_reason"]
    # another run is unaffected by this run's cap
    assert _record(ledger_db, "agr_other")["payload_kept"] is True
    # kept entries still resolve; the over-cap one is refused with the reason
    ok, _, _ = asyncio.run(resolve_inputs({"r": InputRef(ref=entries[2]["evidence_id"], path="payload.returns[0]")},
                                          run_id="agr_cap", floor_seq=10))
    assert ok == {"r": 0.01}
    with pytest.raises(RefError, match="3 evidence entries"):
        asyncio.run(resolve_inputs({"r": InputRef(ref=entries[4]["evidence_id"])}, run_id="agr_cap", floor_seq=10))


def test_run_byte_cap_records_digest_only(ledger_db, monkeypatch):
    from alt_agi.config import settings
    from alt_agi.storage.evidence_ledger import canonical_json
    size = len(canonical_json(PAYLOAD).encode())
    monkeypatch.setattr(settings, "EVIDENCE_MAX_RUN_PAYLOAD_BYTES", size * 2 + 1)
    kept = [_record(ledger_db, "agr_bytes")["payload_kept"] for _ in range(4)]
    assert kept == [True, True, False, False]
    rows = asyncio.run(ledger_db.list_for_run("agr_bytes"))
    assert sum(r["payload_bytes"] for r in rows if r["payload_kept"]) <= size * 2 + 1
    assert "bytes of kept evidence payload" in rows[2]["drop_reason"]


def test_calc_evaluates_whitelisted_expressions():
    r = [0.01, -0.02, 0.03, 0.005]
    assert evaluate("sum(r)", {"r": r})[0] == pytest.approx(0.025)
    assert evaluate("mean(r[-2:]) * 252", {"r": r}) == (pytest.approx(4.41), [252.0])
    assert evaluate("max(r) - min(r)", {"r": r})[0] == pytest.approx(0.05)
    assert evaluate("round(stdev(r), 4)", {"r": r})[0] == round(statistics.stdev(r), 4) == 0.0206
    assert evaluate("len(r) + r[0] * 100", {"r": r})[0] == pytest.approx(5.0)
    # constants are reported (index / round digits are not data)
    assert evaluate("r[-1] * 0.5 + round(r[0], 3)", {"r": r})[1] == [0.5]


@pytest.mark.parametrize("expr", [
    "__import__('os').system('x')", "r.__class__", "[x for x in r]", "(lambda: 1)()", "'a' * 3",
    "open('f')", "mean(r, key=1)", "r if r else 1", "r < 1", "2 ** 99", "1e300 ** 16", "1 / 0",
    "r + 1", "r", "unknown + 1", "r[::2]", "r[True]", "eval('1')", "x" * 501, "+".join(["1"] * 150),
    "sqrt(-1)", "stdev(r[:1])",
])
def test_calc_rejects_unsafe_or_invalid(expr):
    with pytest.raises(CalcError):
        evaluate(expr, {"r": [0.01, 0.02]})


@pytest.mark.parametrize("expr", [
    "round(1, 1e400)", "round(r[0], 1e309)", "round(1e308, -1e400)", "9" * 400 + " + 1",
    "abs(1e400)", "max(1e400, 1)", "round(1, -1e400)",
])
def test_calc_overflow_and_value_errors_become_calc_errors(expr):
    with pytest.raises(CalcError):
        evaluate(expr, {"r": [0.01, 0.02]})


def test_calc_fuzz_raises_only_calc_error():
    import random
    rng = random.Random(20261216)
    atoms = ["0", "1", "-1", "1e400", "1e308", "1e-308", "9" * 330, "0.5", "r[0]", "r[-1]",
             "len(r)", "x", "1e16", "-1e16", "17"]
    funcs = ["abs", "sqrt", "round", "sum", "min", "max", "mean", "median", "stdev", "len"]
    ops = ["+", "-", "*", "/", "//", "%", "**"]

    def gen(depth: int) -> str:
        roll = rng.random()
        if depth == 0 or roll < 0.3:
            return rng.choice(atoms)
        if roll < 0.65:
            return f"({gen(depth - 1)} {rng.choice(ops)} {gen(depth - 1)})"
        fn = rng.choice(funcs)
        if fn in ("sum", "mean", "median", "stdev", "len"):
            return f"{fn}(r)" if rng.random() < 0.5 else f"{fn}({gen(depth - 1)})"
        if fn in ("round", "min", "max"):
            return f"{fn}({gen(depth - 1)}, {gen(depth - 1)})"
        return f"{fn}({gen(depth - 1)})"

    for _ in range(3000):
        expr = gen(4)
        try:
            value, _consts = evaluate(expr, {"r": [0.01, -0.02, 1e308], "x": -3.0})
        except CalcError:
            continue
        assert isinstance(value, float)


def test_evidence_id_nonce_is_64_bits():
    import re

    from alt_agi.storage.evidence_ledger import mint_evidence_id
    ids = {mint_evidence_id("agr_0123456789abcdef", 7) for _ in range(50)}
    assert len(ids) == 50
    for eid in ids:
        assert re.fullmatch(r"ev_0123456789ab_7_[0-9a-f]{16}", eid), eid
        assert len(eid) <= 80
