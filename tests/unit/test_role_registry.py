"""The single principal → role registry (alt_agi.config.roles)."""

from __future__ import annotations

from types import SimpleNamespace

from alt_agi.config import Settings
from alt_agi.config.roles import CONFINED_ROLES, ROLE_SETTINGS, Role, role_registry

# Production role lists (alt-backend kube/agi-configmap.yaml + kube-secrets.yml.j2).
PROD = dict(
    ENVIRONMENT="production",
    DETERMINISTIC_PRODUCERS="pipeline",
    AGENT_PRINCIPALS="hermes",
    ISSUE_FILER_PRINCIPALS="issue-filer",
    EXPERIMENT_RUNNER_PRINCIPALS="experiment-runner",
    EXPERIMENT_PROMOTER_PRINCIPALS="experiment-promoter",
    WORKER_ALERT_PRINCIPALS="orb-worker,db-maintenance",
)


def _reg(**kw):
    return role_registry(Settings(_env_file=None, **kw))


def test_every_role_has_a_setting_and_confined_roles_match_the_allowlists():
    from alt_agi.api.auth import ROLE_ALLOWLISTS

    assert set(ROLE_SETTINGS) == set(Role)
    assert {r.value for r in CONFINED_ROLES} == set(ROLE_ALLOWLISTS)


def test_production_principals_hold_the_expected_roles():
    reg = _reg(**PROD)
    assert reg.roles_of("pipeline") == {Role.DETERMINISTIC_PRODUCER, Role.CANDIDATE_SNAPSHOT_PRODUCER}
    assert reg.roles_of("hermes") == {Role.AGENT}
    assert reg.roles_of("orb-worker") == {Role.WORKER_ALERT, Role.TRADE_SNAPSHOT_PRODUCER}
    assert reg.roles_of("db-maintenance") == {Role.WORKER_ALERT}
    assert reg.roles_of("alt-ui") == {Role.COPILOT}
    assert reg.roles_of("operator") == frozenset()
    assert reg.confined_roles_of("experiment-runner") == {"experiment-runner"}
    assert reg.confined_roles_of("monitoring") == {"monitoring"}
    assert reg.confined_names() == {"experiment-runner", "experiment-promoter", "issue-filer", "monitoring"}
    tokens = [SimpleNamespace(name=n, scopes=frozenset({"write"})) for n in reg.confined_names()]
    assert reg.problems(tokens) == []


def test_trade_snapshot_producers_gate_test_and_legacy_principals():
    listed = "orb-worker,anonymous-test,legacy-api-token"
    prod = _reg(ENVIRONMENT="production", TRADE_SNAPSHOT_PRODUCERS=listed)
    assert prod.names(Role.TRADE_SNAPSHOT_PRODUCER) == {"orb-worker"}
    with_legacy = _reg(ENVIRONMENT="production", TRADE_SNAPSHOT_PRODUCERS=listed, API_TOKEN="legacy-0123456789abcdef")
    assert with_legacy.names(Role.TRADE_SNAPSHOT_PRODUCER) == {"orb-worker", "legacy-api-token"}
    test = _reg(ENVIRONMENT="test", TRADE_SNAPSHOT_PRODUCERS="orb-worker")
    assert test.names(Role.TRADE_SNAPSHOT_PRODUCER) == {"orb-worker", "anonymous-test"}


def test_problems_report_every_conflict():
    reg = _reg(
        AGENT_PRINCIPALS="hermes",
        DETERMINISTIC_PRODUCERS="pipeline",
        EXPERIMENT_RUNNER_PRINCIPALS="hermes,shared",
        EXPERIMENT_PROMOTER_PRINCIPALS="shared",
        ISSUE_FILER_PRINCIPALS="hermes",
        MONITORING_PRINCIPALS="pipeline",
        WORKER_ALERT_PRINCIPALS="hermes,shared",
        COPILOT_PRINCIPALS="pipeline",
        CANDIDATE_SNAPSHOT_PRODUCERS="pipeline,shared",
    )
    problems = reg.problems([SimpleNamespace(name="shared", scopes=frozenset({"admin"}))])
    joined = "\n".join(problems)
    for needle in (
        "ALT_AGI_EXPERIMENT_RUNNER_PRINCIPALS ['hermes'] overlap agent principals / deterministic producers",
        "overlap: ['shared'] (runner and promoter must be distinct principals)",
        "ALT_AGI_ISSUE_FILER_PRINCIPALS ['hermes'] overlap agent principals",
        "ALT_AGI_MONITORING_PRINCIPALS ['pipeline'] overlap agent principals / deterministic producers",
        "ALT_AGI_WORKER_ALERT_PRINCIPALS ['hermes'] overlap agent principals",
        "ALT_AGI_WORKER_ALERT_PRINCIPALS ['hermes', 'shared'] are role principals (confined)",
        "ALT_AGI_COPILOT_PRINCIPALS ['pipeline'] overlap agent / role principals or deterministic producers",
        "role principal(s) ['pipeline', 'shared'] are listed in ALT_AGI_CANDIDATE_SNAPSHOT_PRODUCERS",
        "role principal(s) ['shared'] must hold exactly the write scope",
    ):
        assert needle in joined, needle


def test_registry_follows_runtime_overrides(monkeypatch):
    from alt_agi.config import settings
    from alt_agi.services.principals import principal_roles

    monkeypatch.setattr(settings, "MONITORING_PRINCIPALS", "prom")
    assert principal_roles("prom") == {"monitoring"}
    assert principal_roles("monitoring") == frozenset()
