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
    assert reg.confined_names() == {
        "experiment-runner", "experiment-promoter", "issue-filer", "monitoring", "altinfra-bridge", "holmesgpt"
    }
    assert reg.confined_roles_of("altinfra-bridge") == {"run-reader"}
    assert reg.confined_roles_of("holmesgpt") == {"holmesgpt"}
    assert reg.roles_of("chief") == {Role.CHIEF} and reg.confined_roles_of("chief") == frozenset()
    readers = ("altinfra-bridge", "holmesgpt", "chief")
    tokens = [SimpleNamespace(name=n, scopes=frozenset({"read" if n in readers else "write"}),
                              environments=frozenset({"paper", "public"}) if n == "chief" else None)
              for n in (*reg.confined_names(), "chief")]
    assert reg.problems(tokens) == []


def test_chief_is_its_own_class():
    """@chief (spec 0009): never an agent, role, copilot or worker principal or a producer; its token
    holds exactly read (never admin) and exactly one account environment, optionally plus public."""
    from alt_agi.config.roles import chief_account_environment

    def token(scopes=("read",), environments=("paper",)):
        envs = None if environments is None else frozenset(environments)
        return SimpleNamespace(name="chief", scopes=frozenset(scopes), environments=envs)

    reg = _reg(**PROD)
    assert reg.problems([token()]) == [] and reg.problems([token(environments=("live", "public"))]) == []
    for scopes in (("write",), ("admin",), ("read", "write")):
        assert any("must hold exactly the read scope" in p for p in reg.problems([token(scopes=scopes)])), scopes
    for envs in (None, ("public",), ("paper", "live"), ("paper", "staging")):
        assert any("need an environments list" in p for p in reg.problems([token(environments=envs)])), envs
    assert chief_account_environment(["paper", "public"]) == "paper"
    assert chief_account_environment(["live"]) == "live"
    assert chief_account_environment(None) is None and chief_account_environment(["paper", "live"]) is None
    for setting in ("AGENT_PRINCIPALS", "DETERMINISTIC_PRODUCERS", "COPILOT_PRINCIPALS", "WORKER_ALERT_PRINCIPALS",
                    "TRADE_SNAPSHOT_PRODUCERS", "CANDIDATE_SNAPSHOT_PRODUCERS", "MONITORING_PRINCIPALS",
                    "RUN_READER_PRINCIPALS", "HOLMESGPT_PRINCIPALS"):  # fmt: skip
        clashing = _reg(**{**PROD, setting: f"{getattr(Settings(_env_file=None), setting)},chief"})
        assert any("ALT_AGI_CHIEF_PRINCIPALS ['chief'] overlap" in p for p in clashing.problems([token()])), setting


def test_chat_readers_are_their_own_class(monkeypatch):
    """Spec 0011: a chat reader (@chief's / @product's read-only chat) is never an agent, chief, confined role,
    copilot or worker principal or a producer; its token holds exactly read and exactly one account
    environment (optionally plus public). An OWNER_PRINCIPALS login is fine; the defaults are clean."""
    from alt_agi.config import settings
    from alt_agi.services.persons import owner_config_problems

    def token(name="chief-chat", scopes=("read",), environments=("paper", "public")):
        envs = None if environments is None else frozenset(environments)
        return SimpleNamespace(name=name, scopes=frozenset(scopes), environments=envs)

    defaults = Settings(_env_file=None)
    assert defaults.CHAT_READER_PRINCIPALS == "chief-chat,product-chat"
    assert role_registry(defaults).problems() == []
    reg = _reg(**PROD)
    assert reg.roles_of("chief-chat") == {Role.CHAT_READER} == reg.roles_of("product-chat")
    assert reg.confined_roles_of("chief-chat") == frozenset() and Role.CHAT_READER not in CONFINED_ROLES
    assert reg.problems([token(), token("product-chat", environments=("live",))]) == []
    for scopes in (("write",), ("admin",), ("read", "write")):
        problems = reg.problems([token(scopes=scopes)])
        assert any("ALT_AGI_CHAT_READER_PRINCIPALS ['chief-chat'] must hold exactly the read scope" in p
                   for p in problems), scopes  # fmt: skip
    for envs in (None, ("public",), ("paper", "live"), ("paper", "live", "public"), ("paper", "staging")):
        problems = reg.problems([token(environments=envs)])
        assert any("ALT_AGI_CHAT_READER_PRINCIPALS ['chief-chat'] need an environments list" in p
                   for p in problems), envs  # fmt: skip
    for setting in ("AGENT_PRINCIPALS", "CHIEF_PRINCIPALS", "DETERMINISTIC_PRODUCERS", "COPILOT_PRINCIPALS",
                    "WORKER_ALERT_PRINCIPALS", "TRADE_SNAPSHOT_PRODUCERS", "CANDIDATE_SNAPSHOT_PRODUCERS",
                    "EXPERIMENT_RUNNER_PRINCIPALS", "EXPERIMENT_PROMOTER_PRINCIPALS", "ISSUE_FILER_PRINCIPALS",
                    "MONITORING_PRINCIPALS", "RUN_READER_PRINCIPALS", "HOLMESGPT_PRINCIPALS"):  # fmt: skip
        clashing = _reg(**{**PROD, setting: f"{getattr(Settings(_env_file=None), setting)},chief-chat"})
        needle = "ALT_AGI_CHAT_READER_PRINCIPALS ['chief-chat'] overlap"
        assert any(needle in p for p in clashing.problems([token()])), setting
    # the agent principals hermes / hermes-public / hermes-chat are never chat readers
    for name in ("hermes", "hermes-public", "hermes-chat"):
        clashing = _reg(CHAT_READER_PRINCIPALS=f"chief-chat,{name}")
        assert any(f"ALT_AGI_CHAT_READER_PRINCIPALS ['{name}'] overlap" in p for p in clashing.problems()), name
    # a chat reader may act for the install owner
    monkeypatch.setattr(settings, "OWNER_PERSON_ID", "owner-1")
    monkeypatch.setattr(settings, "OWNER_DISPLAY_NAME", "Owner")
    monkeypatch.setattr(settings, "OWNER_PRINCIPALS", "alt-ui,hermes-chat,chief-chat")
    assert owner_config_problems() == []
    owner_reg = _reg(**PROD, OWNER_PERSON_ID="owner-1", OWNER_PRINCIPALS="alt-ui,hermes-chat,chief-chat")
    assert owner_reg.problems([token()]) == []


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
        "role principal(s) ['shared'] must hold exactly their role's scope",
    ):
        assert needle in joined, needle


def test_registry_follows_runtime_overrides(monkeypatch):
    from alt_agi.config import settings
    from alt_agi.services.principals import principal_roles

    monkeypatch.setattr(settings, "MONITORING_PRINCIPALS", "prom")
    assert principal_roles("prom") == {"monitoring"}
    assert principal_roles("monitoring") == frozenset()


def test_candidate_snapshot_producers_mirror_trade_gating():
    """Default is "pipeline"; anonymous-test only with auth off, legacy-api-token only with API_TOKEN."""
    assert Settings(_env_file=None).CANDIDATE_SNAPSHOT_PRODUCERS == "pipeline"
    listed = "pipeline,anonymous-test,legacy-api-token"
    prod = _reg(ENVIRONMENT="production", CANDIDATE_SNAPSHOT_PRODUCERS=listed)
    assert prod.names(Role.CANDIDATE_SNAPSHOT_PRODUCER) == {"pipeline"}
    legacy = _reg(ENVIRONMENT="production", API_TOKEN="legacy-0123456789abcdef")
    assert legacy.names(Role.CANDIDATE_SNAPSHOT_PRODUCER) == {"pipeline", "legacy-api-token"}
    assert _reg(ENVIRONMENT="test").names(Role.CANDIDATE_SNAPSHOT_PRODUCER) == {"pipeline", "anonymous-test"}


def test_production_pipeline_still_ranks_its_imported_candidates(monkeypatch):
    """Production principals (kube-secrets.yml.j2): the pipeline's own import and the admin
    operator stay trusted; the legacy / test principals no longer are."""
    import hashlib
    import json

    from alt_agi.config import settings
    from alt_agi.services.provenance import candidate_snapshot_producers

    def entry(name, scopes, tok):
        return {"name": name, "token_sha256": hashlib.sha256(tok.encode()).hexdigest(), "scopes": scopes}

    tokens = [
        entry("pipeline", ["write"], "pipeline-token-0123456789abcdef"),
        entry("orb-worker", ["write"], "orb-worker-token-0123456789abcd"),
        entry("hermes", ["write"], "hermes-token-0123456789abcdef00"),
        entry("operator", ["admin"], "operator-token-0123456789abcdef"),
        entry("experiment-runner", ["write"], "runner-token-0123456789abcdef0"),
    ]
    for k, v in PROD.items():
        monkeypatch.setattr(settings, k, v)
    monkeypatch.setattr(settings, "API_TOKENS", json.dumps(tokens))
    monkeypatch.setattr(settings, "API_TOKEN", "")
    monkeypatch.setattr(settings, "PIPELINE_API_TOKEN", "pipeline-token-0123456789abcdef")
    monkeypatch.setattr(settings, "CANDIDATE_SNAPSHOT_PRODUCERS", "pipeline")
    assert candidate_snapshot_producers() == {"pipeline", "operator"}
