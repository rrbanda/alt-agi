"""Compute by reference: agent-facing analytics take evidence references, not typed numbers.

An input is ``{"ref": "ev_…", "path": "payload.closed_trades[*].net_pnl"}`` — resolved
server-side against the payload recorded in the run's evidence ledger — or, explicitly,
``{"given": <number | list>}``: an agent-supplied literal that is recorded with
``from="given"`` and flagged in every output that uses it (never presented as derived).

Paths: field names (``a.b``), indexes (``[3]``, ``[-1]``), slices (``[-20:]``) and
``[*]``; after a slice or ``[*]`` the following steps apply to every element.

References are refused when the id is unknown, was minted by another run, was recorded
after the current tool call started (a same-step reference to a result the agent had
not been given yet), or its payload was not kept (over the per-entry 256 KB cap or the
run's entry / byte caps — see storage/evidence_ledger.py); such entries remain citable.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from typing import Any, cast

from pydantic import BaseModel, ConfigDict, Field, model_validator

MAX_PATH = 200
MAX_VALUES = 10_000
_TOKEN = re.compile(r"\.?([A-Za-z_][A-Za-z0-9_\-]*)|\[(-?\d+)\]|\[(-?\d*):(-?\d*)\]|\[(\*)\]")
GIVEN_FLAG = "agent-supplied literal (from=given) — not derived from recorded evidence"


class RefError(ValueError):
    pass


class InputRef(BaseModel):
    """A reference into a recorded payload, or an explicitly agent-given literal."""

    model_config = ConfigDict(extra="forbid")

    ref: str | None = Field(default=None, max_length=80, description="evidence id (ev_...) from this run")
    path: str = Field(
        default="", max_length=MAX_PATH, description="path into the recorded payload, e.g. analytics.returns[-20:]"
    )
    given: float | list[float] | None = Field(
        default=None, description="Agent-supplied literal; recorded from=given and flagged, never as derived"
    )

    @model_validator(mode="after")
    def _one_of(self) -> InputRef:
        if (self.ref is None) == (self.given is None):
            raise ValueError("an input is either {'ref': 'ev_…', 'path': …} or {'given': …}, not both/neither")
        if self.given is not None and self.path:
            raise ValueError("path only applies to ref inputs")
        return self


def resolve_path(payload: Any, path: str) -> Any:
    path = (path or "").strip()
    if len(path) > MAX_PATH:
        raise RefError(f"path longer than {MAX_PATH} characters")
    value, mapped, pos = payload, False, 0
    while pos < len(path):
        m = _TOKEN.match(path, pos)
        if not m or m.end() == pos:
            raise RefError(f"invalid path {path!r} at {path[pos:]!r} — use fields, [N], [a:b] or [*]")
        pos = m.end()
        field, index, start, stop, star = m.groups()

        def step(v: Any) -> Any:
            if field is not None:
                if not isinstance(v, dict) or field not in v:
                    raise RefError(f"path {path!r}: no field {field!r}")
                return v[field]
            if not isinstance(v, list):
                raise RefError(f"path {path!r}: cannot index a {type(v).__name__}")
            if index is not None:
                try:
                    return v[int(index)]
                except IndexError:
                    raise RefError(f"path {path!r}: index {index} out of range ({len(v)} items)") from None
            if star is not None:
                return list(v)
            return v[int(start) if start else None : int(stop) if stop else None]

        if mapped and (field is not None or index is not None):
            value = [step(v) for v in value]
        else:
            value = step(value)
            if star is not None or start is not None or stop is not None:
                mapped = True
    return value


def as_numbers(name: str, value: Any) -> list[float]:
    values = value if isinstance(value, list) else [value]
    if len(values) > MAX_VALUES:
        raise RefError(f"{name}: more than {MAX_VALUES} values")
    out = []
    for v in values:
        if isinstance(v, bool) or v is None:
            raise RefError(f"{name}: {v!r} is not a number")
        try:
            f = float(v)
        except (TypeError, ValueError):
            raise RefError(f"{name}: {v!r} is not a number") from None
        if not math.isfinite(f):
            raise RefError(f"{name}: non-finite value")
        out.append(f)
    return out


async def resolve_inputs(
    named: Mapping[str, InputRef | None], *, run_id: str | None, floor_seq: int
) -> tuple[dict[str, Any], list[dict[str, Any]], list[str]]:
    """Resolve named inputs → (values, inputs provenance list, derived_from ids)."""
    from alt_agi.agent_tier.evidence import ledger  # noqa: PLC0415

    wanted = [i.ref for i in named.values() if i is not None and i.ref]
    if wanted and run_id is None:
        raise RefError("evidence references resolve only inside an alt-agi agent run")
    entries = await ledger().get_many(wanted) if wanted else {}
    values: dict[str, Any] = {}
    inputs: list[dict[str, Any]] = []
    derived: list[str] = []
    for name, item in named.items():
        if item is None:
            continue
        if item.given is not None:
            values[name] = item.given
            inputs.append({"name": name, "value": item.given, "from": "given", "flag": GIVEN_FLAG})
            continue
        entry = entries.get(cast(str, item.ref))  # InputRef._one_of: given is None, so ref is set
        if entry is None:
            raise RefError(f"{name}: unknown evidence id {item.ref!r}")
        if entry["run_id"] != run_id:
            raise RefError(f"{name}: evidence id {item.ref!r} was recorded by another agent run")
        if entry["seq"] > floor_seq:
            raise RefError(
                f"{name}: {item.ref!r} comes from a call made in this same step — it had "
                "not been returned when this call was made; call again with ids you have received"
            )
        if not entry.get("payload_kept"):
            from alt_agi.storage.evidence_ledger import drop_reason  # noqa: PLC0415

            raise RefError(
                f"{name}: {item.ref!r} cannot be referenced by path — its payload was not "
                f"kept: {drop_reason(entry)}. It can still be cited (grounded_in / evidence_ids)"
            )
        values[name] = resolve_path(entry["payload"], item.path)
        # The resolved scalar is recorded so a cited calc credits its operands in numeric
        # grounding (they came from referenced evidence); lists are not repeated here.
        inputs.append({"name": name, "ref": item.ref, "path": item.path, "from": "ref", "value": _scalar(values[name])})
        derived.append(cast(str, item.ref))
    return values, inputs, list(dict.fromkeys(derived))


def _scalar(value: Any) -> float | int | str | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return value if math.isfinite(value) else None
    if isinstance(value, str) and re.fullmatch(r"-?\d+(?:\.\d+)?", value.strip()):
        return value.strip()
    return None


def given_flags(inputs: list[dict[str, Any]]) -> list[str]:
    return [f"{i['name']}: {GIVEN_FLAG}" for i in inputs if i.get("from") == "given"]
