"""Experiment loop contracts (alt-agi ⇄ alt-backend backtest runner) — schema v1.

The agent proposes a *variant* (1–3 parameter overrides from the runner-published
catalog); alt-agi stamps a pre-registered *evaluation plan*; the runner backtests
baseline and variant and posts per-arm metrics; alt-agi computes the verdict itself
(``alt_agi.analytics.experiment_eval``). Nothing here changes the trading worker: a
passing experiment ends as an open alt-backend PR.

See docs/concepts/experiment-loop.md for the lifecycle.
"""
from __future__ import annotations

import math
import re
from datetime import date
from datetime import date as Date
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ParamType = Literal["float", "int", "bool", "enum", "time_range|null"]
_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


class ExperimentStatus(str, Enum):
    """Server-owned lifecycle state (never accepted from a client)."""
    QUEUED = "QUEUED"                    # waiting for the runner (phase primary | replication)
    NOT_RUNNABLE = "NOT_RUNNABLE"        # free-text / invalid variant / no catalog / stale catalog
    RUNNING = "RUNNING"                  # claimed by the runner (phase primary | replication)
    EVALUATED = "EVALUATED"              # terminal for a non-IMPROVED primary verdict
    PROMOTABLE = "PROMOTABLE"            # primary AND replication IMPROVED
    NOT_REPLICATED = "NOT_REPLICATED"    # primary IMPROVED, replication not (or impossible)
    FAILED = "FAILED"                    # attempts exhausted
    PR_OPENED = "PR_OPENED"              # promoter opened the alt-backend PR (never merged by automation)
    PROMOTED = "PROMOTED"                # the PR was merged (synced from GitHub)
    REJECTED = "REJECTED"                # PR closed unmerged, or admin override


class ExperimentPhase(str, Enum):
    PRIMARY = "primary"
    REPLICATION = "replication"


class ExperimentVerdict(str, Enum):
    IMPROVED = "IMPROVED"
    WORSE = "WORSE"
    NO_EFFECT = "NO_EFFECT"
    INCONCLUSIVE = "INCONCLUSIVE"


def is_hhmm(value: Any) -> bool:
    return isinstance(value, str) and bool(_HHMM.match(value))


def time_range_error(value: Any) -> str | None:
    """None when ``value`` is null or ["HH:MM","HH:MM"] with start < end."""
    if value is None:
        return None
    if (not isinstance(value, (list, tuple)) or len(value) != 2
            or not all(is_hhmm(v) for v in value)):
        return 'must be null or ["HH:MM","HH:MM"]'
    if value[0] >= value[1]:
        return "start must be before end"
    return None


def _minutes(hhmm: str) -> int:
    return int(hhmm[:2]) * 60 + int(hhmm[3:])


def time_range_bounds_error(value: Any, lo: Any, hi: Any, max_minutes: Any) -> str | None:
    """None when the (already well-formed) range lies inside [lo, hi] and spans at most
    ``max_minutes``. A null range (rule disabled) is always inside the bounds."""
    if value is None:
        return None
    if lo is not None and value[0] < lo:
        return f"starts before min {lo}"
    if hi is not None and value[1] > hi:
        return f"ends after max {hi}"
    if max_minutes is not None and _minutes(value[1]) - _minutes(value[0]) > max_minutes:
        return f"spans {_minutes(value[1]) - _minutes(value[0])} minutes (max_minutes {max_minutes})"
    return None


_ENGINE_REF = re.compile(r"^[0-9a-f]{40}$")


def is_clean_engine_ref(value: Any) -> bool:
    """A full 40-hex git sha of a clean checkout (no "-dirty", "unknown", short shas)."""
    return isinstance(value, str) and bool(_ENGINE_REF.match(value))


_ENGINE_DIGEST = re.compile(r"^[0-9a-f]{64}$")


def is_valid_engine_digest(value: Any) -> bool:
    """A sha256 (64 lowercase hex) over the engine's result-affecting source files (v1.4)."""
    return isinstance(value, str) and bool(_ENGINE_DIGEST.match(value))


# ── Parameter catalog (published by the runner) ──────────────────────────────

class CatalogParam(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    type: ParamType
    current: Any = None
    min: float | str | None = None       # numbers for float/int; "HH:MM" for time_range|null
    max: float | str | None = None
    choices: list[str] | None = Field(default=None, max_length=50)
    # time_range|null only: the longest allowed range in minutes (required with min/max).
    max_minutes: int | None = Field(default=None, ge=1, le=1440)
    description: str = Field(default="", max_length=1000)

    @model_validator(mode="after")
    def _current_is_valid(self) -> "CatalogParam":
        t, cur = self.type, self.current
        if t in ("float", "int"):
            for bound in (self.min, self.max):
                if bound is not None and (isinstance(bound, str) or not math.isfinite(bound)):
                    raise ValueError(f"{self.name}: min/max must be finite numbers")
            if self.min is not None and self.max is not None and self.min > self.max:
                raise ValueError(f"{self.name}: min > max")
            if isinstance(cur, bool) or not isinstance(cur, (int, float)) or not math.isfinite(cur):
                raise ValueError(f"{self.name}: current must be a finite number")
            if t == "int" and not float(cur).is_integer():
                raise ValueError(f"{self.name}: current must be an integer")
            if (self.min is not None and cur < self.min) or (self.max is not None and cur > self.max):
                raise ValueError(f"{self.name}: current outside [min, max]")
        elif t == "bool":
            if not isinstance(cur, bool):
                raise ValueError(f"{self.name}: current must be a boolean")
        elif t == "enum":
            if not self.choices or len(set(self.choices)) != len(self.choices):
                raise ValueError(f"{self.name}: enum needs unique choices")
            if cur not in self.choices:
                raise ValueError(f"{self.name}: current not in choices")
        else:  # time_range|null
            err = time_range_error(cur)
            if err:
                raise ValueError(f"{self.name}: current {err}")
            if self.min is None or self.max is None or self.max_minutes is None:
                raise ValueError(f"{self.name}: time_range|null must publish min, max (HH:MM) and "
                                 "max_minutes")
            for bound in (self.min, self.max):
                if not is_hhmm(bound):
                    raise ValueError(f"{self.name}: min/max must be HH:MM for time_range|null")
            if self.min >= self.max:
                raise ValueError(f"{self.name}: min must be before max")
            if cur is not None:
                bad = time_range_bounds_error(cur, self.min, self.max, self.max_minutes)
                if bad:
                    raise ValueError(f"{self.name}: current {bad}")
        if t != "time_range|null" and self.max_minutes is not None:
            raise ValueError(f"{self.name}: max_minutes only applies to time_range|null parameters")
        if t != "enum" and self.choices is not None:
            raise ValueError(f"{self.name}: choices only apply to enum parameters")
        return self


class DataWindow(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    start: date
    end: date

    @model_validator(mode="after")
    def _ordered(self) -> "DataWindow":
        if self.start >= self.end:
            raise ValueError("data_window.start must be before data_window.end")
        return self


class CatalogFidelity(BaseModel):
    """How faithfully the backtest engine models the live production rules. ``partial``
    (or absent) → verdicts are provisional: never replicated, never PROMOTABLE."""
    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["matched", "partial"]
    gaps: list[str] = Field(default_factory=list, max_length=50)

    @model_validator(mode="after")
    def _gaps_explain_partial(self) -> "CatalogFidelity":
        if self.status == "partial" and not self.gaps:
            raise ValueError("fidelity.status=partial needs at least one gap")
        return self


UNDECLARED_FIDELITY = {"status": "partial",
                       "gaps": ["fidelity not declared by the runner catalog (treated as partial)"]}


def effective_fidelity(catalog: dict[str, Any] | None) -> dict[str, Any]:
    """The catalog's fidelity; absent → partial (fail closed)."""
    fid = (catalog or {}).get("fidelity")
    return dict(fid) if isinstance(fid, dict) and fid.get("status") in ("matched", "partial") \
        else dict(UNDECLARED_FIDELITY)


class ExperimentCatalog(BaseModel):
    """PUT /v1/experiments/catalog body. ``catalog_version`` is the runner's sha256 of
    the params; alt-agi rejects (409) the same version with different params."""
    model_config = ConfigDict(frozen=True, extra="forbid")

    catalog_version: str = Field(min_length=8, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$")
    engine: str = Field(min_length=1, max_length=200)
    base_preset: str = Field(min_length=1, max_length=64)
    engine_ref: str = Field(min_length=1, max_length=200)
    data_window: DataWindow
    params: list[CatalogParam] = Field(min_length=1, max_length=200)
    not_backtestable: list[str] = Field(default_factory=list, max_length=200)
    fidelity: CatalogFidelity | None = None

    @field_validator("params")
    @classmethod
    def _unique_names(cls, v: list[CatalogParam]) -> list[CatalogParam]:
        names = [p.name for p in v]
        if len(set(names)) != len(names):
            raise ValueError("param names must be unique")
        return v


# ── Variant + pre-registered evaluation plan (part of ExperimentSpecification) ─

class ExperimentVariant(BaseModel):
    """1–3 overrides of catalog parameters applied to ``base_preset``. Semantic checks
    (names, types, bounds, choices, != current) run against the current catalog at
    create time; a failing variant is stored NOT_RUNNABLE with reasons."""
    model_config = ConfigDict(frozen=True, extra="forbid")

    base_preset: str = Field(default="production", min_length=1, max_length=64)
    catalog_version: str | None = Field(default=None, max_length=128)
    overrides: dict[str, Any] = Field(default_factory=dict)


class EvaluationWindow(BaseModel):
    model_config = ConfigDict(frozen=True)

    start: date
    end: date
    in_sample_start: date
    in_sample_end: date
    out_of_sample_start: date
    out_of_sample_end: date
    trading_days: int
    in_sample_days: int
    out_of_sample_days: int


class EvaluationThresholds(BaseModel):
    model_config = ConfigDict(frozen=True)

    min_trades: int
    min_oos_trades: int
    min_delta_r: float
    max_p: float
    max_dd_worsening: float
    sharpe_tolerance: float


class EvaluationPlan(BaseModel):
    """Server-stamped at creation, immutable. The verdict uses these thresholds, never
    the configuration current at evaluation time."""
    model_config = ConfigDict(frozen=True)

    plan_version: int = 1
    primary_metric: Literal["expectancy_r"] = "expectancy_r"
    test: str
    calendar: str
    catalog_version: str
    data_window: DataWindow
    window_years: int
    split_fraction: float
    primary: EvaluationWindow
    replication: EvaluationWindow | None = None
    replication_note: str | None = None
    thresholds: EvaluationThresholds
    # Engine fidelity of the catalog current at the latest claim (stamped by the claim,
    # not at creation): partial → the verdict is provisional.
    fidelity: CatalogFidelity | None = None
    # Pinned when the primary result is recorded (v1.4): the replication must report the
    # same engine_digest and baseline_digest, else NOT_REPLICATED. primary_engine_ref is
    # kept for provenance only (no equality required).
    primary_engine_ref: str | None = None
    primary_engine_digest: str | None = None
    baseline_digest: str | None = None


# ── Runner result (per-arm metrics) + verdict ─────────────────────────────────

class DailyR(BaseModel):
    """One trading day of one arm/segment: the sum of the day's trade R values and the
    trade count (zero-trade days are included with sum_r 0, n 0)."""
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    date: Date
    sum_r: float
    n: int = Field(ge=0)

    @model_validator(mode="after")
    def _empty_day_is_zero(self) -> "DailyR":
        if self.n == 0 and abs(self.sum_r) > 1e-12:
            raise ValueError(f"{self.date}: n=0 but sum_r={self.sum_r}")
        return self


_SUM_REL_TOL, _SUM_ABS_TOL = 1e-6, 1e-6
MAX_DAILY_ROWS = 6000          # ~23 years of NYSE sessions


class ArmPeriodSummary(BaseModel):
    """Metrics of one arm over one period, computed from the trades' R values.
    ``std_r`` is the sample standard deviation (ddof=1); ``max_drawdown`` is a negative
    fraction (0 = no drawdown). Stored form (results keep a digest of the daily series)."""
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    n_trades: int = Field(ge=0)
    mean_r: float
    std_r: float = Field(ge=0)
    hit_ratio: float = Field(ge=0, le=1)
    expectancy_r: float
    profit_factor: float = Field(ge=0)
    sharpe: float
    max_drawdown: float = Field(ge=-1, le=0)
    total_return: float


class ArmPeriodMetrics(ArmPeriodSummary):
    """Posted form: the summary plus ``daily``, which covers EVERY trading day of the
    segment in date order; its n / sum_r must add up to n_trades / mean_r × n_trades
    (1e-6 relative)."""
    daily: list[DailyR] = Field(min_length=1, max_length=MAX_DAILY_ROWS)

    @model_validator(mode="after")
    def _daily_consistent(self) -> "ArmPeriodMetrics":
        dates = [d.date for d in self.daily]
        if any(a >= b for a, b in zip(dates, dates[1:])):
            raise ValueError("daily dates must be unique and in ascending order")
        n = sum(d.n for d in self.daily)
        if n != self.n_trades:
            raise ValueError(f"daily n adds up to {n}, not n_trades {self.n_trades}")
        total = math.fsum(d.sum_r for d in self.daily)
        if not math.isclose(total, self.mean_r * self.n_trades, rel_tol=_SUM_REL_TOL, abs_tol=_SUM_ABS_TOL):
            raise ValueError(f"daily sum_r adds up to {total}, not mean_r × n_trades "
                             f"({self.mean_r * self.n_trades})")
        return self


class ArmMetrics(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    full: ArmPeriodMetrics
    in_sample: ArmPeriodMetrics
    out_of_sample: ArmPeriodMetrics

    @model_validator(mode="after")
    def _partition(self) -> "ArmMetrics":
        if self.in_sample.n_trades + self.out_of_sample.n_trades != self.full.n_trades:
            raise ValueError("full.n_trades must equal in_sample.n_trades + out_of_sample.n_trades "
                             "(the split partitions the window by trading day)")
        if list(self.full.daily) != [*self.in_sample.daily, *self.out_of_sample.daily]:
            raise ValueError("full.daily must equal in_sample.daily followed by out_of_sample.daily")
        return self


SEGMENTS = ("full", "in_sample", "out_of_sample")


class ArmSummary(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    full: ArmPeriodSummary
    in_sample: ArmPeriodSummary
    out_of_sample: ArmPeriodSummary


class StoredBacktestArms(BaseModel):
    """Per-arm metrics as stored on an ExperimentResult (daily series → ``daily_digest``)."""
    model_config = ConfigDict(frozen=True, extra="forbid")

    baseline: ArmSummary
    variant: ArmSummary


class BacktestArms(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    baseline: ArmMetrics
    variant: ArmMetrics

    @model_validator(mode="after")
    def _same_days(self) -> "BacktestArms":
        for seg in SEGMENTS:
            b = [d.date for d in getattr(self.baseline, seg).daily]
            v = [d.date for d in getattr(self.variant, seg).daily]
            if b != v:
                raise ValueError(f"{seg}: baseline and variant daily date lists differ (both arms must "
                                 "cover the same trading days — the paired test is per day)")
        return self


class WelchTest(BaseModel):
    """Informational only (per-trade Welch; not the verdict's test)."""
    model_config = ConfigDict(frozen=True)

    t: float | None
    df: float | None
    p_value: float | None


class PairedTest(BaseModel):
    """The verdict's test: paired t on per-day (variant.sum_r − baseline.sum_r), full window."""
    model_config = ConfigDict(frozen=True)

    t: float | None
    df: float | None
    p_value: float | None
    days: int
    mean_daily_diff: dict[str, float]


class ExperimentEvaluation(BaseModel):
    """Computed by alt-agi from the runner's metrics (a runner verdict is never trusted)."""
    model_config = ConfigDict(frozen=True)

    verdict: ExperimentVerdict
    reasons: list[str]
    delta_expectancy_r: dict[str, float]
    paired: PairedTest
    welch: WelchTest
    drawdown_worsening: float
    sharpe_delta: float
    checks: dict[str, bool]
    thresholds: EvaluationThresholds
    # v1.5: the per-mode verdicts the combined ``verdict`` was derived from
    # ({"conservative": ..., "optimistic": ...}); null when the runner posted no ``modes``.
    mode_verdicts: dict[str, ExperimentVerdict] | None = None


AMBIGUITY_MODES = ("conservative", "optimistic")
AMBIGUITY_SENSITIVE = "ambiguity-sensitive"
AMBIGUITY_UNAVAILABLE = "ambiguity robustness unavailable"


class AmbiguityModes(BaseModel):
    """v1.5: both arms backtested under each intra-bar ambiguity reading. Each mode has
    exactly the shape (and validation) of ``RunnerResult.arms``."""
    model_config = ConfigDict(frozen=True, extra="forbid")

    conservative: BacktestArms
    optimistic: BacktestArms


def combine_mode_verdicts(verdicts: dict[str, str]) -> str:
    """v1.5 rule: IMPROVED / WORSE / NO_EFFECT only when every ambiguity mode agrees;
    otherwise INCONCLUSIVE (ambiguity-sensitive)."""
    values = {verdicts[m] for m in AMBIGUITY_MODES}
    if len(values) == 1:
        return values.pop()
    return ExperimentVerdict.INCONCLUSIVE.value


class RunnerResult(BaseModel):
    """POST /v1/experiments/{id}/runner-result body."""
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    claim_id: str = Field(min_length=1, max_length=100)
    # Provenance only: a clean 40-hex git sha, else the verdict is provisional.
    engine_ref: str = Field(min_length=1, max_length=200)
    # sha256 (64 hex) over the engine's result-affecting source files + uv.lock + data
    # cache manifest (v1.4). Required for a non-provisional verdict: missing / not 64 hex
    # → stored but provisional ("engine_digest missing"). Replication must match the primary's.
    engine_digest: str | None = Field(default=None, max_length=200)
    catalog_version: str = Field(min_length=1, max_length=128)
    baseline_config_hash: str = Field(min_length=1, max_length=200)
    variant_config_hash: str = Field(min_length=1, max_length=200)
    # sha256 of the baseline arm's effective params (replication must match the primary).
    baseline_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    # Back-compat: the conservative reading when ``modes`` is posted (must equal modes.conservative).
    arms: BacktestArms
    # v1.5 intra-bar ambiguity robustness: every arm run under ambiguity_mode conservative AND
    # optimistic. Absent (engine without ambiguity_mode) → the verdict is provisional
    # ("ambiguity robustness unavailable"): never replicated, never PROMOTABLE.
    modes: AmbiguityModes | None = None
    runtime_seconds: float = Field(ge=0)
    label: str = Field(default="BAR_MODELED", max_length=64)
    notes: list[str] = Field(default_factory=list, max_length=50)
    phase: ExperimentPhase | None = None

    @model_validator(mode="after")
    def _arms_are_conservative(self) -> "RunnerResult":
        if self.modes is not None and self.arms != self.modes.conservative:
            raise ValueError("arms must equal modes.conservative (top-level arms is the conservative "
                             "reading, kept for back-compat)")
        return self


class RunnerFailure(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    claim_id: str = Field(min_length=1, max_length=100)
    error: str = Field(min_length=1, max_length=4000)


_PR_URL = r"^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/[0-9]+$"


class PromotionPR(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    pr_url: str = Field(pattern=_PR_URL, max_length=300)


class PromotionStatusUpdate(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    pr_url: str = Field(pattern=_PR_URL, max_length=300)
    state: Literal["merged", "closed"]


class AdminPromotionDecision(BaseModel):
    """Admin override: REJECTED only (PROMOTED comes only from a merged PR)."""
    model_config = ConfigDict(frozen=True, extra="forbid")

    decision: Literal["REJECTED"]
    reference: str = Field(min_length=1, max_length=1000)
