"""The single principal → role registry.

Every role a principal can hold comes from one comma-list setting (auth group). The
registry is rebuilt from the current settings on each call (it is a handful of string
splits), so runtime overrides take effect immediately and nothing caches a stale view.

    role                        setting                           kind
    deterministic-producer      DETERMINISTIC_PRODUCERS           trust (operational records)
    agent                       AGENT_PRINCIPALS                  restriction (advisory only)
    copilot                     COPILOT_PRINCIPALS                endpoint permission
    worker-alert                WORKER_ALERT_PRINCIPALS           endpoint permission
    trade-snapshot-producer     TRADE_SNAPSHOT_PRODUCERS          evidence trust
    candidate-snapshot-producer CANDIDATE_SNAPSHOT_PRODUCERS      evidence trust
    experiment-runner           EXPERIMENT_RUNNER_PRINCIPALS      confined role
    experiment-promoter         EXPERIMENT_PROMOTER_PRINCIPALS    confined role
    issue-filer                 ISSUE_FILER_PRINCIPALS            confined role
    monitoring                  MONITORING_PRINCIPALS             confined role
    run-reader                  RUN_READER_PRINCIPALS             confined role (read scope)
    holmesgpt                   HOLMESGPT_PRINCIPALS              confined role (read scope, ops facts)
    chief                       CHIEF_PRINCIPALS                  its own class: read-only, own office run
    chat-reader                 CHAT_READER_PRINCIPALS            its own class: read-only chat, never a run

Confined roles are dedicated identities limited to their own endpoints
(``api.auth.ROLE_ALLOWLISTS``). ``chief`` is not confined to a list — it reads everything — but
it never writes (``api.auth.enforce_read_only``) except its own office skill's advisory output
inside the office run it began (spec 0009). A ``chat-reader`` (spec 0011: @chief's and @product's
chat identities) is read-only the same way, with no office write and no run at all.
:meth:`RoleRegistry.problems` holds every startup role-conflict rule.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol

from alt_agi.config import Settings, settings
from alt_agi.config._types import csv_set

ANONYMOUS_TEST_PRINCIPAL = "anonymous-test"
LEGACY_TOKEN_PRINCIPAL = "legacy-api-token"


class Role(StrEnum):
    DETERMINISTIC_PRODUCER = "deterministic-producer"
    AGENT = "agent"
    COPILOT = "copilot"
    WORKER_ALERT = "worker-alert"
    TRADE_SNAPSHOT_PRODUCER = "trade-snapshot-producer"
    CANDIDATE_SNAPSHOT_PRODUCER = "candidate-snapshot-producer"
    EXPERIMENT_RUNNER = "experiment-runner"
    EXPERIMENT_PROMOTER = "experiment-promoter"
    ISSUE_FILER = "issue-filer"
    MONITORING = "monitoring"
    RUN_READER = "run-reader"
    HOLMESGPT = "holmesgpt"
    CHIEF = "chief"
    CHAT_READER = "chat-reader"


ROLE_SETTINGS: Mapping[Role, str] = {
    Role.DETERMINISTIC_PRODUCER: "DETERMINISTIC_PRODUCERS",
    Role.AGENT: "AGENT_PRINCIPALS",
    Role.COPILOT: "COPILOT_PRINCIPALS",
    Role.WORKER_ALERT: "WORKER_ALERT_PRINCIPALS",
    Role.TRADE_SNAPSHOT_PRODUCER: "TRADE_SNAPSHOT_PRODUCERS",
    Role.CANDIDATE_SNAPSHOT_PRODUCER: "CANDIDATE_SNAPSHOT_PRODUCERS",
    Role.EXPERIMENT_RUNNER: "EXPERIMENT_RUNNER_PRINCIPALS",
    Role.EXPERIMENT_PROMOTER: "EXPERIMENT_PROMOTER_PRINCIPALS",
    Role.ISSUE_FILER: "ISSUE_FILER_PRINCIPALS",
    Role.MONITORING: "MONITORING_PRINCIPALS",
    Role.RUN_READER: "RUN_READER_PRINCIPALS",
    Role.HOLMESGPT: "HOLMESGPT_PRINCIPALS",
    Role.CHIEF: "CHIEF_PRINCIPALS",
    Role.CHAT_READER: "CHAT_READER_PRINCIPALS",
}

# Dedicated identities confined to their role's endpoints (api.auth.ROLE_ALLOWLISTS keys).
CONFINED_ROLES: frozenset[Role] = frozenset(
    {
        Role.EXPERIMENT_RUNNER,
        Role.EXPERIMENT_PROMOTER,
        Role.ISSUE_FILER,
        Role.MONITORING,
        Role.RUN_READER,
        Role.HOLMESGPT,
    }
)
# Confined roles that only read: their tokens hold exactly the read scope (the others: write).
READ_ONLY_ROLES: frozenset[Role] = frozenset({Role.RUN_READER, Role.HOLMESGPT})

# Snapshot-producer roles whose list never grants the built-in test / legacy principals by
# itself: anonymous-test counts only when auth is off and legacy-api-token only when
# ALT_AGI_API_TOKEN is set, whatever the list says.
GATED_PRODUCER_ROLES: frozenset[Role] = frozenset({Role.TRADE_SNAPSHOT_PRODUCER, Role.CANDIDATE_SNAPSHOT_PRODUCER})


class TokenLike(Protocol):
    name: str
    scopes: Any


@dataclass(frozen=True)
class RoleRegistry:
    members: Mapping[Role, frozenset[str]]
    auth_required: bool
    legacy_token_set: bool

    def names(self, role: Role) -> frozenset[str]:
        """Principals configured for ``role`` (gated producer roles: see ``GATED_PRODUCER_ROLES``)."""
        names = self.members[role]
        if role not in GATED_PRODUCER_ROLES:
            return names
        names = names - {ANONYMOUS_TEST_PRINCIPAL, LEGACY_TOKEN_PRINCIPAL}
        if not self.auth_required:
            names |= {ANONYMOUS_TEST_PRINCIPAL}
        if self.legacy_token_set:
            names |= {LEGACY_TOKEN_PRINCIPAL}
        return names

    def has(self, name: str | None, role: Role) -> bool:
        return bool(name) and name in self.names(role)

    def roles_of(self, name: str | None) -> frozenset[Role]:
        if not name:
            return frozenset()
        return frozenset(role for role in Role if name in self.names(role))

    def confined_roles_of(self, name: str | None) -> frozenset[str]:
        """Confined roles held by ``name`` as allow-list keys (``"experiment-runner"``, …)."""
        return frozenset(role.value for role in self.roles_of(name) if role in CONFINED_ROLES)

    def confined_names(self) -> frozenset[str]:
        return frozenset().union(*(self.members[role] for role in CONFINED_ROLES))

    def problems(self, tokens: Iterable[TokenLike] = ()) -> list[str]:
        """Every startup role conflict (messages name the ALT_AGI_* settings, never secrets)."""
        m = self.members
        agents, deterministic = m[Role.AGENT], m[Role.DETERMINISTIC_PRODUCER]
        runner, promoter = m[Role.EXPERIMENT_RUNNER], m[Role.EXPERIMENT_PROMOTER]
        confined = self.confined_names()
        problems = [
            *_overlap(
                Role.EXPERIMENT_RUNNER, runner, agents | deterministic, "agent principals / deterministic producers"
            ),
            *_overlap(
                Role.EXPERIMENT_PROMOTER, promoter, agents | deterministic, "agent principals / deterministic producers"
            ),
        ]
        # Runner and promoter are separate duties: the runner produces the evidence a
        # promotion is judged on, so one identity must not hold both roles.
        clash = sorted(runner & promoter)
        if clash:
            problems.append(
                f"ALT_AGI_EXPERIMENT_RUNNER_PRINCIPALS and ALT_AGI_EXPERIMENT_PROMOTER_PRINCIPALS "
                f"overlap: {clash} (runner and promoter must be distinct principals)"
            )
        # The issue filer records escalated agent findings as GitHub issues: never an agent
        # principal (the agent must not confirm its own findings; the endpoint 403s it anyway).
        problems += _overlap(Role.ISSUE_FILER, m[Role.ISSUE_FILER], agents, "agent principals")
        # Monitoring (Alertmanager webhook + /metrics scrape): never an agent / deterministic producer.
        problems += _overlap(
            Role.MONITORING, m[Role.MONITORING], agents | deterministic, "agent principals / deterministic producers"
        )
        # Worker alert senders: not an agent (it must not forge worker alerts) nor a role
        # principal (role confinement would 403 every post).
        workers = m[Role.WORKER_ALERT]
        problems += _overlap(Role.WORKER_ALERT, workers, agents, "agent principals")
        clash = sorted(workers & confined)
        if clash:
            problems.append(f"ALT_AGI_WORKER_ALERT_PRINCIPALS {clash} are role principals (confined)")
        # Strategy Copilot requesters: human / UI identities only — an agent would spawn its
        # own runs, a role principal is confined away from the endpoint, a deterministic
        # producer is the pipeline.
        problems += _overlap(
            Role.COPILOT,
            m[Role.COPILOT],
            agents | deterministic | confined,
            "agent / role principals or deterministic producers",
        )
        clash = sorted(confined & m[Role.CANDIDATE_SNAPSHOT_PRODUCER])
        if clash:
            problems.append(f"role principal(s) {clash} are listed in ALT_AGI_CANDIDATE_SNAPSHOT_PRODUCERS")
        # Run readers (alt-infra's bridge): never an agent / deterministic producer.
        problems += _overlap(
            Role.RUN_READER, m[Role.RUN_READER], agents | deterministic, "agent principals / deterministic producers"
        )
        # Role tokens live in host env files: exactly the write scope (read-only roles: exactly read).
        readers = frozenset().union(*(m[role] for role in READ_ONLY_ROLES))
        bad_scopes = sorted(
            t.name
            for t in tokens
            if t.name in confined and set(t.scopes) != ({"read"} if t.name in readers else {"write"})
        )
        if bad_scopes:
            problems.append(
                f"role principal(s) {bad_scopes} must hold exactly their role's scope in ALT_AGI_API_TOKENS "
                "(write; read for ALT_AGI_RUN_READER_PRINCIPALS / ALT_AGI_HOLMESGPT_PRINCIPALS; never admin)"
            )
        return problems + self._office_problems(tokens)

    def _office_problems(self, tokens: Iterable[TokenLike]) -> list[str]:
        """The agent office's read principals (specs 0003, 0009): @chief is its own class — it reads
        everything and writes only its office skill's output inside its own office run; never an
        agent (it would take the main slot), a producer, a copilot / worker sender or a role
        principal; its token holds exactly ``read`` and exactly one account environment (plus
        optionally ``public``). HolmesGPT is a confined read-only role, never an agent or
        deterministic producer."""
        m = self.members
        chief = m[Role.CHIEF]
        writers = (
            m[Role.AGENT]
            | m[Role.DETERMINISTIC_PRODUCER]
            | m[Role.COPILOT]
            | m[Role.WORKER_ALERT]
            | m[Role.TRADE_SNAPSHOT_PRODUCER]
            | m[Role.CANDIDATE_SNAPSHOT_PRODUCER]
            | self.confined_names()
        )
        problems = _overlap(Role.CHIEF, chief, writers, "agent / role / copilot / worker principals or producers")
        problems += _overlap(
            Role.HOLMESGPT, m[Role.HOLMESGPT], m[Role.AGENT] | m[Role.DETERMINISTIC_PRODUCER],
            "agent principals / deterministic producers",
        )  # fmt: skip
        tokens = list(tokens)
        bad = sorted(t.name for t in tokens if t.name in chief and set(t.scopes) != {"read"})
        if bad:
            problems.append(f"ALT_AGI_CHIEF_PRINCIPALS {bad} must hold exactly the read scope in ALT_AGI_API_TOKENS")
        no_env = sorted(
            t.name
            for t in tokens
            if t.name in chief and chief_account_environment(getattr(t, "environments", None)) is None
        )
        if no_env:
            problems.append(
                f"ALT_AGI_CHIEF_PRINCIPALS {no_env} need an environments list in ALT_AGI_API_TOKENS holding exactly "
                'one account environment (paper or live), optionally plus public (e.g. ["paper", "public"]): '
                "the office run takes that environment"
            )
        return problems + self._chat_reader_problems(tokens, writers)

    def _chat_reader_problems(self, tokens: list[TokenLike], writers: frozenset[str]) -> list[str]:
        """Chat readers (spec 0011): @chief's / @product's read-only chat identities never hold a run
        and never write, so they are none of the classes that do (agent, chief, role, copilot, worker
        principals, producers); a token with exactly ``read`` and exactly one account environment
        (plus optionally ``public``), chief's rule. An OWNER_PRINCIPALS login is fine."""
        readers = self.members[Role.CHAT_READER]
        problems = _overlap(
            Role.CHAT_READER, readers, writers | self.members[Role.CHIEF],
            "agent / chief / role / copilot / worker principals or producers",
        )  # fmt: skip
        bad = sorted(t.name for t in tokens if t.name in readers and set(t.scopes) != {"read"})
        if bad:
            problems.append(
                f"ALT_AGI_CHAT_READER_PRINCIPALS {bad} must hold exactly the read scope in ALT_AGI_API_TOKENS"
            )
        no_env = sorted(
            t.name
            for t in tokens
            if t.name in readers and chief_account_environment(getattr(t, "environments", None)) is None
        )
        if no_env:
            problems.append(
                f"ALT_AGI_CHAT_READER_PRINCIPALS {no_env} need an environments list in ALT_AGI_API_TOKENS holding "
                'exactly one account environment (paper or live), optionally plus public (e.g. ["paper", "public"])'
            )
        return problems


ACCOUNT_ENVIRONMENTS = frozenset({"paper", "live"})


def chief_account_environment(environments: Iterable[str] | None) -> str | None:
    """The one account environment a chief token's ``environments`` holds (``paper`` or ``live``,
    optionally plus ``public``), else None — no list, no account environment, two of them or any
    other name. An office run takes it, so no live-derived number reaches a paper record."""
    if environments is None:
        return None
    envs = frozenset(environments)
    account = envs & ACCOUNT_ENVIRONMENTS
    if len(account) != 1 or envs - ACCOUNT_ENVIRONMENTS - {"public"}:
        return None
    return next(iter(account))


def _overlap(role: Role, names: frozenset[str], others: frozenset[str], what: str) -> list[str]:
    clash = sorted(names & others)
    return [f"ALT_AGI_{ROLE_SETTINGS[role]} {clash} overlap {what}"] if clash else []


def role_registry(s: Settings | None = None) -> RoleRegistry:
    """The registry for the current settings (``s`` defaults to the process settings)."""
    s = s if s is not None else settings
    return RoleRegistry(
        members={role: csv_set(getattr(s, setting)) for role, setting in ROLE_SETTINGS.items()},
        auth_required=s.require_auth,
        legacy_token_set=bool(s.API_TOKEN.get_secret_value()),
    )
