"""Behaviour pinning for POST /v1/import/backend (alt_agi.services.backend_import).

The backend adapter is faked; tests pin the provenance gate (fail closed), the
503/422 error bodies, and the accounting of store_backend_snapshots. Snapshot
validation itself is stubbed — its rules are covered by the snapshot tests.
"""
from __future__ import annotations

import pytest

from alt_agi.contracts.errors import DomainError
from alt_agi.services import backend_import as imports_mod
from alt_agi.api.auth import Principal
from alt_agi.storage.duckdb_repositories import ConflictError

ADMIN = Principal(name="ops-admin", scopes=frozenset({"admin"}))


class _Adapter:
    available = True
    caps: dict | Exception = {"is_production_deployment": True}
    snaps: list | Exception = []
    seen: dict = {}

    def __init__(self, *a, **k):
        pass

    async def is_available(self):
        return type(self).available

    async def capabilities(self):
        if isinstance(type(self).caps, Exception):
            raise type(self).caps
        return type(self).caps

    async def import_snapshots(self, *, snapshot_type=None, session_date=None):
        type(self).seen = {"snapshot_type": snapshot_type, "session_date": session_date}
        if isinstance(type(self).snaps, Exception):
            raise type(self).snaps
        return type(self).snaps


@pytest.fixture
def adapter(monkeypatch):
    cls = type("A", (_Adapter,), {"available": True, "caps": {"is_production_deployment": True},
                                  "snaps": [], "seen": {}})
    monkeypatch.setattr(imports_mod, "BackendAdapter", cls)
    monkeypatch.setattr(imports_mod.settings, "BACKEND_BASE_URL", "http://backend:8000")
    return cls


async def _call(body=None):
    return await imports_mod.import_from_backend(body or {}, ADMIN)


async def test_unconfigured_base_url_is_503(monkeypatch):
    monkeypatch.setattr(imports_mod.settings, "BACKEND_BASE_URL", "")
    with pytest.raises(DomainError) as exc:
        await _call()
    assert exc.value.status_code == 503 and "BACKEND_BASE_URL not configured" in exc.value.detail


async def test_backend_unavailable_is_503(adapter):
    adapter.available = False
    with pytest.raises(DomainError) as exc:
        await _call()
    assert exc.value.status_code == 503 and "unavailable" in exc.value.detail


async def test_test_deployment_is_provenance_rejected(adapter):
    adapter.caps = {"is_production_deployment": False, "provenance_warning": "w", "installation_id": "test-1"}
    with pytest.raises(DomainError) as exc:
        await _call()
    assert exc.value.status_code == 422
    d = exc.value.detail
    assert d["error"] == "PROVENANCE_REJECTED" and d["provenance_warning"] == "w" and d["installation_id"] == "test-1"


async def test_missing_flag_is_provenance_rejected(adapter):
    adapter.caps = {}
    with pytest.raises(DomainError) as exc:
        await _call()
    assert exc.value.status_code == 422 and exc.value.detail["error"] == "PROVENANCE_REJECTED"


async def test_capabilities_error_fails_closed(adapter):
    adapter.caps = RuntimeError("boom")
    with pytest.raises(DomainError) as exc:
        await _call()
    assert exc.value.status_code == 503
    assert exc.value.detail["error"] == "PROVENANCE_UNVERIFIABLE" and "boom" in exc.value.detail["detail"]


async def test_import_backend_unavailable_mid_import_is_503(adapter):
    from alt_agi.adapters.backend import BackendUnavailableError

    adapter.snaps = BackendUnavailableError("rate limited")
    with pytest.raises(DomainError) as exc:
        await _call({"snapshot_type": "CANDIDATES"})
    assert exc.value.status_code == 503 and exc.value.detail == "rate limited"


async def test_no_snapshots_is_503(adapter):
    with pytest.raises(DomainError) as exc:
        await _call({"snapshot_type": "CANDIDATES", "session_date": "2026-12-16"})
    assert exc.value.status_code == 503 and "no snapshots" in exc.value.detail
    assert adapter.seen == {"snapshot_type": "CANDIDATES", "session_date": "2026-12-16"}


async def test_success_delegates_with_principal_name(adapter, monkeypatch):
    adapter.snaps = [{"snapshot_id": "s1"}]
    seen = {}

    async def fake_store(snaps, *, produced_by=None):
        seen.update(snaps=snaps, produced_by=produced_by)
        return {"imported": 1}

    monkeypatch.setattr(imports_mod, "store_backend_snapshots", fake_store)
    assert await _call() == {"imported": 1}
    assert seen == {"snaps": [{"snapshot_id": "s1"}], "produced_by": "ops-admin"}


# ── store_backend_snapshots accounting ─────────────────────────────────────

class _Repo:
    def __init__(self, outcomes):
        self.outcomes, self.rows = outcomes, []

    async def insert(self, row):
        self.rows.append(row)
        out = self.outcomes[row["snapshot_id"]]
        if isinstance(out, Exception):
            raise out
        return out


class _Duck:
    checkpoints = 0

    async def checkpoint(self):
        type(self).checkpoints += 1


@pytest.fixture
def store_env(monkeypatch):
    repo = _Repo({"new": "created", "dup": "exists", "conf": ConflictError("x"), "err": RuntimeError("disk")})
    duck = type("D", (_Duck,), {"checkpoints": 0})
    monkeypatch.setattr(imports_mod, "snapshot_repo", lambda: repo)
    monkeypatch.setattr(imports_mod, "get_duck", lambda: duck())
    monkeypatch.setattr(imports_mod, "validate_snapshot",
                        lambda s: ["bad payload"] if s.get("invalid") else [])
    monkeypatch.setattr(imports_mod, "snapshot_row",
                        lambda s, default_source_ref, default_quality: {
                            "snapshot_id": s["snapshot_id"], "source_ref": default_source_ref,
                            "quality": default_quality})
    return repo, duck


async def test_store_counts_every_outcome(store_env):
    repo, duck = store_env
    out = await imports_mod.store_backend_snapshots(
        [{"snapshot_id": "new"}, {}, {"snapshot_id": "bad", "invalid": True}, {"snapshot_id": "dup"},
         {"snapshot_id": "conf"}, {"snapshot_id": "err"}],
        produced_by="ops-admin")
    assert out == {
        "imported": 1, "skipped": 5, "total": 6, "snapshot_ids": ["new", "dup"],
        "rejected": [{"snapshot_id": "bad", "errors": ["bad payload"]},
                     {"snapshot_id": "conf", "errors": ["Conflicting content for existing ID"]},
                     {"snapshot_id": "err", "errors": ["disk"]}],
    }
    assert all(r["produced_by"] == "ops-admin" and r["source_ref"] == "backend" and r["quality"] == "PARTIAL"
               for r in repo.rows)
    assert duck.checkpoints == 1


async def test_store_defaults_to_pipeline_principal_and_skips_checkpoint(store_env, monkeypatch):
    from alt_agi.services import provenance

    repo, duck = store_env
    monkeypatch.setattr(provenance, "pipeline_principal_name", lambda: "pipeline")
    out = await imports_mod.store_backend_snapshots([{"snapshot_id": "dup"}])
    assert out["imported"] == 0 and out["skipped"] == 1 and repo.rows[0]["produced_by"] == "pipeline"
    assert duck.checkpoints == 0
