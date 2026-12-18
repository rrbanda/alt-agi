"""Golden-file comparison for characterization tests.

Default is a strict compare against ``tests/golden/data/<name>.json``. To regenerate
after an *intended* behaviour change (and review the diff before committing):

    ALT_AGI_UPDATE_GOLDENS=1 uv run pytest tests/golden -q -p no:randomly
    # or, equivalently
    uv run pytest tests/golden -q -p no:randomly --update-goldens

A missing golden file is a failure unless updating, so a new golden is always
written deliberately.

Normalisation is deliberately minimal. The golden harness freezes every clock the
code under test reads (``pipeline.deterministic._now_utc``,
``storage.duckdb_repositories._now_utc`` — which assigns ``recorded_at`` —,
``pipeline.catalyst_veto.datetime``), so server timestamps are deterministic too.
Only the values below are replaced with a placeholder:
"""
from __future__ import annotations

import difflib
import json
import os
import re
from pathlib import Path
from typing import Any

DATA_DIR = Path(__file__).parent / "data"

# Keys whose values are not deterministic across runs and are replaced by "<normalised>".
#   request_id / x-request-id: uuid4 per request (X-Request-ID middleware)
#   retry_after: seconds left in a rate-limit window
NORMALISED_KEYS = frozenset({"request_id", "x-request-id", "retry_after"})
# String patterns replaced inside any value (uuid4s, e.g. inside error messages).
_UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\b")


def updating() -> bool:
    return os.environ.get("ALT_AGI_UPDATE_GOLDENS", "").lower() in ("1", "true", "yes")


def normalise(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: ("<normalised>" if k in NORMALISED_KEYS else normalise(v)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [normalise(v) for v in value]
    if isinstance(value, str):
        return _UUID.sub("<uuid>", value)
    return value


def _dump(value: Any) -> str:
    return json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False, default=str) + "\n"


def assert_golden(name: str, value: Any) -> None:
    """Compare ``value`` (after normalisation) with the stored golden ``name``."""
    path = DATA_DIR / f"{name}.json"
    actual = _dump(normalise(json.loads(_dump(value))))
    if updating():
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists() or path.read_text(encoding="utf-8") != actual:
            path.write_text(actual, encoding="utf-8")
        return
    if not path.exists():
        raise AssertionError(f"golden {path} is missing — run with ALT_AGI_UPDATE_GOLDENS=1 to create it")
    expected = path.read_text(encoding="utf-8")
    if expected != actual:
        diff = "".join(difflib.unified_diff(
            expected.splitlines(keepends=True), actual.splitlines(keepends=True),
            fromfile=f"golden/{name}.json", tofile="actual", n=2))
        if len(diff) > 6000:
            diff = diff[:6000] + "\n... (diff truncated)\n"
        raise AssertionError(
            f"golden mismatch for {name!r} (ALT_AGI_UPDATE_GOLDENS=1 to accept an intended change):\n{diff}")
