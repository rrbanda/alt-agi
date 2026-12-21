"""Auth group: API tokens (secrets) and the principal lists the role registry reads.

Every ``*_PRINCIPALS`` / ``*_PRODUCERS`` setting is a comma list of principal names from
``ALT_AGI_API_TOKENS``; :mod:`alt_agi.config.roles` maps them to roles.
"""

from __future__ import annotations

from pydantic import BaseModel, SecretStr

from alt_agi.config._types import CsvNames, csv_set


class AuthSettings(BaseModel):
    # Legacy single shared token — full (admin) access. Deprecated: use API_TOKENS.
    API_TOKEN: SecretStr = SecretStr("")
    # Scoped tokens (JSON list). Each entry: {"name": str, "scopes": ["read"|"write"|"admin"],
    # and exactly one of "token" (plaintext) or "token_sha256" (hex digest, preferred)}.
    # Scopes are hierarchical: admin ⊇ write ⊇ read.
    API_TOKENS: SecretStr = SecretStr("")
    # Token the in-process pipeline uses to call this API (needs write). Falls back to API_TOKEN.
    PIPELINE_API_TOKEN: SecretStr = SecretStr("")

    # Principal names (from ALT_AGI_API_TOKENS) allowed to publish model_id="deterministic".
    # Consumers treat deterministic records as the decision of record, so the claim must
    # be tied to the pipeline's identity rather than asserted by any writer.
    DETERMINISTIC_PRODUCERS: CsvNames = "pipeline,legacy-api-token,anonymous-test"
    # Principals (from ALT_AGI_API_TOKENS) that are LLM agents. Their writes must carry the
    # producer_run_id of an active alt-agi agent run and are limited to advisory typed outputs.
    AGENT_PRINCIPALS: CsvNames = "hermes,hermes-public,hermes-chat"
    # Strategy Copilot requesters (plus admin-scoped principals); agent, role and
    # deterministic principals never.
    COPILOT_PRINCIPALS: CsvNames = "alt-ui"
    # Principals (write scope) allowed to read escalations and record filed issues / their
    # state. Admin is always allowed; agent principals never.
    ISSUE_FILER_PRINCIPALS: CsvNames = "issue-filer"
    # Experiment loop: the alt-backend backtest runner (publish catalog, claim, post results)
    # and the host-side promoter (records the alt-backend PR and its merge/close). Neither
    # may be an agent principal or a deterministic producer.
    EXPERIMENT_RUNNER_PRINCIPALS: CsvNames = "experiment-runner"
    EXPERIMENT_PROMOTER_PRINCIPALS: CsvNames = "experiment-promoter"
    # Ops alerts. MONITORING_PRINCIPALS: role principals (Alertmanager / Prometheus) confined
    # to POST /v1/ops/alerts/webhook and GET /metrics; exactly the write scope.
    # WORKER_ALERT_PRINCIPALS: the only principals that may POST /v1/ops/alerts/worker.
    MONITORING_PRINCIPALS: CsvNames = "monitoring"
    # RUN_READER_PRINCIPALS: role principals (alt-infra's Mattermost bridge) confined to reading the
    # agent run ledger and the records a run produced (GET /v1/agent/runs[/{id}],
    # GET /v1/intelligence/{id}); exactly the READ scope. They post job summaries and chat-action
    # approval outcomes into Mattermost; token ``environments`` still apply.
    RUN_READER_PRINCIPALS: CsvNames = "altinfra-bridge"
    # CHIEF_PRINCIPALS: the agent office's @chief (specs 0003, 0009) — its own class, READ-ONLY across
    # alt-agi: every GET and the pure POST /v1/analytics/{market,ranking,portfolio,execution,performance};
    # any other request → 403 READ_ONLY_PRINCIPAL whatever its scopes, except POST /v1/intelligence of its
    # office skill's advisory output while it holds the active office run (begin_run of a chief skill:
    # alt-agi's office slot, bound to the chief that began it). Exactly the read scope, and an
    # `environments` list with exactly one account environment (paper or live, optionally plus public)
    # that its office runs take; never an agent, role, copilot or worker principal or a producer
    # (startup refuses in production). Its reads enter only its own office run's evidence ledger.
    CHIEF_PRINCIPALS: CsvNames = "chief"
    # CHAT_READER_PRINCIPALS: the read-only chat identities of office roles that chat but never write
    # from chat (spec 0011: @chief's and @product's Mattermost chat) — their own class, READ-ONLY across
    # alt-agi like chief (every GET and the pure analytics POSTs; anything else → 403 READ_ONLY_PRINCIPAL),
    # but never an office write and never a run: their MCP reads are recorded in no evidence ledger and
    # they cannot begin, end or write in any run. Exactly the read scope and an `environments` list with
    # exactly one account environment (paper or live, optionally plus public); never an agent, chief,
    # role, copilot or worker principal or a producer (startup refuses in production). One may be an
    # OWNER_PRINCIPALS login (chief-chat then reads the owner's pots). Production /mcp admits them.
    CHAT_READER_PRINCIPALS: CsvNames = "chief-chat,product-chat"
    # HOLMESGPT_PRINCIPALS: alt-infra's HolmesGPT (@sre) — a role principal (read scope) confined to
    # ops facts: GET /v1/session/today, /v1/ops/freshness, /v1/ops/alerts, /v1/pipeline/status,
    # /v1/agent/status and GET /v1/briefing?role=sre (kill switch, positions at risk). Over /mcp (admitted
    # in production, spec 0009) only the get_ops_status and get_briefing (role sre) tools; it never runs.
    HOLMESGPT_PRINCIPALS: CsvNames = "holmesgpt"
    WORKER_ALERT_PRINCIPALS: CsvNames = "orb-worker"
    # Principals whose CANDIDATES snapshots the pipeline ranks (snapshots.produced_by).
    # In production CANDIDATES arrive only through alt-agi's own backend import (in-process,
    # stamped with the pipeline principal's name) or the admin POST /v1/import/backend; the
    # pipeline principal and admin principals are always accepted. Snapshots from anyone
    # else (e.g. a leaked write token) are never ranked. Rows written before the
    # produced_by column existed (NULL) are accepted as legacy. As for
    # TRADE_SNAPSHOT_PRODUCERS, anonymous-test counts only when auth is off (test/fixture)
    # and legacy-api-token only when API_TOKEN is set, whether listed or not
    # (alt_agi.config.roles.GATED_PRODUCER_ROLES).
    CANDIDATE_SNAPSHOT_PRODUCERS: CsvNames = "pipeline"
    # Principals that may write the account evidence the lever / intelligence-gate value
    # checks and the debrief import count: TRADE_OUTCOME, DECISION, SIGNALS (and the
    # post-close EXECUTIONS / PERFORMANCE dedupe). alt-backend's orb_eod publishes
    # TRADE_OUTCOME as orb-worker; DECISION / SIGNALS / EXECUTIONS / PERFORMANCE arrive via
    # alt-agi's backend import (pipeline principal). The pipeline principal and admin
    # principals are always accepted; role and agent principals never. These snapshot
    # types must be PAPER_ACTUAL / LIVE_ACTUAL. SKIP_REPLAY snapshots are accepted only
    # from EXPERIMENT_RUNNER_PRINCIPALS (POST /v1/analytics/levers/skip-replays).
    # anonymous-test is added only when auth is off (test/fixture) and legacy-api-token
    # only when API_TOKEN is set (alt_agi.config.roles).
    TRADE_SNAPSHOT_PRODUCERS: CsvNames = "orb-worker"

    # The install's owner: one person runs their own Altoguarda (their Mac, their accounts). When
    # OWNER_PERSON_ID is set, alt-agi keeps that person's record in step with these settings at
    # every start (services/persons.ensure_owner): OWNER_PRINCIPALS are the logins that act for
    # them (their UI login, the Mattermost chat principal), OWNER_STRATEGIES the autonomous
    # strategies their alt-backend runs for them (e.g. ALT-ORB-01 on their Alpaca paper account).
    # Empty = persons are written by an admin (PUT /v1/persons/{id}).
    OWNER_PERSON_ID: str = ""
    OWNER_DISPLAY_NAME: str = ""
    OWNER_PRINCIPALS: CsvNames = "alt-ui,hermes-chat"
    OWNER_STRATEGIES: CsvNames = ""
    OWNER_MATTERMOST_USER_IDS: CsvNames = ""

    @property
    def pipeline_token(self) -> str:
        """Plain pipeline token: PIPELINE_API_TOKEN, falling back to API_TOKEN."""
        return self.PIPELINE_API_TOKEN.get_secret_value() or self.API_TOKEN.get_secret_value()

    # Back-compat views; new code asks alt_agi.config.roles.role_registry().
    @property
    def issue_filer_principals(self) -> frozenset[str]:
        return csv_set(self.ISSUE_FILER_PRINCIPALS)

    @property
    def monitoring_principals(self) -> frozenset[str]:
        return csv_set(self.MONITORING_PRINCIPALS)

    @property
    def run_reader_principals(self) -> frozenset[str]:
        return csv_set(self.RUN_READER_PRINCIPALS)

    @property
    def worker_alert_principals(self) -> frozenset[str]:
        return csv_set(self.WORKER_ALERT_PRINCIPALS)

    @property
    def copilot_principals(self) -> frozenset[str]:
        return csv_set(self.COPILOT_PRINCIPALS)

    @property
    def owner_principals(self) -> frozenset[str]:
        return csv_set(self.OWNER_PRINCIPALS)
