"""Shared experiment-loop rules: role checks, thresholds, caveats, small validators."""

from __future__ import annotations

import math
import re
from datetime import datetime
from typing import Any

from pydantic import ValidationError

from alt_agi.analytics.experiment_eval import (
    baseline_changes,
    restamp_variant,
    split_window,
    trading_days,
    variant_digest,
)
from alt_agi.analytics.experiment_variants import changed_params
from alt_agi.config import settings
from alt_agi.contracts.core import SourceType
from alt_agi.contracts.errors import Forbidden, ValidationFailed
from alt_agi.services.principals import Principal
from alt_agi.services.provenance import deterministic_producers, is_agent_principal
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.duckdb_repositories import ExperimentRepo
from alt_agi.storage.experiment_loop import ExperimentLoopRepo, ExperimentRules

# Fields only the server sets on an experiment (422 when a client sends them).
SERVER_FIELDS = (
    "evaluation_plan",
    "verdict",
    "replication_verdict",
    "attempts",
    "claim_id",
    "status_reasons",
    "pr_url",
    "replication_result",
    "primary_result",
    "promoted_at",
    "forward_state",
    "forward_verdict",
    "reversal_pr_url",
)
BACKTEST_CAVEATS = [
    "an experiment can reach PROMOTABLE only if no unbracketed engine-vs-live fidelity gap affects "
    "all parameters or one it overrides (catalog fidelity gaps / per-parameter fidelity_ok); otherwise "
    "its verdicts are provisional",
    "a verdict counts only if it holds at every posted bracket corner (intra-bar ambiguity, fill and "
    "exit-order brackets)",
    "BAR_MODELED: fills are modeled from bars, not replayed from the order book",
    "historical bars are SIP (consolidated); the live paper worker trades on IEX data",
    "evaluated only inside the catalog data_window (2016–2023 for the current runner)",
    "small production expectancy: many experiments are expected to be INCONCLUSIVE or NO_EFFECT",
]

# Safe-id pattern (same alphabet as the other ids at the API boundary): experiment ids end
# up in URL paths, PR branch names and the proof card's HTML comment.
EXPERIMENT_ID_RE = re.compile(r"[A-Za-z0-9._:-]{1,200}")


def repo() -> ExperimentRepo:
    return ExperimentRepo(get_duck())


# The pure plan / variant rules the experiment-loop repo applies inside its transactions.
EXPERIMENT_RULES = ExperimentRules(
    changed_params=changed_params,
    trading_days=trading_days,
    split_window=split_window,
    variant_digest=variant_digest,
    restamp_variant=restamp_variant,
    baseline_changes=baseline_changes,
)


def loop() -> ExperimentLoopRepo:
    return ExperimentLoopRepo(get_duck(), rules=EXPERIMENT_RULES)


def _names(raw: str) -> set[str]:
    return {p.strip() for p in raw.split(",") if p.strip()}


def runner_principals() -> set[str]:
    return _names(settings.EXPERIMENT_RUNNER_PRINCIPALS)


def promoter_principals() -> set[str]:
    return _names(settings.EXPERIMENT_PROMOTER_PRINCIPALS)


def require_role(principal: Any, allowed: set[str], role: str) -> str:
    """403 unless the authenticated principal is one of ``allowed`` and is neither an agent
    principal nor a deterministic producer (a misconfigured overlap fails closed)."""
    name = getattr(principal, "name", None)
    if name not in allowed:
        raise Forbidden(
            detail={
                "error": f"{role.upper().replace('-', '_')}_ONLY",
                "principal": name,
                "detail": f"only {role} principals {sorted(allowed)} may call this endpoint",
            },
        )
    if is_agent_principal(name) or name in deterministic_producers():
        raise Forbidden(
            detail={
                "error": "ROLE_CONFLICT",
                "principal": name,
                "detail": f"{name!r} is also an agent principal or deterministic producer — "
                f"a {role} must be a dedicated principal",
            },
        )
    return name


def require_runner(principal: Any) -> str:
    return require_role(principal, runner_principals(), "experiment-runner")


def require_promoter(principal: Any) -> str:
    return require_role(principal, promoter_principals(), "experiment-promoter")


def thresholds() -> dict[str, Any]:
    return {
        "min_trades": settings.EXPERIMENT_MIN_TRADES,
        "min_oos_trades": settings.EXPERIMENT_MIN_OOS_TRADES,
        "min_delta_r": settings.EXPERIMENT_MIN_DELTA_R,
        "max_p": settings.EXPERIMENT_MAX_P,
        "max_dd_worsening": settings.EXPERIMENT_MAX_DD_WORSENING,
        "sharpe_tolerance": settings.EXPERIMENT_SHARPE_TOLERANCE,
    }


def validation_422(exc: ValidationError) -> ValidationFailed:
    return ValidationFailed(
        detail={"errors": [f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()]}
    )


def parse_model(model: Any, body: Any) -> Any:
    """``model.model_validate(body)``; 422 ``{"errors": ["loc: msg", ...]}`` otherwise."""
    try:
        return model.model_validate(body)
    except ValidationError as exc:
        raise validation_422(exc) from None


def tz_aware_error(field: str, value: Any) -> str | None:
    if not isinstance(value, str):
        return f"{field} must be an ISO 8601 timestamp string"
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return f"{field} must be an ISO 8601 timestamp"
    if dt.tzinfo is None:
        return f"{field} must be timezone-aware"
    return None


def _non_finite(v: Any) -> bool:
    if isinstance(v, bool):
        return False
    if isinstance(v, (int, float)):
        return not math.isfinite(v)
    if isinstance(v, str):
        try:
            return not math.isfinite(float(v))
        except ValueError:
            return False  # descriptive string metric
    return False


def metrics_errors(name: str, metrics: Any) -> list[str]:
    if not isinstance(metrics, dict):
        return [f"{name} must be an object"]
    return [f"{name}.{k} has non-finite value" for k, v in metrics.items() if _non_finite(v)]


_RESULT_ENVIRONMENT = {SourceType.LIVE_ACTUAL.value: "live", SourceType.PAPER_ACTUAL.value: "paper"}


def result_visible(principal: Any, source_type: str | None) -> bool:
    """Account-scoped results (PAPER/LIVE_ACTUAL) follow the principal's environments list;
    research results (HISTORICAL_REPLAY, SHADOW_SIMULATION, ...) are visible to every reader."""
    env = _RESULT_ENVIRONMENT.get(source_type or "")
    if env is None or not isinstance(principal, Principal):
        return True
    return principal.can_access_environment(env)
