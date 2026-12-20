"""Experiments group: the pre-registered evaluation plan and the experiment-loop limits
(docs/concepts/experiment-loop.md). Runner / promoter identities are in the auth group."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class ExperimentSettings(BaseModel):
    # Pre-registered evaluation plan, stamped on each experiment at creation (later
    # changes never alter an existing plan).
    EXPERIMENT_WINDOW_YEARS: int = Field(default=3, ge=1)
    EXPERIMENT_SPLIT_FRACTION: float = Field(default=0.7, gt=0, lt=1)
    EXPERIMENT_MIN_REPLICATION_DAYS: int = Field(default=250, ge=0)
    EXPERIMENT_MIN_TRADES: int = Field(default=1000, ge=0)
    EXPERIMENT_MIN_OOS_TRADES: int = Field(default=300, ge=0)
    EXPERIMENT_MIN_DELTA_R: float = 0.02
    EXPERIMENT_MAX_P: float = Field(default=0.05, gt=0, le=1)
    # Multiple-testing correction of a primary IMPROVED verdict: bonferroni = max_p divided by the
    # variants evaluated on the same primary window so far; none = the plain max_p.
    EXPERIMENT_TRIAL_CORRECTION: Literal["bonferroni", "none"] = "bonferroni"
    EXPERIMENT_MAX_DD_WORSENING: float = 0.02
    EXPERIMENT_SHARPE_TOLERANCE: float = 0.05
    # Runner claims expire after this many hours (back to QUEUED, attempts+1).
    EXPERIMENT_CLAIM_TTL_HOURS: float = Field(default=24.0, gt=0)
    EXPERIMENT_MAX_ATTEMPTS: int = Field(default=3, ge=1)
    # Agent principals: at most this many experiments QUEUED/RUNNING (409 queue full)
    # and at most EXPERIMENT_MAX_PER_RUN new runnable experiments per agent run.
    EXPERIMENT_MAX_QUEUED: int = Field(default=3, ge=0)
    EXPERIMENT_MAX_PER_RUN: int = Field(default=1, ge=0)
    # A research no-op justified only by re-submitting an existing (duplicate) variant is
    # accepted at most this many times per rolling window (counted as low-quality no-ops).
    EXPERIMENT_MAX_DUPLICATE_NO_OPS: int = Field(default=2, ge=0)
    EXPERIMENT_DUPLICATE_NO_OP_WINDOW_DAYS: int = Field(default=7, ge=1)
    # v1.7 forward confirmation after a promotion PR was merged (MONITORING): a FORWARD
    # claim every EXPERIMENT_FORWARD_EVERY_DAYS trading days (FORWARD_CONFIRMED experiments
    # every EXPERIMENT_FORWARD_CONFIRMED_EVERY_DAYS); forward verdicts act only once the
    # window has EXPERIMENT_FORWARD_MIN_DAYS trading days (informational before). Forward
    # thresholds are the plan's with these trade-count minimums (a forward window is far
    # shorter than a backtest window).
    EXPERIMENT_FORWARD_EVERY_DAYS: int = Field(default=20, ge=1)
    EXPERIMENT_FORWARD_CONFIRMED_EVERY_DAYS: int = Field(default=60, ge=1)
    EXPERIMENT_FORWARD_MIN_DAYS: int = Field(default=60, ge=1)
    EXPERIMENT_FORWARD_MIN_TRADES: int = Field(default=200, ge=0)
    EXPERIMENT_FORWARD_MIN_OOS_TRADES: int = Field(default=50, ge=0)
