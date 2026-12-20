"""docs/reference/integrations.md lists who calls alt-agi; every `| METHOD | `/path` |` row must
be a real alt-agi endpoint, so a rename or removal fails here instead of in a consumer."""

from __future__ import annotations

import os
import re
from pathlib import Path

os.environ.setdefault("ALT_AGI_ENVIRONMENT", "test")
os.environ.setdefault("ALT_AGI_DB_PATH", ":memory:")

from alt_agi.main import app  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
DOC = ROOT / "docs" / "reference" / "integrations.md"
ROW = re.compile(r"^\|\s*(GET|POST|PUT|PATCH|DELETE)\s*\|\s*`(/[^`]+)`", re.M)
OUTSIDE_OPENAPI = {("POST", "/mcp"), ("GET", "/metrics")}


def _routes() -> set[tuple[str, str]]:
    """Every (METHOD, path) in alt-agi's OpenAPI spec (the routers are included there)."""
    spec = app.openapi()
    return {(m.upper(), path) for path, ops in spec["paths"].items() for m in ops}


def test_every_documented_endpoint_exists():
    rows = ROW.findall(DOC.read_text())
    assert len(rows) >= 30, "integration tables not found"
    routes = _routes()
    missing = sorted({(m, p) for m, p in rows if (m, p) not in routes and (m, p) not in OUTSIDE_OPENAPI})
    assert not missing, f"documented but not served by alt-agi: {missing}"


def test_mcp_and_metrics_are_mounted():
    paths = {getattr(r, "path", "") for r in app.routes}
    assert "/metrics" in paths and any(p.startswith("/mcp") for p in paths)
