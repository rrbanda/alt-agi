"""Agent group: the advisory agent tier, its MCP interface, evidence ledger, findings
escalation, value verdict and the Strategy Copilot.

The agent (reference: Hermes API server) runs the post-session debrief and on-demand
research/analysis skills — OFF the order path. It reaches alt-agi only through the typed
tools of the in-process MCP server (/mcp), authenticated with its own write-scoped
principal. Agent output is advisory: it never supersedes or replaces deterministic
operational records. See contracts/agent-harness-api.yaml.
"""

from __future__ import annotations

from pydantic import AliasChoices, BaseModel, Field, SecretStr, field_validator

from alt_agi.config._types import CsvNames, HHMMRange, OptionalDate, OptionalUrl


class AgentSettings(BaseModel):
    # OWNER MANDATE: the agent tier is ON in every deployment (advisory, off the order
    # path). Unset (default) → required when ENVIRONMENT=production: startup refuses to
    # run without AGENT_URL, AGENT_API_KEY, MCP and a write-scoped agent principal.
    # Non-production only warns. See ``agent_required``.
    AGENT_REQUIRED: bool | None = None
    AGENT_URL: OptionalUrl = ""  # ALT_AGI_AGENT_URL — agent gateway base URL (enables the tier)
    # ALT_AGI_AGENT_API_KEY — bearer for the gateway (Hermes API_SERVER_KEY)
    AGENT_API_KEY: SecretStr = SecretStr("")
    # Provider model the gateway should use for runs. Empty (default) = the agent
    # profile's own configured model; Hermes does NOT treat this as an alias.
    AGENT_MODEL: str = ""
    AGENT_RUNS_PATH: str = "/v1/runs"  # async runs path (POST runs, GET runs/{id}/events)
    # total wall-clock budget per run; on expiry the run is stopped
    AGENT_RUN_TIMEOUT_SECONDS: float = Field(default=900.0, gt=0)
    # Post-close schedule: comma list of ``skill@HH:MM`` (US/Eastern). Each entry runs once
    # per NYSE trading day at/after its time, sequentially (one active run), deduped via
    # agent_runs. Times must be at or after the 16:00 ET close (off the order path).
    # Empty = no scheduled runs (refused in production while the tier is required).
    # Validated by agent_tier.service.parse_schedule (a startup problem, not a load error,
    # so a non-production deployment with a bad schedule still starts and warns).
    AGENT_SCHEDULE: str = (
        "session-debrief@16:15,regime-review@16:20,catalyst-review@16:25,"
        "pipeline-audit@16:30,strategy-optimization@16:40"
    )
    # Scope passed to scheduled runs (old names ALT_AGI_AGENT_DEBRIEF_* still accepted).
    AGENT_SCHEDULE_STRATEGY_ID: str = Field(
        default="ALT-ORB-01",
        validation_alias=AliasChoices("ALT_AGI_AGENT_SCHEDULE_STRATEGY_ID", "ALT_AGI_AGENT_DEBRIEF_STRATEGY_ID"),
    )
    AGENT_SCHEDULE_ENVIRONMENT: str = Field(
        default="paper",
        validation_alias=AliasChoices("ALT_AGI_AGENT_SCHEDULE_ENVIRONMENT", "ALT_AGI_AGENT_DEBRIEF_ENVIRONMENT"),
    )
    AGENT_POLL_INTERVAL_SECONDS: int = Field(default=60, ge=1)
    # No token budget (owner decision: cost is not a concern). Token usage is always
    # measured and reported (agent_runs, /v1/agent/value, metrics). The retired
    # ALT_AGI_AGENT_DAILY_TOKEN_BUDGET / ALT_AGI_AGENT_MAX_TOKENS_PER_RUN env vars are
    # ignored (startup logs a note when set) — see config.retired.RETIRED_ENV_VARS.
    # Gateway reachability probe (GET {AGENT_URL}/v1/models with the key) — cached so
    # /v1/agent/status and the metrics loop never hammer the gateway. alt-agi's own
    # liveness (/health) never depends on it.
    AGENT_GATEWAY_PROBE_TTL_SECONDS: int = 60
    AGENT_GATEWAY_PROBE_TIMEOUT_SECONDS: float = Field(default=5.0, gt=0)
    # Evidence ledger bounds (agent_evidence, per run). Past any cap a read is still
    # returned to the agent but recorded digest-only (payload_kept=false): it can be
    # cited, not referenced by path.
    EVIDENCE_MAX_PAYLOAD_BYTES: int = Field(default=262_144, ge=0)  # kept payload per entry (256 KB)
    EVIDENCE_MAX_ENTRIES_PER_RUN: int = Field(default=2_000, ge=0)  # entries per run that keep their payload
    EVIDENCE_MAX_RUN_PAYLOAD_BYTES: int = Field(default=10_000_000, ge=0)  # total kept payload per run (10 MB)
    # Automatic escalation of agent findings (no human in the loop). A PIPELINE_AUDIT
    # defect of one of these severities from a verified run becomes eligible for a GitHub
    # issue (GET /v1/agent/findings/escalations). Empty disables escalation. alt-agi holds
    # no GitHub token: the host-side issue filer alt_agi/ops/issue_filer.py (gh CLI) files the issue
    # and posts it back as an ISSUE_FILER principal.
    AGENT_AUTO_ESCALATE_SEVERITIES: CsvNames = "blocker,high"
    # Finding environments that may be filed (the tracker may be a PUBLIC repo): default
    # only findings about public records; add paper/live only for a private tracker.
    AGENT_AUTO_ESCALATE_ENVIRONMENTS: CsvNames = "public"
    # Hard cap on auto-filed issues per ET calendar day (issues already recorded today
    # count), taken blocker-first then oldest; also at most one escalation per
    # (record_id, check) per day. Severity is the agent's choice and a reworded defect is
    # a new finding, so this bounds the damage of a grounded-but-wrong audit. 0 = none.
    AGENT_MAX_ESCALATIONS_PER_DAY: int = Field(default=3, ge=0)
    # Value verdict (GET /v1/agent/value → verdict). Assessment window starts at
    # AGENT_VALUE_START_DATE (YYYY-MM-DD, ET) or, when empty, at the first verified
    # scheduled run. COLLECTING until AGENT_VALUE_MIN_DAYS NYSE trading days have
    # elapsed; then VALUE_SHOWN when automatically confirmed defects + improved
    # experiments >= AGENT_VALUE_MIN_CONFIRMED and the verified-run rate >= 0.8, else
    # NO_VALUE_YET (a recommendation only — config is never changed automatically).
    AGENT_VALUE_START_DATE: OptionalDate = ""
    AGENT_VALUE_MIN_DAYS: int = 28
    AGENT_VALUE_MIN_CONFIRMED: int = 3
    # In-process MCP server (streamable HTTP) at /mcp — the agent's only interface.
    # Unset (default) → served only when the agent tier is on (AGENT_URL set);
    # true/false forces it on/off. See ``mcp_enabled``.
    MCP_ENABLED: bool | None = None

    # Strategy Copilot (docs/concepts/strategy-copilot.md): POST /v1/copilot/requests starts a
    # `strategy-copilot` agent run for a natural-language request. COPILOT_PRINCIPALS (plus
    # admin-scoped principals) may submit; agent, role and deterministic principals never.
    # Each principal: at most RATE_LIMIT_COPILOT accepted requests and one in-flight run;
    # requests longer than COPILOT_MAX_TEXT_CHARS → 422; each run is stopped after
    # COPILOT_RUN_TIMEOUT_SECONDS (capped by AGENT_RUN_TIMEOUT_SECONDS) and may create at most
    # COPILOT_MAX_PROPOSALS runnable experiments (instead of EXPERIMENT_MAX_PER_RUN). The
    # single active agent run applies as for any run.
    COPILOT_MAX_TEXT_CHARS: int = Field(default=2000, ge=1, le=10000)
    COPILOT_RUN_TIMEOUT_SECONDS: float = Field(default=600.0, gt=0)
    COPILOT_MAX_PROPOSALS: int = Field(default=3, ge=1, le=3)
    # Schedule protection: no new copilot request on NYSE trading days inside this ET window
    # ("HH:MM-HH:MM"; empty disables) — the post-close agent cycle owns the single agent slot.
    # Starts at the session close instead on early-close days, and ends no earlier than the
    # last AGENT_SCHEDULE slot + 30 min. Inside it: 409 COPILOT_SCHEDULE_WINDOW + Retry-After.
    COPILOT_BLACKOUT_ET: HHMMRange = "16:00-17:30"

    # Ops alert → agent (ops/agent_bridge.py): newly firing alerts of these severities are
    # forwarded, signed (Hermes generic HMAC V2), to the Hermes webhook route
    # ``{AGENT_WEBHOOK_URL}/webhooks/altagi-alert``, which fires the event-only cron job
    # altagi-alert-investigation. Once per fingerprint per ET day, at most
    # AGENT_ALERT_INVESTIGATIONS_PER_DAY a day. Off unless URL and secret are set.
    AGENT_WEBHOOK_URL: OptionalUrl = ""
    # Hermes memory / skills (agentic-first): the profiles run with Hermes' own memory and
    # skill learning on. alt-agi cannot see a profile's memory, so with this on every run
    # NOT begun by a public-profile principal counts as having seen non-public data
    # (run_exposure). AGENT_PUBLIC_PRINCIPALS (agent principals whose tokens read only public
    # data; the altagi-public Hermes profile) are the exception: their memory can only hold
    # public data. false = profiles without memory (exposure from reads only).
    AGENT_MEMORY_ENABLED: bool = True
    AGENT_PUBLIC_PRINCIPALS: CsvNames = "hermes-public"
    # Agent principals of the CHAT surface (Hermes' Mattermost platform, its own token): they
    # get their own run slot (a chat-action run never blocks scheduled / harness runs) and
    # may begin only the chat-action skill; other agent principals may not begin it. Only names
    # also in AGENT_PRINCIPALS count (others are ignored). Human approval of each write is Hermes' (an untrusted MCP
    # server in the profile), never alt-agi's.
    AGENT_CHAT_PRINCIPALS: CsvNames = "hermes-chat"
    AGENT_WEBHOOK_SECRET: SecretStr = SecretStr("")
    AGENT_ALERT_INVESTIGATION_SEVERITIES: str = "critical"
    AGENT_ALERT_INVESTIGATIONS_PER_DAY: int = Field(default=3, ge=0, le=50)

    @field_validator("MCP_ENABLED", "AGENT_REQUIRED", mode="before")
    @classmethod
    def _empty_bool_is_unset(cls, v: object) -> object:
        return None if isinstance(v, str) and not v.strip() else v

    @property
    def agent_public_principals(self) -> frozenset[str]:
        return frozenset(n.strip() for n in (self.AGENT_PUBLIC_PRINCIPALS or "").split(",") if n.strip())

    @property
    def agent_chat_principals(self) -> frozenset[str]:
        return frozenset(n.strip() for n in (self.AGENT_CHAT_PRINCIPALS or "").split(",") if n.strip())

    @property
    def alert_investigation_severities(self) -> frozenset[str]:
        return frozenset(
            v.strip().lower() for v in (self.AGENT_ALERT_INVESTIGATION_SEVERITIES or "").split(",") if v.strip()
        )

    @property
    def auto_escalate_severities(self) -> tuple[str, ...]:
        """AGENT_AUTO_ESCALATE_SEVERITIES parsed (known severities only, order kept)."""
        allowed = ("blocker", "high", "medium", "low")
        vals = [v.strip().lower() for v in (self.AGENT_AUTO_ESCALATE_SEVERITIES or "").split(",") if v.strip()]
        return tuple(dict.fromkeys(v for v in vals if v in allowed))

    @property
    def auto_escalate_environments(self) -> frozenset[str]:
        return frozenset(
            e.strip().lower() for e in (self.AGENT_AUTO_ESCALATE_ENVIRONMENTS or "").split(",") if e.strip()
        )

    @property
    def mcp_enabled(self) -> bool:
        """/mcp is served when MCP_ENABLED is true, or when it is unset and AGENT_URL is set."""
        return self.MCP_ENABLED if self.MCP_ENABLED is not None else bool(self.AGENT_URL)
