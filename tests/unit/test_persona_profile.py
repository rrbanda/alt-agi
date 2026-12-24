"""Persona profiles are data: typed rules + a template. ALT-ORB-01 is the only builtin and the
only gate, defined in code and locked to the live skill / lever catalogs."""

from __future__ import annotations

import asyncio
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from alt_agi.agent_tier.catalog import AGENT_SKILLS, PROFILE_SKILLS, office_skills
from alt_agi.analytics.lever_value import CAVEATS, LEVER_CATALOG
from alt_agi.contracts.profile import (
    ADVISE_SKILLS,
    BUILTIN_PROFILES,
    ORB_PROFILE,
    ORB_STRATEGY_ID,
    TEMPLATES,
    MaxWeightRule,
    PersonaProfile,
    TargetAllocationRule,
    profile_from_template,
)
from alt_agi.contracts.registry import OPERATIONAL_TYPED_OUTPUTS
from alt_agi.services.profiles import ORB_GATE_ONLY, is_orb_gate
from alt_agi.services.value_analytics import intelligence_gate_value, lever_registry
from alt_agi.storage.duckdb_database import DuckDatabase, set_duck

ROOT = Path(__file__).resolve().parents[2]


def test_orb_profile_matches_the_live_skill_and_lever_catalogs():
    # office skills (@chief, spec 0009) and Strategy Lab skills (spec 0017: about a lab idea, never a strategy
    # profile; harness_runs skips their profile check) are never on the ALT-ORB-01 profile
    from alt_agi.agent_tier.lab_runs import LAB_SKILLS

    assert set(ORB_PROFILE.skill_ids) == set(AGENT_SKILLS) - PROFILE_SKILLS - office_skills() - LAB_SKILLS
    assert PROFILE_SKILLS.isdisjoint(ORB_PROFILE.skill_ids) and set(ADVISE_SKILLS) == PROFILE_SKILLS
    assert list(ORB_PROFILE.lever_ids) == [lever["lever_id"] for lever in LEVER_CATALOG]
    assert set(ORB_PROFILE.evidence_types) <= set(OPERATIONAL_TYPED_OUTPUTS)
    assert ORB_PROFILE.decision_right == "gate" and ORB_PROFILE.builtin and ORB_PROFILE.rules == ()
    assert BUILTIN_PROFILES == (ORB_PROFILE,)   # no fake builtin personas


def test_orb_pipeline_and_reports_never_read_profiles():
    """The ORB worker's inputs, freshness clock and lever / gate math never branch on a profile."""
    roots = [
        ROOT / "alt_agi" / "pipeline",
        ROOT / "alt_agi" / "analytics" / "lever_value.py",
        ROOT / "alt_agi" / "analytics" / "intel_gate_value.py",
        ROOT / "alt_agi" / "ops" / "freshness.py",
    ]
    offenders = [
        str(path.relative_to(ROOT))
        for root in roots
        for path in ([root] if root.is_file() else root.rglob("*.py"))
        if "contracts.profile" in path.read_text(encoding="utf-8") or "services.profiles" in path.read_text(encoding="utf-8")
    ]
    assert offenders == []


def test_rules_are_validated_and_each_kind_appears_once():
    with pytest.raises(ValidationError, match="more than 100"):
        TargetAllocationRule(targets={"VTI": Decimal(70), "BND": Decimal(40)})
    with pytest.raises(ValidationError, match="percent"):
        MaxWeightRule(max_pct=Decimal(0))
    with pytest.raises(ValidationError, match="once"):
        profile_from_template(
            "ME-1", "swing_trader", (MaxWeightRule(max_pct=Decimal(10)), MaxWeightRule(max_pct=Decimal(20)))
        )
    # a rule from JSON goes through the discriminator
    p = PersonaProfile.model_validate({
        "strategy_id": "ME-1", "persona": "x", "template": "income_investor", "category": "investor",
        "horizon": "long_term", "rules": [{"kind": "min_income", "annual_amount": "1200"}],
    })  # fmt: skip
    assert p.rule("min_income").annual_amount == Decimal(1200)  # type: ignore[union-attr]


def test_only_the_builtin_may_gate():
    with pytest.raises(ValidationError, match="only the builtin"):
        PersonaProfile(
            strategy_id="X", persona="x", template="day_trader", category="trader", horizon="intraday",
            decision_right="gate",
        )  # fmt: skip


def test_every_template_builds_a_valid_advisory_profile():
    for name, template in TEMPLATES.items():
        profile = profile_from_template(f"T-{name}", name, template.example_rules)
        assert profile.decision_right == "advise" and profile.skill_ids == ADVISE_SKILLS
        assert profile.persona == template.persona and not profile.builtin


@pytest.fixture
async def db():
    database = DuckDatabase(":memory:")
    await asyncio.get_event_loop().run_in_executor(None, database.connect)
    set_duck(database)
    yield database
    database.close()


async def test_only_alt_orb_01_is_the_opening_range_gate(db):
    assert await is_orb_gate(db, ORB_STRATEGY_ID) is True
    for other in ("ALT-SWING-01", "ME-1", "", None):
        assert await is_orb_gate(db, other) is False


async def test_lever_and_gate_reports_do_not_score_another_strategy(db):
    foreign_levers = await lever_registry(db, environment="paper", strategy_id="ME-1")
    assert foreign_levers["levers"] == [] and foreign_levers["missing"] == [ORB_GATE_ONLY]
    orb_levers = await lever_registry(db, environment="paper", strategy_id=ORB_STRATEGY_ID)
    assert [row["lever_id"] for row in orb_levers["levers"]] == list(ORB_PROFILE.lever_ids)
    assert orb_levers["caveats"] == CAVEATS
    foreign_gate = await intelligence_gate_value(db, environment="paper", strategy_id="ME-1")
    assert foreign_gate["verdict"]["reason"] == ORB_GATE_ONLY
    orb_gate = await intelligence_gate_value(db, environment="paper", strategy_id=ORB_STRATEGY_ID)
    assert orb_gate["verdict"]["reason"] != ORB_GATE_ONLY
