"""contracts/deploy-contract.json is current and true: alt-infra validates its config against the
contract of the exact pinned image (env keys it sets, metric names in alert rules, MCP tools in
Hermes allowlists, export commands its init containers / host jobs run)."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

os.environ.setdefault("ALT_AGI_ENVIRONMENT", "test")
os.environ.setdefault("ALT_AGI_DB_PATH", ":memory:")

from fastapi.testclient import TestClient  # noqa: E402

from alt_agi.cli import cli  # noqa: E402
from alt_agi.config import Settings  # noqa: E402
from alt_agi.main import app  # noqa: E402
from alt_agi.mcp_server.server import TOOL_NAMES  # noqa: E402
from alt_agi.storage.duckdb_database import DuckDatabase, set_duck  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
CONTRACT = json.loads((ROOT / "contracts" / "deploy-contract.json").read_text())


def test_contract_is_current():
    run = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "gen_deploy_contract.py"), "--check"],
        capture_output=True,
        text=True,
        cwd=ROOT,
    )
    assert run.returncode == 0, run.stderr


def test_schema_v1_shape_matches_alt_backend():
    for key in (
        "schema_version",
        "repo",
        "images",
        "path_in_image",
        "roles",
        "env",
        "secret_env",
        "setup_secret_files",
        "metrics",
    ):
        assert key in CONTRACT, key
    assert CONTRACT["schema_version"] == 1 and CONTRACT["path_in_image"] == "/app/contracts/deploy-contract.json"
    for name, entry in CONTRACT["env"].items():
        assert entry["source"] in ("settings", "direct", "secret-file"), name
        if entry.get("secret"):
            assert "default" not in entry, f"{name}: secrets never carry a default"
    for m in CONTRACT["metrics"]:
        assert m["type"] in ("counter", "gauge", "histogram", "summary")
        if m["type"] == "counter":
            assert m["samples"][0].endswith("_total")


def test_every_setting_is_in_the_contract():
    for name in Settings.model_fields:
        assert f"ALT_AGI_{name}" in CONTRACT["env"] or any(
            e.get("source") == "settings" and k.endswith(name) for k, e in CONTRACT["env"].items()
        ), name


def test_mcp_tools_and_commands_match_the_code():
    assert CONTRACT["mcp_tools"] == sorted(TOOL_NAMES)
    assert CONTRACT["export_commands"] == sorted(cli.commands)


def test_role_profiles_and_their_env_are_in_the_contract():
    from alt_agi.agent_tier.roles import ROLE_NAMES  # noqa: PLC0415
    from alt_agi.ops.hermes_cron import POTS_TOKEN_ENV  # noqa: PLC0415

    office = CONTRACT["hermes_roles"]
    assert list(office["roles"]) == list(ROLE_NAMES) and office["mount"] == "/opt/data/profiles/<role>/"
    assert POTS_TOKEN_ENV in office["sync_env"] and CONTRACT["env"][POTS_TOKEN_ENV]["secret"] is True
    for name, role in office["roles"].items():
        assert role["workspace_env"] == f"CHANNEL_{name.upper()}" and role["workspace_env"] in office["sync_env"]


@pytest.fixture
def client():
    db = DuckDatabase(":memory:")
    db.connect()
    set_duck(db)

    async def _noop(*a, **k):
        return None

    with patch("alt_agi.ops.freshness.monitor_tick", new=_noop):
        yield TestClient(app)
    db.close()


def test_health_routes_answer(client):
    for path in CONTRACT["health"]["paths"]:
        assert client.get(path).status_code != 404, path
    assert client.get(CONTRACT["health"]["liveness"]).status_code == 200


def test_every_exposed_altagi_metric_family_is_in_the_contract(client):
    """Ground truth: the families the running app exposes on /metrics."""
    text = client.get(CONTRACT["health"]["metrics"]).text
    exposed = set(re.findall(r"^# TYPE (altagi_\w+) \w+$", text, flags=re.M))
    assert exposed, "no altagi_* families exposed"
    declared = {m["name"].removesuffix("_total") for m in CONTRACT["metrics"]}
    declared |= {s for m in CONTRACT["metrics"] for s in m["samples"]}  # label-less counters expose *_created
    missing = sorted(f for f in exposed if f.removesuffix("_total") not in declared and f not in declared)
    assert not missing, f"metric families exposed but not in the contract: {missing}"
