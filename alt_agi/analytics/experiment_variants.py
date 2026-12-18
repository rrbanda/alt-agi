"""Experiment variant validation — pure.

A runnable variant overrides 1-3 catalog parameters (or sets a regime playbook) with
values that are valid for each parameter's type / bounds and differ from its current
value. ``validate_variant`` returns the normalized variant or the reasons it is not
runnable; re-exported by ``analytics.experiment_eval``.
"""

from __future__ import annotations

import math
from typing import Any, TypeGuard

from alt_agi.contracts.experiments import time_range_bounds_error, time_range_error

MIN_OVERRIDES, MAX_OVERRIDES = 1, 3


def _num(value: Any) -> TypeGuard[float]:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _coerce_number(param: dict[str, Any], value: Any) -> tuple[Any, str | None]:
    t, lo, hi = param["type"], param.get("min"), param.get("max")
    if not _num(value):
        return value, f"must be a finite number ({t})"
    if t == "int":
        if not float(value).is_integer():
            return value, "must be an integer"
        value = int(value)
    else:
        value = float(value)
    if lo is not None and value < lo:
        return value, f"below min {lo}"
    if hi is not None and value > hi:
        return value, f"above max {hi}"
    return value, None


def _coerce_time_range(param: dict[str, Any], value: Any) -> tuple[Any, str | None]:
    """time_range|null: ["HH:MM","HH:MM"] within the catalog's bounds, or null."""
    err = time_range_error(value)
    if err:
        return value, err
    if value is None:
        return value, None
    value = [value[0], value[1]]
    lo, hi, max_minutes = param.get("min"), param.get("max"), param.get("max_minutes")
    if lo is None or hi is None or max_minutes is None:  # fail closed
        return value, "the catalog publishes no min/max/max_minutes for this time range"
    return value, time_range_bounds_error(value, lo, hi, max_minutes) or None


def _coerce(param: dict[str, Any], value: Any) -> tuple[Any, str | None]:
    """(normalized value, error) for one override against its catalog entry."""
    t = param["type"]
    if t in ("float", "int"):
        return _coerce_number(param, value)
    if t == "bool":
        return value, None if isinstance(value, bool) else "must be a boolean"
    if t == "enum":
        return value, None if value in (param.get("choices") or []) else f"must be one of {param.get('choices')}"
    return _coerce_time_range(param, value)


def _equal(param_type: str, a: Any, b: Any) -> bool:
    if param_type in ("float", "int") and _num(a) and _num(b):
        return math.isclose(float(a), float(b), rel_tol=1e-12, abs_tol=1e-12)
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return list(a) == list(b)
    return a == b


def changed_params(variant: dict[str, Any] | None) -> dict[str, Any]:
    """The parameters a variant changes: its overrides, or a regime playbook's ``set``."""
    v = variant or {}
    pb = v.get("playbook")
    if isinstance(pb, dict) and isinstance(pb.get("set"), dict):
        return dict(pb["set"])
    return dict(v.get("overrides") or {})


def _check_value(label: str, param: dict[str, Any], raw: Any) -> tuple[Any, str | None]:
    """(normalized value, reason) of one changed parameter: valid and different from current."""
    value, err = _coerce(param, raw)
    if err:
        return value, f"{label}: {err}"
    if _equal(param["type"], value, param.get("current")):
        return value, f"{label}: equals the current value (no change)"
    return value, None


def _playbook_param_reason(
    name: str, param: dict[str, Any] | None, allowed: set[str], not_bt: set[str], pf: dict[str, bool]
) -> str | None:
    if name in not_bt:
        return f"playbook.set.{name}: listed as not backtestable"
    if name not in allowed or param is None:
        return f"playbook.set.{name}: not a playbook parameter {sorted(allowed)}"
    if pf.get(name) is False:
        return (
            f"playbook.set.{name}: fidelity_ok is false (an engine-vs-live gap affects it) — "
            "a playbook could never become promotable"
        )
    return None


def _playbook_values(
    values: dict[str, Any], block: dict[str, Any], catalog: dict[str, Any], params: dict[str, dict[str, Any]]
) -> tuple[dict[str, Any], list[str]]:
    from alt_agi.contracts.experiments import param_fidelity  # noqa: PLC0415

    allowed = set(block.get("params") or [])
    not_bt = set(catalog.get("not_backtestable") or [])
    pf = param_fidelity(catalog)
    out: dict[str, Any] = {}
    reasons: list[str] = []
    for name in sorted(values):
        param = params.get(name)
        reason = _playbook_param_reason(name, param, allowed, not_bt, pf)
        if reason is None and param is not None:
            value, reason = _check_value(f"playbook.set.{name}", param, values[name])
            if reason is None:
                out[name] = value
        if reason is not None:
            reasons.append(reason)
    return out, reasons


def _validate_playbook(
    playbook: Any, catalog: dict[str, Any], params: dict[str, dict[str, Any]]
) -> tuple[dict[str, Any] | None, list[str]]:
    block = catalog.get("playbook")
    if not isinstance(block, dict):
        return None, ["playbook: this catalog has no regime playbooks (the runner's engine cannot evaluate them)"]
    if not isinstance(playbook, dict) or set(playbook) != {"when", "set"}:
        return None, ['playbook must be {"when": <condition>, "set": {parameter: value}}']
    reasons: list[str] = []
    conditions = [c.get("name") for c in block.get("conditions") or []]
    when, values = playbook.get("when"), playbook.get("set")
    if when not in conditions:
        reasons.append(f"playbook.when {when!r} is not a catalog condition {conditions}")
    max_set = int(block.get("max_set") or 3)
    if not isinstance(values, dict) or not 1 <= len(values) <= max_set:
        return None, reasons + [f"playbook.set changes 1–{max_set} parameters"]
    out, value_reasons = _playbook_values(values, block, catalog, params)
    reasons += value_reasons
    return ({"when": when, "set": out} if not reasons else None), reasons


_NO_VARIANT = (
    "no variant: a free-text proposal is not backtestable — supply variant.overrides "
    "(1–3 parameters from get_experiment_catalog)"
)
_NO_CATALOG = (
    "no catalog published — the backtest runner has not published its parameter catalog yet, so no variant is runnable"
)


def _identity_reasons(variant: dict[str, Any], catalog: dict[str, Any]) -> list[str]:
    """The variant must target the catalog's base preset and current version."""
    reasons: list[str] = []
    if variant.get("base_preset") != catalog["base_preset"]:
        reasons.append(f"base_preset {variant.get('base_preset')!r} is not the catalog's {catalog['base_preset']!r}")
    given_version = variant.get("catalog_version")
    if given_version not in (None, catalog["catalog_version"]):
        reasons.append(
            f"catalog_version {given_version!r} is not the current catalog "
            f"{catalog['catalog_version']!r} — re-read get_experiment_catalog"
        )
    return reasons


def _normalized(catalog: dict[str, Any], overrides: dict[str, Any], playbook: dict[str, Any] | None = None) -> dict:
    out: dict[str, Any] = {
        "base_preset": catalog["base_preset"],
        "catalog_version": catalog["catalog_version"],
        "overrides": overrides,
    }
    if playbook is not None:
        out["playbook"] = playbook
    return out


def _override_values(
    overrides: dict[str, Any], catalog: dict[str, Any], params: dict[str, dict[str, Any]]
) -> tuple[dict[str, Any], list[str]]:
    reasons: list[str] = []
    if not (MIN_OVERRIDES <= len(overrides) <= MAX_OVERRIDES):
        reasons.append(f"{len(overrides)} overrides — a variant changes {MIN_OVERRIDES}–{MAX_OVERRIDES} parameters")
    not_bt = set(catalog.get("not_backtestable") or [])
    normalized: dict[str, Any] = {}
    for name in sorted(overrides):
        param = params.get(name)
        if param is None:
            reasons.append(
                f"{name}: listed as not backtestable" if name in not_bt else f"{name}: not a catalog parameter"
            )
            continue
        value, reason = _check_value(name, param, overrides[name])
        if reason is None:
            normalized[name] = value
        else:
            reasons.append(reason)
    return normalized, reasons


def validate_variant(
    variant: dict[str, Any] | None, catalog: dict[str, Any] | None
) -> tuple[dict[str, Any] | None, list[str]]:
    """(normalized variant with the current catalog_version, []) when runnable, else
    (None, reasons). ``catalog`` is the stored ExperimentCatalog dump (or None)."""
    if variant is None:
        return None, [_NO_VARIANT]
    if catalog is None:
        return None, [_NO_CATALOG]
    reasons = _identity_reasons(variant, catalog)
    overrides = variant.get("overrides") or {}
    params = {p["name"]: p for p in catalog["params"]}
    if variant.get("playbook") is not None:
        if overrides:
            reasons.append("a playbook variant has empty overrides (the playbook's set is the change)")
        pb, pb_reasons = _validate_playbook(variant.get("playbook"), catalog, params)
        reasons += pb_reasons
        return (None, reasons) if reasons else (_normalized(catalog, {}, pb), [])
    normalized, value_reasons = _override_values(overrides, catalog, params)
    reasons += value_reasons
    return (None, reasons) if reasons else (_normalized(catalog, normalized), [])
