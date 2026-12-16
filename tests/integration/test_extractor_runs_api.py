"""Migration 6 (extractor_runs) and the /v1/extractors provenance API."""
from __future__ import annotations

import hashlib

import duckdb
import pytest

from alt_agi.extractors.tasks import CATALYST_CLASSIFICATION, TASKS
from alt_agi.storage.duckdb_database import _SCHEMA, LATEST_SCHEMA_VERSION, apply_schema
from tests.integration.test_security_ops import (  # noqa: F401
    ADMIN_TOK, H, READ_TOK, WRITE_TOK, client, scoped,
)

SHA_A = hashlib.sha256(b"a").hexdigest()


def _row(run_id="xr-0001", **over):
    row = {
        "run_id": run_id,
        "task": "catalyst_classification",
        "task_version": "1.0.0",
        "prompt_sha256": CATALYST_CLASSIFICATION.prompt_sha256,
        "model": "model-x-2026-09-01",
        "provider": "openai-compatible",
        "params": {"temperature": 0, "seed": 7},
        "input_digest": SHA_A,
        "input": {"symbol": "ACME", "items": [{"item_id": "N1"}]},
        "raw_response": '{"label": "NONE"}',
        "parsed": {"label": "NONE"},
        "valid": True,
        "error": None,
        "latency_ms": 120,
        "intelligence_id": "catalyst-research-2026-11-10-abc",
    }
    row.update(over)
    return row


def test_fresh_database_has_extractor_runs_at_schema_6():
    conn = duckdb.connect(":memory:")
    assert apply_schema(conn) == LATEST_SCHEMA_VERSION
    assert LATEST_SCHEMA_VERSION >= 6
    cols = {r[0] for r in conn.execute("DESCRIBE extractor_runs").fetchall()}
    assert {"run_id", "task", "task_version", "prompt_sha256", "model", "provider", "params",
            "input_digest", "input", "raw_response", "parsed", "valid", "error", "latency_ms",
            "created_at", "intelligence_id"} <= cols


def test_v3_database_upgrades_in_place_to_include_extractor_runs(tmp_path):
    path = str(tmp_path / "v3.duckdb")
    conn = duckdb.connect(path)
    for stmt in _SCHEMA.strip().split(";\n"):
        if stmt.strip():
            conn.execute(stmt)
    conn.execute("INSERT INTO metadata VALUES ('schema_version', '3')")
    conn.close()
    conn = duckdb.connect(path)
    assert apply_schema(conn) == LATEST_SCHEMA_VERSION
    assert conn.execute("SELECT COUNT(*) FROM extractor_runs").fetchone()[0] == 0
    applied = conn.execute("SELECT value FROM metadata WHERE key='migration_6_applied_at'").fetchone()
    assert applied is not None


@pytest.mark.asyncio
async def test_record_and_audit_runs(client):  # noqa: F811
    r = await client.post("/v1/extractors/runs", json=_row())
    assert r.status_code == 201 and r.json()["created"] is True
    # idempotent replay of identical content
    r = await client.post("/v1/extractors/runs", json=_row())
    assert r.status_code == 201 and r.json()["created"] is False
    # same id, different content → conflict (append-only)
    r = await client.post("/v1/extractors/runs", json=_row(parsed={"label": "OFFERING"}))
    assert r.status_code == 409

    await client.post("/v1/extractors/runs", json=_row(
        "xr-0002", valid=False, parsed=None, error="timeout", model="other-model",
        intelligence_id=None))

    listing = (await client.get("/v1/extractors/runs")).json()
    assert listing["total"] == 2
    assert "raw_response" not in listing["items"][0] and "input" not in listing["items"][0]

    only_invalid = (await client.get("/v1/extractors/runs", params={"valid": "false"})).json()
    assert [i["run_id"] for i in only_invalid["items"]] == ["xr-0002"]
    by_intel = (await client.get("/v1/extractors/runs", params={
        "intelligence_id": "catalyst-research-2026-11-10-abc"})).json()
    assert [i["run_id"] for i in by_intel["items"]] == ["xr-0001"]
    by_prompt = (await client.get("/v1/extractors/runs", params={
        "prompt_sha256": CATALYST_CLASSIFICATION.prompt_sha256, "model": "model-x-2026-09-01",
        "include_payload": "true"})).json()
    assert by_prompt["total"] == 1
    item = by_prompt["items"][0]
    assert item["params"] == {"temperature": 0, "seed": 7}
    assert item["raw_response"] == '{"label": "NONE"}'

    one = (await client.get("/v1/extractors/runs/xr-0001")).json()
    assert one["parsed"] == {"label": "NONE"} and one["input"]["symbol"] == "ACME"
    assert one["created_at"].endswith("+00:00")
    assert (await client.get("/v1/extractors/runs/nope")).status_code == 404


@pytest.mark.asyncio
async def test_run_validation(client):  # noqa: F811
    assert (await client.post("/v1/extractors/runs", json=_row(prompt_sha256="abc"))).status_code == 422
    assert (await client.post("/v1/extractors/runs", json=_row(parsed=None))).status_code == 422
    assert (await client.post("/v1/extractors/runs",
                              json=_row(valid=False, parsed=None, error=None))).status_code == 422
    assert (await client.post("/v1/extractors/runs", json={**_row(), "api_key": "x"})).status_code == 422
    r = await client.get("/v1/extractors/runs", params={"since": "2026-11-10T00:00:00"})
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_tasks_endpoint_exposes_prompt_hashes(client):  # noqa: F811
    tasks = {t["name"]: t for t in (await client.get("/v1/extractors/tasks")).json()["tasks"]}
    assert tasks.keys() == TASKS.keys()
    assert tasks["catalyst_classification"]["prompt_sha256"] == CATALYST_CLASSIFICATION.prompt_sha256


@pytest.mark.asyncio
async def test_scopes_read_can_audit_but_not_write(client, scoped):  # noqa: F811
    assert (await client.get("/v1/extractors/runs")).status_code == 401
    assert (await client.get("/v1/extractors/runs", headers=H(READ_TOK))).status_code == 200
    assert (await client.post("/v1/extractors/runs", json=_row(), headers=H(READ_TOK))).status_code == 403
    # WRITE_TOK is the "hermes" agent principal: agents never record extractor runs
    assert (await client.post("/v1/extractors/runs", json=_row(), headers=H(WRITE_TOK))).status_code == 403
    assert (await client.post("/v1/extractors/runs", json=_row(), headers=H(ADMIN_TOK))).status_code == 201
