"""The ALT-ORB-01 persona profile is identity data. It matches the live skill and lever
catalogs, it is seeded on connect, and the opening-range pipeline does not read it.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from alt_agi.agent_tier.catalog import AGENT_SKILLS, PERSONA_SKILLS, PROFILE_HOST_SKILLS
from alt_agi.analytics.lever_value import LEVER_CATALOG
from alt_agi.api import ratelimit
from alt_agi.config import settings
from alt_agi.analytics.lever_value import CAVEATS
from alt_agi.contracts.profile import ORB_PROFILE, ORB_STRATEGY_ID
from alt_agi.contracts.registry import OPERATIONAL_TYPED_OUTPUTS
from alt_agi.main import app
from alt_agi.services.profiles import ORB_GATE_ONLY, is_orb_gate
from alt_agi.services.value_analytics import intelligence_gate_value, lever_registry
from alt_agi.storage.duckdb_database import DuckDatabase, set_duck

ROOT = Path(__file__).resolve().parents[2]
READ_TOK = "profile-reader-token-0123456789"
RUNNER_TOK = "profile-runner-token-0123456789"
TOKENS = [
    {"name": "dashboard", "token": READ_TOK, "scopes": ["read"]},
    {"name": "experiment-runner", "token": RUNNER_TOK, "scopes": ["write"]},
]


def _without_clock(profile: dict) -> dict:
    body = dict(profile)
    body.pop("recorded_at", None)
    return body


def test_orb_profile_matches_the_live_skill_and_lever_catalogs():
    non_orb = PROFILE_HOST_SKILLS | PERSONA_SKILLS
    assert set(ORB_PROFILE.skill_ids) == set(AGENT_SKILLS) - non_orb
    assert non_orb.isdisjoint(ORB_PROFILE.skill_ids)
    assert list(ORB_PROFILE.lever_ids) == [lever["lever_id"] for lever in LEVER_CATALOG]
    assert set(ORB_PROFILE.evidence_types) <= set(OPERATIONAL_TYPED_OUTPUTS)
    assert "TradeSignal" not in ORB_PROFILE.evidence_types
    assert "PositionSizeRecommendation" not in ORB_PROFILE.evidence_types
    assert ORB_PROFILE.persona == "Systematic day trader"
    assert ORB_PROFILE.decision_right == "gate"
    assert ORB_PROFILE.implementation_id == "orb-v1"
    assert ORB_PROFILE.strategy_id == ORB_STRATEGY_ID
    assert ORB_PROFILE.setup == "Opening-range breakout"
    assert ORB_PROFILE.style is None


def test_market_wide_orb_clock_does_not_branch_on_the_profile():
    """Premarket freshness and the veto math stay the ORB worker's clock and read."""
    roots = [
        ROOT / "alt_agi" / "mcp_server",
        ROOT / "alt_agi" / "analytics" / "lever_value.py",
        ROOT / "alt_agi" / "analytics" / "intel_gate_value.py",
        ROOT / "alt_agi" / "ops" / "freshness.py",
        ROOT / "alt_agi" / "pipeline" / "catalyst_veto.py",
    ]
    offenders: list[str] = []
    for root in roots:
        paths = [root] if root.is_file() else root.rglob("*.py")
        for path in paths:
            if "persona_profile" in path.read_text(encoding="utf-8"):
                offenders.append(str(path.relative_to(ROOT)))
    assert offenders == []


@pytest.fixture
def auth_on(monkeypatch):
    monkeypatch.setattr(settings, "ENVIRONMENT", "development")
    monkeypatch.setattr(settings, "API_TOKENS", json.dumps(TOKENS))
    monkeypatch.setattr(settings, "API_TOKEN", "")
    monkeypatch.setattr(settings, "EXPERIMENT_RUNNER_PRINCIPALS", "experiment-runner")
    ratelimit.reset()


@pytest.fixture
async def db():
    database = DuckDatabase(":memory:")
    await asyncio.get_event_loop().run_in_executor(None, database.connect)
    set_duck(database)
    yield database
    database.close()


async def test_connect_seeds_one_orb_profile(db):
    rows = await db.run_async(lambda: db._db.execute("SELECT strategy_id, builtin FROM persona_profiles").fetchall())
    assert sorted(rows) == [
        ("ALT-ADV-01", True),
        ("ALT-ALLOC-01", True),
        ("ALT-DISC-01", True),
        ("ALT-EVENT-01", True),
        ("ALT-FUND-01", True),
        ("ALT-FUT-01", True),
        ("ALT-INC-01", True),
        ("ALT-OPT-01", True),
        ("ALT-ORB-01", True),
        ("ALT-PREM-01", True),
        ("ALT-RET-01", True),
        ("ALT-SHORT-01", True),
        ("ALT-SWING-01", True),
        ("ALT-TACT-01", True),
    ]
    from alt_agi.services.profiles import get_profile

    profile = await get_profile(ORB_STRATEGY_ID)
    assert profile is not None
    assert _without_clock(profile.model_dump(mode="json")) == _without_clock(ORB_PROFILE.model_dump(mode="json"))
    # builtins are read from code (no table dependency); the seeded row is a display copy
    assert profile == ORB_PROFILE
    seeded = await db.run_async(
        lambda: db._db.execute("SELECT recorded_at FROM persona_profiles WHERE strategy_id=?", [ORB_STRATEGY_ID]).fetchone()
    )
    assert seeded is not None and seeded[0] is not None


async def test_profile_read_is_identity_only(auth_on, db):
    del auth_on
    headers = {"Authorization": f"Bearer {READ_TOK}"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        listed = await client.get("/v1/profiles", headers=headers)
        one = await client.get("/v1/profiles/ALT-ORB-01", headers=headers)
        missing = await client.get("/v1/profiles/ALT-NONE-01", headers=headers)
        denied = await client.get("/v1/profiles", headers={"Authorization": f"Bearer {RUNNER_TOK}"})
        anonymous = await client.get("/v1/profiles/ALT-ORB-01")
    assert listed.status_code == 200
    assert listed.json()["count"] == 14
    personas = {row["persona"] for row in listed.json()["profiles"]}
    assert personas == {
        "Systematic day trader",
        "Discretionary day trader",
        "Swing trader",
        "Event-driven trader",
        "Short seller",
        "Index futures day trader",
        "Directional options trader",
        "Premium seller",
        "Fundamental investor",
        "Equity-income investor",
        "Asset allocator",
        "Tactical allocator",
        "Retirement investor",
        "Investment advisor",
    }
    assert one.status_code == 200
    body = one.json()
    assert body["decision_right"] == "gate"
    assert body["implementation_id"] == "orb-v1"
    assert "order" not in body
    assert missing.status_code == 404
    assert denied.status_code == 403
    assert denied.json()["detail"]["error"] == "ROLE_PRINCIPAL_FORBIDDEN"
    assert anonymous.status_code == 401


async def test_only_the_seeded_profile_is_the_opening_range_gate(db):
    assert await is_orb_gate(db, ORB_STRATEGY_ID) is True
    assert await is_orb_gate(db, "ALT-DISC-01") is False
    assert await is_orb_gate(db, "ALT-FUT-01") is False
    assert await is_orb_gate(db, "ALT-TACT-01") is False
    assert await is_orb_gate(db, "ALT-RET-01") is False
    assert await is_orb_gate(db, "ALT-ADV-01") is False
    assert await is_orb_gate(db, "ALT-SWING-01") is False
    assert await is_orb_gate(db, None) is False
    assert await is_orb_gate(db, "") is False


async def test_lever_and_gate_reports_do_not_score_another_strategy(db):
    foreign_levers = await lever_registry(db, environment="paper", strategy_id="ALT-SWING-01")
    assert foreign_levers["levers"] == []
    assert foreign_levers["trades"] == []
    assert foreign_levers["missing"] == [ORB_GATE_ONLY]

    orb_levers = await lever_registry(db, environment="paper", strategy_id=ORB_STRATEGY_ID)
    assert [row["lever_id"] for row in orb_levers["levers"]] == list(ORB_PROFILE.lever_ids)
    assert orb_levers["caveats"] == CAVEATS

    foreign_gate = await intelligence_gate_value(db, environment="paper", strategy_id="ALT-SWING-01")
    assert foreign_gate["verdict"]["verdict"] == "COLLECTING"
    assert foreign_gate["verdict"]["reason"] == ORB_GATE_ONLY

    orb_gate = await intelligence_gate_value(db, environment="paper", strategy_id=ORB_STRATEGY_ID)
    assert orb_gate["verdict"]["reason"] != ORB_GATE_ONLY


async def test_snapshot_chain_skips_only_the_advise_personas(monkeypatch, db):
    """Every CANDIDATES snapshot is ranked as before the personas existed (ALT-ORB-01, a future
    ORB variant, a snapshot without a strategy_id); only a builtin advise persona is skipped."""
    del db
    import alt_agi.pipeline.runner as runner_mod

    ran: list[str] = []

    async def _noop(*_a, **_k):
        return None

    async def _list(*_a, **_k):
        return [
            {"snapshot_id": "orb", "context": {"strategy_id": "ALT-ORB-01"}},
            {"snapshot_id": "swing", "context": {"strategy_id": "ALT-SWING-01"}},
            {"snapshot_id": "variant", "context": {"strategy_id": "ALT-ORB-02"}},
            {"snapshot_id": "blank", "context": {}},
        ]

    async def _open(*_a, **_k):
        return False

    async def _chain(snap, *_a, **_k):
        ran.append(snap["snapshot_id"])

    monkeypatch.setattr(runner_mod, "session_date_et", lambda: "2026-12-16")
    monkeypatch.setattr(runner_mod, "is_trading_day", lambda _d: True)
    monkeypatch.setattr(runner_mod, "_chain_window_open", lambda _d: True)
    for name in (
        "_auto_import_if_needed",
        "_run_premarket_scan_if_needed",
        "_run_premarket_regime_if_needed",
        "_run_event_calendar_if_needed",
        "_run_eligibility_if_needed",
    ):
        monkeypatch.setattr(runner_mod, name, _noop)
    monkeypatch.setattr(runner_mod, "_list_candidate_snapshots", _list)
    monkeypatch.setattr(runner_mod, "_ranking_exists", _open)
    monkeypatch.setattr(runner_mod, "_run_pipeline_for_snapshot", _chain)

    await runner_mod._poll_and_run()
    assert ran == ["orb", "variant", "blank"]
