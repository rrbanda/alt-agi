"""Experiment-loop storage support: JSON / digest codecs for the lifecycle columns and
the injected plan rules (``ExperimentRules``)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any


def _j(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _dump(value: Any) -> str | None:
    return None if value is None else json.dumps(value, default=str, sort_keys=True)


def _iso(value: Any) -> Any:
    return value.isoformat() if isinstance(value, datetime) else value


def _sha(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


@dataclass(frozen=True)
class ExperimentRules:
    """The pure experiment-plan rules the repo applies inside its transactions (variant
    re-stamping / identity, forward windows). Injected by the service layer
    (services/experiments: analytics.experiment_eval / experiment_variants) so storage
    never imports analytics."""

    changed_params: Callable[[dict[str, Any] | None], dict[str, Any]]
    trading_days: Callable[[date, date], list[date]]
    split_window: Callable[[list[date], float], dict[str, Any] | None]
    variant_digest: Callable[[dict[str, Any], dict[str, Any]], str]
    restamp_variant: Callable[
        [dict[str, Any], dict[str, Any] | None, dict[str, Any] | None, dict[str, Any]],
        tuple[dict[str, Any] | None, list[str]],
    ]
    baseline_changes: Callable[[dict[str, Any], dict[str, Any] | None, dict[str, Any]], list[str]]
