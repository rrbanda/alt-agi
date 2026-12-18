"""Pipeline group: the autonomous deterministic pre-session pipeline."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from alt_agi.config._types import CsvNames, OptionalUrl


class PipelineSettings(BaseModel):
    PIPELINE_ENABLED: bool = False  # must explicitly opt in
    PIPELINE_POLL_INTERVAL_SECONDS: int = Field(default=30, ge=1)  # how often to check for unprocessed snapshots
    PIPELINE_MAX_RUNTIME_SECONDS: int = Field(default=90, ge=1)  # circuit breaker — abort if skill chain exceeds this
    PIPELINE_INSTALLATION_ID: str = "pipeline-runner-01"  # installation_id for pipeline-published records
    PIPELINE_NEMOTRON_URL: OptionalUrl = ""  # Nemotron 3.5 Decision base URL (ALT_AGI_PIPELINE_NEMOTRON_URL)
    # minimum confidence to act on Decision result
    PIPELINE_NEMOTRON_CONFIDENCE_THRESHOLD: float = Field(default=0.75, ge=0, le=1)
    # Dedicated thread pool for pipeline skill execution, so hung provider calls can never
    # occupy the default executor used by API request handlers.
    PIPELINE_EXECUTOR_WORKERS: int = Field(default=4, ge=1)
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
    # restricted to ["paper"] gets 403 on every live poll otherwise. Parsed (and checked)
    # by ``pipeline_environments``, which raises at use so a bad value is reported where
    # the pipeline starts.
    PIPELINE_ENVIRONMENTS: CsvNames = "paper"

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
