from __future__ import annotations

import os
from typing import Literal

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Tokens that have appeared in checked-in compose files / docs. Production refuses them.
KNOWN_DEFAULT_TOKENS: frozenset[str] = frozenset(
    {
        "altagi-dev-token",
        "altagi-dev-hermes-token",
        "altagi-dev-hermes-gateway-key",
        "changeme",
        "change-me",
        "placeholder-set-agent-api-key",
        "your-alt-agi-token",
        "<your-alt-agi-token>",
        "test",
        "token",
        "secret",
    }
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ALT_AGI_", env_file=".env", extra="ignore")

    ENVIRONMENT: str = "development"
    HOST: str = "0.0.0.0"
    PORT: int = 8090
    DB_PATH: str = "/data/intelligence.duckdb"
    # Legacy single shared token — full (admin) access. Deprecated: use API_TOKENS.
    API_TOKEN: str = ""
    # Scoped tokens (JSON list). Each entry: {"name": str, "scopes": ["read"|"write"|"admin"],
    # and exactly one of "token" (plaintext) or "token_sha256" (hex digest, preferred)}.
    # Scopes are hierarchical: admin ⊇ write ⊇ read.
    API_TOKENS: str = ""
    # Token the in-process pipeline uses to call this API (needs write). Falls back to API_TOKEN.
    PIPELINE_API_TOKEN: str = ""
    # Principal names (from ALT_AGI_API_TOKENS) allowed to publish model_id="deterministic".
    # Consumers treat deterministic records as the decision of record, so the claim must
    # be tied to the pipeline's identity rather than asserted by any writer.
    DETERMINISTIC_PRODUCERS: str = "pipeline,legacy-api-token,anonymous-test"
    API_URL: str = "http://localhost:8090"
    BACKEND_BASE_URL: str = ""
    BACKEND_READ_TOKEN: str = ""
    HTTP_TIMEOUT_SECONDS: float = 15.0
    LOG_LEVEL: str = "INFO"
    # Canonical names carry the ALT_AGI_ prefix; the unprefixed names are accepted for
    # backwards compatibility with older compose files.
    MARKETAUX_API_TOKEN: str = Field(
        default="",
        validation_alias=AliasChoices("ALT_AGI_MARKETAUX_API_TOKEN", "MARKETAUX_API_TOKEN"),
    )
    SEC_EDGAR_USER_AGENT: str = Field(
        default="",
        validation_alias=AliasChoices("ALT_AGI_SEC_EDGAR_USER_AGENT", "SEC_EDGAR_USER_AGENT"),
    )
    # BLS rejects anonymous scripted clients; its policy asks for a User-Agent with contact
    # details. Used for the BLS release-schedule iCal (CPI/PPI/NFP dates in EventCalendar).
    # Falls back to SEC_EDGAR_USER_AGENT; when both are empty the BLS source is skipped.
    BLS_USER_AGENT: str = ""
    # Polymarket macro odds for the EventCalendar — LOG-ONLY (no decision reads them).
    # JSON list of FIXED markets: [{"event_type": "FOMC_DECISION"|"CPI", "date": "YYYY-MM-DD",
    # "slug": "<gamma market slug>"}]. Empty (default) = disabled; no free-text search.
    POLYMARKET_MARKETS: str = ""
    YAHOO_TIMEOUT_SECONDS: float = 10.0  # per-request timeout for yfinance history() calls

    # /metrics exposure: false (default) = requires a read-scope token; true = unauthenticated
    # (only for a scraper on a trusted network — the port is bound to 127.0.0.1 in kube).
    METRICS_PUBLIC: bool = False
    # Interactive API docs (/docs, /redoc, /openapi.json). They describe the API surface but
    # expose no data; disable on internet-reachable deployments.
    DOCS_ENABLED: bool = True

    # Rate limits protect UPSTREAM providers (Yahoo/SEC ban abusive IPs), not alt-agi itself.
    # Per authenticated principal, moving window, "limits" syntax (e.g. "300/minute").
    RATE_LIMIT_ENABLED: bool = True
    RATE_LIMIT_MARKET_DATA: str = "300/minute"  # /v1/market-data/* (cached 5 min upstream)
    RATE_LIMIT_HEAVY_ANALYTICS: str = "60/minute"  # POST /v1/analytics/performance (GARCH)

    # Backups — DuckDB EXPORT DATABASE into timestamped dirs on the data volume.
    BACKUP_DIR: str = "/data/backups"
    BACKUP_RETENTION_COUNT: int = 7
    BACKUP_SCHEDULE_ENABLED: bool = True
    BACKUP_SCHEDULE_TIME_ET: str = "16:30"  # daily, after the 16:00 ET close (trading days)
    # Automatic retention purge (POST /v1/db/purge dry_run=false with the configured
    # *_RETENTION_DAYS) once per NYSE trading day, after the scheduled backup.
    PURGE_SCHEDULE_ENABLED: bool = True
    PURGE_SCHEDULE_TIME_ET: str = "16:45"
    # Size of the volume holding DB_PATH (bytes) for the altagi_db_volume_size_bytes gauge
    # and the "DB file > 80% of volume" alert. 0 = the filesystem's total size.
    DB_VOLUME_SIZE_BYTES: int = Field(default=0, ge=0)

    # Request body limits (bytes; 413 above). LARGE applies to the endpoints that carry
    # bulk observations / backtest series: POST /v1/snapshots, POST /v1/intelligence,
    # PUT /v1/experiments/catalog, POST /v1/experiments/{id}/runner-result and /results.
    MAX_REQUEST_BODY_BYTES: int = Field(default=2 * 1024 * 1024, ge=1024)
    MAX_LARGE_REQUEST_BODY_BYTES: int = Field(default=32 * 1024 * 1024, ge=1024)

    # Data retention windows (days). Set to 0 to disable category from automatic purge.
    INTEL_RETENTION_DAYS: int = 90  # operational intelligence eligible for purge after this
    SNAPSHOT_RETENTION_DAYS: int = 90  # operational snapshots eligible for purge after this
    FIXTURE_RETENTION_DAYS: int = 7  # SYNTHETIC_FIXTURE / QUARANTINED_FIXTURE purge window
    AGENT_AUDIT_RETENTION_DAYS: int = 90  # finished agent_runs (+ their agent_evidence) and extractor_runs
    DB_ALERT_ROW_THRESHOLD: int = 100000  # log WARNING when any single table exceeds this count

    # Ops alerts (POST /v1/ops/alerts/{webhook,worker}, GET /v1/ops/alerts).
    # MONITORING_PRINCIPALS: role principals (Alertmanager / Prometheus) confined to
    # POST /v1/ops/alerts/webhook and GET /metrics; exactly the write scope.
    # WORKER_ALERT_PRINCIPALS: the only principals that may POST /v1/ops/alerts/worker.
    MONITORING_PRINCIPALS: str = "monitoring"
    WORKER_ALERT_PRINCIPALS: str = "orb-worker"
    ALERT_EVENT_RETENTION_DAYS: int = 30  # ops_alert_events rows (every notification); 0 = keep
    ALERT_RESOLVED_RETENTION_DAYS: int = 30  # resolved ops_alerts rows; 0 = keep
    WORKER_ALERT_TTL_MINUTES: int = Field(default=60, ge=1)  # worker alert auto-resolves unless repeated
    MONITORING_HEARTBEAT_STALE_SECONDS: int = Field(default=600, ge=1)  # Watchdog heartbeat stale after
    # Alertmanager route repeat_interval: a firing alert not re-notified within 3x this is
    # resolved as "stale" (lost resolve notification).
    ALERTMANAGER_REPEAT_INTERVAL_SECONDS: int = Field(default=4 * 3600, ge=60)

    # Autonomous pre-session pipeline
    PIPELINE_ENABLED: bool = False  # must explicitly opt in
    PIPELINE_POLL_INTERVAL_SECONDS: int = 30  # how often to check for unprocessed snapshots
    PIPELINE_MAX_RUNTIME_SECONDS: int = 90  # circuit breaker — abort if skill chain exceeds this
    PIPELINE_INSTALLATION_ID: str = "pipeline-runner-01"  # installation_id for pipeline-published records
    PIPELINE_NEMOTRON_URL: str = ""  # Nemotron 3.5 Decision base URL (ALT_AGI_PIPELINE_NEMOTRON_URL)
    PIPELINE_NEMOTRON_CONFIDENCE_THRESHOLD: float = 0.75  # minimum confidence to act on Decision result
    # Dedicated thread pool for pipeline skill execution, so hung provider calls can never
    # occupy the default executor used by API request handlers.
    PIPELINE_EXECUTOR_WORKERS: int = 4
    # How the pipeline reaches alt-agi's own use cases (refactoring plan step 16):
    #   http      — REST over API_URL with the pipeline token (historical behaviour, default)
    #   inprocess — the same services called directly as the pipeline principal (no hop)
    #   both      — shadow: HTTP stays authoritative; every read / analytics call is
    #               mirrored in-process and every intelligence publish is preflighted
    #               in-process (no second write); differences are logged and counted in
    #               altagi_pipeline_transport_mismatches_total.
    PIPELINE_TRANSPORT: Literal["http", "inprocess", "both"] = "http"
    # Trading environments whose CANDIDATES snapshots the pipeline polls (comma list of
    # paper|live). Must match the pipeline principal's token environments — a principal
    # restricted to ["paper"] gets 403 on every live poll otherwise.
    PIPELINE_ENVIRONMENTS: str = "paper"
    # Principals whose CANDIDATES snapshots the pipeline ranks (snapshots.produced_by).
    # In production CANDIDATES arrive only through alt-agi's own backend import (in-process,
    # stamped with the pipeline principal's name) or the admin POST /v1/import/backend; the
    # pipeline principal and admin principals are always accepted. Snapshots from anyone
    # else (e.g. a leaked write token) are never ranked. Rows written before the
    # produced_by column existed (NULL) are accepted as legacy.
    CANDIDATE_SNAPSHOT_PRODUCERS: str = "pipeline,legacy-api-token,anonymous-test"
    # Principals that may write the account evidence the lever / intelligence-gate value
    # checks and the debrief import count: TRADE_OUTCOME, DECISION, SIGNALS (and the
    # post-close EXECUTIONS / PERFORMANCE dedupe). alt-backend's orb_eod publishes
    # TRADE_OUTCOME as orb-worker; DECISION / SIGNALS / EXECUTIONS / PERFORMANCE arrive via
    # alt-agi's backend import (pipeline principal). The pipeline principal and admin
    # principals are always accepted; role and agent principals never. These snapshot
    # types must be PAPER_ACTUAL / LIVE_ACTUAL. SKIP_REPLAY snapshots are accepted only
    # from EXPERIMENT_RUNNER_PRINCIPALS (POST /v1/analytics/levers/skip-replays).
    # anonymous-test is added only when auth is off (test/fixture) and legacy-api-token
    # only when API_TOKEN is set (api/provenance.trade_snapshot_producers).
    TRADE_SNAPSHOT_PRODUCERS: str = "orb-worker"

    # GET /v1/market-data/catalyst-vetoes: per-principal budget of symbols (not requests)
    # checked per rolling window — each uncached symbol costs up to two SEC EDGAR requests.
    CATALYST_VETO_SYMBOL_BUDGET: int = Field(default=300, ge=1)
    CATALYST_VETO_BUDGET_WINDOW_SECONDS: int = Field(default=60, ge=1)

    # LLM extractors (alt_agi/extractors) — schema-constrained classification of
    # point-in-time text (8-K items, headlines) recorded as SHADOW features on catalyst
    # items. Never changes deterministic status/boost. See docs/concepts/extractors.md.
    EXTRACTOR_ENABLED: bool = False  # must explicitly opt in
    EXTRACTOR_PROVIDER: str = "openai"  # "openai" (any OpenAI-compatible endpoint) | "nemotron"
    EXTRACTOR_URL: str = ""  # base URL, e.g. https://api.example.com/v1
    EXTRACTOR_API_KEY: str = ""  # bearer token for the endpoint (never logged/recorded)
    EXTRACTOR_MODEL: str = ""  # pinned model id/version, e.g. "gpt-4.1-2025-04-14"
    EXTRACTOR_TIMEOUT: float = 8.0  # hard per-call wall-clock timeout (seconds)
    EXTRACTOR_RESPONSE_FORMAT: str = "json_schema"  # json_schema | json_object | none
    EXTRACTOR_SEED: int | None = 7  # fixed seed where the provider supports it
    EXTRACTOR_MAX_TOKENS: int = 600
    EXTRACTOR_BUDGET_SECONDS: float = 20.0  # total wall-clock per catalyst-research run
    EXTRACTOR_MAX_CONCURRENCY: int = 4
    EXTRACTOR_PIPELINE_TASKS: str = "catalyst_classification,dilution_detection"
    EXTRACTOR_CACHE_TTL_SECONDS: int = 43200  # reuse a valid result for identical inputs (12h)

    # Agent tier — OFF the order path. The agent (reference: Hermes API server) runs the
    # post-session debrief and on-demand research/analysis skills. It reaches alt-agi only
    # through the typed tools of the in-process MCP server (/mcp), authenticated with its
    # own write-scoped principal. Agent output is advisory: it never supersedes or
    # replaces deterministic operational records. See contracts/agent-harness-api.yaml.
    # OWNER MANDATE: the agent tier is ON in every deployment (advisory, off the order
    # path). Unset (default) → required when ENVIRONMENT=production: startup refuses to
    # run without AGENT_URL, AGENT_API_KEY, MCP and a write-scoped agent principal.
    # Non-production only warns. See ``agent_required``.
    AGENT_REQUIRED: bool | None = None
    AGENT_URL: str = ""  # ALT_AGI_AGENT_URL — agent gateway base URL (enables the tier)
    AGENT_API_KEY: str = ""  # ALT_AGI_AGENT_API_KEY — bearer for the gateway (Hermes API_SERVER_KEY)
    # Provider model the gateway should use for runs. Empty (default) = the agent
    # profile's own configured model; Hermes does NOT treat this as an alias.
    AGENT_MODEL: str = ""
    AGENT_RUNS_PATH: str = "/v1/runs"  # async runs path (POST runs, GET runs/{id}/events)
    AGENT_RUN_TIMEOUT_SECONDS: float = 900.0  # total wall-clock budget per run; on expiry the run is stopped
    # Post-close schedule: comma list of ``skill@HH:MM`` (US/Eastern). Each entry runs once
    # per NYSE trading day at/after its time, sequentially (one active run), deduped via
    # agent_runs. Times must be at or after the 16:00 ET close (off the order path).
    # Empty = no scheduled runs (refused in production while the tier is required).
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
    AGENT_POLL_INTERVAL_SECONDS: int = 60
    # Cost controls. A run (scheduled or on demand) starts only while a full per-run cap
    # still fits in what is left of today's (ET) budget; scheduled entries that do not fit
    # are recorded as skipped. Runs whose usage exceeds the per-run cap are flagged
    # (runtime.over_token_cap) — verification is unaffected. Live reference: a
    # regime-review run used ~72k tokens.
    # Token usage is always measured and reported (agent_runs, /v1/agent/value, metrics).
    # Owner decision (2026-12-16): quality over cost — by default nothing limits a run.
    # 0 = unlimited. Set >0 only to opt in to a daily budget (skips runs once exhausted)
    # or a per-run review flag (never stops a run).
    AGENT_DAILY_TOKEN_BUDGET: int = 0
    AGENT_MAX_TOKENS_PER_RUN: int = 0
    # Gateway reachability probe (GET {AGENT_URL}/v1/models with the key) — cached so
    # /v1/agent/status and the metrics loop never hammer the gateway. alt-agi's own
    # liveness (/health) never depends on it.
    AGENT_GATEWAY_PROBE_TTL_SECONDS: int = 60
    AGENT_GATEWAY_PROBE_TIMEOUT_SECONDS: float = 5.0
    # Principals (from ALT_AGI_API_TOKENS) that are LLM agents. Their writes must carry the
    # producer_run_id of an active alt-agi agent run and are limited to advisory typed outputs.
    AGENT_PRINCIPALS: str = "hermes"
    # Evidence ledger bounds (agent_evidence, per run). Past any cap a read is still
    # returned to the agent but recorded digest-only (payload_kept=false): it can be
    # cited, not referenced by path.
    EVIDENCE_MAX_PAYLOAD_BYTES: int = 262_144  # kept payload per entry (256 KB)
    EVIDENCE_MAX_ENTRIES_PER_RUN: int = 2_000  # entries per run that keep their payload
    EVIDENCE_MAX_RUN_PAYLOAD_BYTES: int = 10_000_000  # total kept payload per run (10 MB)
    # Automatic escalation of agent findings (no human in the loop). A PIPELINE_AUDIT
    # defect of one of these severities from a verified run becomes eligible for a GitHub
    # issue (GET /v1/agent/findings/escalations). Empty disables escalation. alt-agi holds
    # no GitHub token: the host-side scripts/file_agent_issues.py (gh CLI) files the issue
    # and posts it back as an ISSUE_FILER principal.
    AGENT_AUTO_ESCALATE_SEVERITIES: str = "blocker,high"
    # Finding environments that may be filed (the tracker may be a PUBLIC repo): default
    # only findings about public records; add paper/live only for a private tracker.
    AGENT_AUTO_ESCALATE_ENVIRONMENTS: str = "public"
    # Hard cap on auto-filed issues per ET calendar day (issues already recorded today
    # count), taken blocker-first then oldest; also at most one escalation per
    # (record_id, check) per day. Severity is the agent's choice and a reworded defect is
    # a new finding, so this bounds the damage of a grounded-but-wrong audit. 0 = none.
    AGENT_MAX_ESCALATIONS_PER_DAY: int = Field(default=3, ge=0)
    # Principals (ALT_AGI_API_TOKENS names, write scope) allowed to read escalations and
    # record filed issues / their state. Admin is always allowed; agent principals never.
    ISSUE_FILER_PRINCIPALS: str = "issue-filer"
    # Value verdict (GET /v1/agent/value → verdict). Assessment window starts at
    # AGENT_VALUE_START_DATE (YYYY-MM-DD, ET) or, when empty, at the first verified
    # scheduled run. COLLECTING until AGENT_VALUE_MIN_DAYS NYSE trading days have
    # elapsed; then VALUE_SHOWN when automatically confirmed defects + improved
    # experiments >= AGENT_VALUE_MIN_CONFIRMED and the verified-run rate >= 0.8, else
    # NO_VALUE_YET (a recommendation only — config is never changed automatically).
    AGENT_VALUE_START_DATE: str = ""
    AGENT_VALUE_MIN_DAYS: int = 28
    AGENT_VALUE_MIN_CONFIRMED: int = 3
    # In-process MCP server (streamable HTTP) at /mcp — the agent's only interface.
    # Unset (default) → served only when the agent tier is on (AGENT_URL set);
    # true/false forces it on/off. See ``mcp_enabled``.
    MCP_ENABLED: bool | None = None
    # Per-principal rate limit on /mcp (same moving-window syntax as the market-data limit).
    RATE_LIMIT_MCP: str = "300/minute"
    # Per-principal limit on /v1/ops/alerts* (webhook, worker, list).
    RATE_LIMIT_OPS_ALERTS: str = "300/minute"

    # Experiment loop (docs/concepts/experiment-loop.md). Principals (from API_TOKENS)
    # that act as the alt-backend backtest runner (publish catalog, claim, post results)
    # and as the host-side promoter (records the alt-backend PR and its merge/close).
    # Neither may be an agent principal or a deterministic producer.
    EXPERIMENT_RUNNER_PRINCIPALS: str = "experiment-runner"
    EXPERIMENT_PROMOTER_PRINCIPALS: str = "experiment-promoter"
    # Pre-registered evaluation plan, stamped on each experiment at creation (later
    # changes never alter an existing plan).
    EXPERIMENT_WINDOW_YEARS: int = 3
    EXPERIMENT_SPLIT_FRACTION: float = 0.7
    EXPERIMENT_MIN_REPLICATION_DAYS: int = 250
    EXPERIMENT_MIN_TRADES: int = 1000
    EXPERIMENT_MIN_OOS_TRADES: int = 300
    EXPERIMENT_MIN_DELTA_R: float = 0.02
    EXPERIMENT_MAX_P: float = 0.05
    EXPERIMENT_MAX_DD_WORSENING: float = 0.02
    EXPERIMENT_SHARPE_TOLERANCE: float = 0.05
    # Runner claims expire after this many hours (back to QUEUED, attempts+1).
    EXPERIMENT_CLAIM_TTL_HOURS: float = 24.0
    EXPERIMENT_MAX_ATTEMPTS: int = 3
    # Agent principals: at most this many experiments QUEUED/RUNNING (409 queue full)
    # and at most EXPERIMENT_MAX_PER_RUN new runnable experiments per agent run.
    EXPERIMENT_MAX_QUEUED: int = 3
    EXPERIMENT_MAX_PER_RUN: int = 1
    # A research no-op justified only by re-submitting an existing (duplicate) variant is
    # accepted at most this many times per rolling window (counted as low-quality no-ops).
    EXPERIMENT_MAX_DUPLICATE_NO_OPS: int = 2
    EXPERIMENT_DUPLICATE_NO_OP_WINDOW_DAYS: int = 7
    # v1.7 forward confirmation after a promotion PR was merged (MONITORING): a FORWARD
    # claim every EXPERIMENT_FORWARD_EVERY_DAYS trading days (FORWARD_CONFIRMED experiments
    # every EXPERIMENT_FORWARD_CONFIRMED_EVERY_DAYS); forward verdicts act only once the
    # window has EXPERIMENT_FORWARD_MIN_DAYS trading days (informational before). Forward
    # thresholds are the plan's with these trade-count minimums (a forward window is far
    # shorter than a backtest window).
    EXPERIMENT_FORWARD_EVERY_DAYS: int = 20
    EXPERIMENT_FORWARD_CONFIRMED_EVERY_DAYS: int = 60
    EXPERIMENT_FORWARD_MIN_DAYS: int = 60
    EXPERIMENT_FORWARD_MIN_TRADES: int = 200
    EXPERIMENT_FORWARD_MIN_OOS_TRADES: int = 50

    # Strategy Copilot (docs/concepts/strategy-copilot.md): POST /v1/copilot/requests starts a
    # `strategy-copilot` agent run for a natural-language request. COPILOT_PRINCIPALS (plus
    # admin-scoped principals) may submit; agent, role and deterministic principals never.
    # Each principal: at most RATE_LIMIT_COPILOT accepted requests and one in-flight run;
    # requests longer than COPILOT_MAX_TEXT_CHARS → 422; each run is stopped after
    # COPILOT_RUN_TIMEOUT_SECONDS (capped by AGENT_RUN_TIMEOUT_SECONDS) and may create at most
    # COPILOT_MAX_PROPOSALS runnable experiments (instead of EXPERIMENT_MAX_PER_RUN). The
    # daily token budget / per-run cap and the single active agent run apply as for any run.
    COPILOT_PRINCIPALS: str = "alt-ui"
    RATE_LIMIT_COPILOT: str = "10/hour"
    COPILOT_MAX_TEXT_CHARS: int = Field(default=2000, ge=1, le=10000)
    COPILOT_RUN_TIMEOUT_SECONDS: float = Field(default=600.0, gt=0)
    COPILOT_MAX_PROPOSALS: int = Field(default=3, ge=1, le=3)
    # Schedule protection: no new copilot request on NYSE trading days inside this ET window
    # ("HH:MM-HH:MM"; empty disables) — the post-close agent cycle owns the single agent slot.
    # Starts at the session close instead on early-close days, and ends no earlier than the
    # last AGENT_SCHEDULE slot + 30 min. Inside it: 409 COPILOT_SCHEDULE_WINDOW + Retry-After.
    COPILOT_BLACKOUT_ET: str = "16:00-17:30"

    # CORS — origins allowed to call the API from a browser
    # Comma-separated list, e.g. "http://localhost:3000,https://dashboard.example.com"
    # Empty string blocks all cross-origin requests (safe default for production).
    # "*" permits any origin (acceptable for local dev only).
    CORS_ORIGINS: str = ""

    @field_validator("PURGE_SCHEDULE_TIME_ET")
    @classmethod
    def _hh_mm(cls, v: str) -> str:
        hh, sep, mm = (v or "").strip().partition(":")
        if not (sep and hh.isdigit() and mm.isdigit() and 0 <= int(hh) < 24 and 0 <= int(mm) < 60):
            raise ValueError(f"must be HH:MM (24h, US/Eastern), got {v!r}")
        return f"{int(hh):02d}:{int(mm):02d}"

    @field_validator("COPILOT_BLACKOUT_ET")
    @classmethod
    def _blackout(cls, v: str) -> str:
        v = (v or "").strip()
        if not v:
            return ""
        start, sep, end = v.partition("-")
        try:
            a = [int(x) for x in start.strip().split(":")]
            b = [int(x) for x in end.strip().split(":")]
            ok = (
                sep
                and len(a) == 2
                and len(b) == 2
                and 0 <= a[0] < 24
                and 0 <= b[0] < 24
                and 0 <= a[1] < 60
                and 0 <= b[1] < 60
                and (a[0], a[1]) < (b[0], b[1])
            )
        except ValueError:
            ok = False
        if not ok:
            raise ValueError(f"COPILOT_BLACKOUT_ET {v!r} must be 'HH:MM-HH:MM' (start before end) or empty")
        return f"{a[0]:02d}:{a[1]:02d}-{b[0]:02d}:{b[1]:02d}"

    @field_validator("MCP_ENABLED", "AGENT_REQUIRED", mode="before")
    @classmethod
    def _empty_bool_is_unset(cls, v):
        return None if isinstance(v, str) and not v.strip() else v

    @property
    def agent_required(self) -> bool:
        """AGENT_REQUIRED when set, else true exactly when ENVIRONMENT=production."""
        if self.AGENT_REQUIRED is not None:
            return self.AGENT_REQUIRED
        return self.ENVIRONMENT == "production"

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
    def issue_filer_principals(self) -> frozenset[str]:
        return frozenset(p.strip() for p in (self.ISSUE_FILER_PRINCIPALS or "").split(",") if p.strip())

    @property
    def monitoring_principals(self) -> frozenset[str]:
        return frozenset(p.strip() for p in (self.MONITORING_PRINCIPALS or "").split(",") if p.strip())

    @property
    def worker_alert_principals(self) -> frozenset[str]:
        return frozenset(p.strip() for p in (self.WORKER_ALERT_PRINCIPALS or "").split(",") if p.strip())

    @property
    def copilot_principals(self) -> frozenset[str]:
        return frozenset(p.strip() for p in (self.COPILOT_PRINCIPALS or "").split(",") if p.strip())

    @property
    def mcp_enabled(self) -> bool:
        """/mcp is served when MCP_ENABLED is true, or when it is unset and AGENT_URL is set."""
        return self.MCP_ENABLED if self.MCP_ENABLED is not None else bool(self.AGENT_URL)

    @property
    def pipeline_environments(self) -> tuple[str, ...]:
        """PIPELINE_ENVIRONMENTS parsed (order kept, duplicates dropped). Raises ValueError."""
        envs = [e.strip().lower() for e in self.PIPELINE_ENVIRONMENTS.split(",") if e.strip()]
        bad = [e for e in envs if e not in ("paper", "live")]
        if bad or not envs:
            raise ValueError(
                f"ALT_AGI_PIPELINE_ENVIRONMENTS must be a comma list of paper|live, got {self.PIPELINE_ENVIRONMENTS!r}"
            )
        return tuple(dict.fromkeys(envs))

    @property
    def require_auth(self) -> bool:
        return self.ENVIRONMENT not in ("test", "fixture")

    @property
    def pipeline_token(self) -> str:
        return self.PIPELINE_API_TOKEN or self.API_TOKEN

    @property
    def db_url(self) -> str:
        path = self.DB_PATH
        if path == ":memory:" or path.startswith("/"):
            return path
        return os.path.abspath(path)

    @property
    def is_test(self) -> bool:
        return self.ENVIRONMENT in ("test", "fixture")

    # Intelligence consumer mode documentation:
    # ALT_AGI_CONSUMER_MODE in alt-backend:
    #   disabled     — no intelligence, baseline orders (default)
    #   shadow       — intelligence evaluated, baseline submitted, counterfactual logged
    #   active_paper — intelligence-adjusted quantity submitted to Paper broker
    #                  LIVE_EXECUTION_ENABLED must remain False


settings = Settings()
