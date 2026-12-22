"""Generate (or check) contracts/deploy-contract.json: what the alt-agi image needs from, and offers
to, a deployment.

    uv run python scripts/gen_deploy_contract.py           # write the file
    uv run python scripts/gen_deploy_contract.py --check   # exit 1 if the file is stale (CI test)

The deploy repo (rrbanda/alt-infra) reads this file from the exact pinned image
(/app/contracts/deploy-contract.json) and checks its config against it: env keys it sets, metric
names its alert rules use, the MCP tools Hermes' profiles allow, the export commands its init
containers and host jobs run. A rename here then fails alt-infra's deploy preflight, not
production. Schema v1 mirrors rrbanda/alt-backend's (schema_version, repo, images, path_in_image,
roles, env, secret_env, setup_secret_files, metrics) plus alt-agi extras: retired_env, mcp_tools,
export_commands, health, hermes_roles (the agent office's role profiles and the env they need).

Settings come from ``Settings.model_fields`` (static definitions, exactly what scripts/gen_docs.py
renders into AGENTS.md); metrics, direct env reads, MCP tool names, CLI commands and health
routes are read from the source with the AST. tests/contract/test_deploy_contract.py checks the
file against the running app (/metrics families, routes, TOOL_NAMES, CLI commands).
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "contracts" / "deploy-contract.json"
SCHEMA_VERSION = 1
PATH_IN_IMAGE = "/app/contracts/deploy-contract.json"
METRIC_TYPES = {"Counter": "counter", "Gauge": "gauge", "Histogram": "histogram", "Summary": "summary"}
FAMILY_TYPES = {"GaugeMetricFamily": "gauge", "CounterMetricFamily": "counter"}
SECRET_NAME = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD)")


def _parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text(), filename=str(path))


def _module_str_constants(tree: ast.Module) -> dict[str, str]:
    out: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    out[target.id] = node.value.value
    return out


# ── metrics ──────────────────────────────────────────────────────────────────


def _samples(name: str, kind: str) -> list[str]:
    """The series Prometheus exposes for a metric (prometheus_client conventions)."""
    if kind == "counter":
        base = name.removesuffix("_total")
        return [f"{base}_total", f"{base}_created"]
    if kind == "histogram":
        return [f"{name}_bucket", f"{name}_sum", f"{name}_count", f"{name}_created"]
    if kind == "summary":
        return [name, f"{name}_sum", f"{name}_count", f"{name}_created"]
    return [name]


def metrics() -> list[dict[str, Any]]:
    found: dict[str, str] = {}
    for node in ast.walk(_parse(ROOT / "alt_agi" / "observability.py")):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
            continue
        args = node.args
        if node.func.id == "_get_or_create" and len(args) >= 2 and isinstance(args[0], ast.Name):
            kind, name = METRIC_TYPES.get(args[0].id), args[1]
        elif node.func.id in FAMILY_TYPES and args:
            kind, name = FAMILY_TYPES[node.func.id], args[0]
        elif node.func.id in METRIC_TYPES and args:
            kind, name = METRIC_TYPES[node.func.id], args[0]
        else:
            continue
        if kind and isinstance(name, ast.Constant) and isinstance(name.value, str):
            found[name.value] = kind
    return [{"name": n, "type": t, "samples": _samples(n, t)} for n, t in sorted(found.items())]


# ── env ──────────────────────────────────────────────────────────────────────


def _env_names(name: str, field: Any) -> list[str]:
    alias = field.validation_alias
    choices = getattr(alias, "choices", None)
    if choices:
        return [str(c) for c in choices]
    if isinstance(alias, str):
        return [alias]
    return [f"ALT_AGI_{name}"]


def _json_default(field: Any) -> Any:
    from pydantic_core import PydanticUndefined  # noqa: PLC0415

    value = field.default
    if value is PydanticUndefined and field.default_factory is not None:
        value = field.default_factory()
    if value is PydanticUndefined:
        return None
    return value if isinstance(value, (str, int, float, bool)) or value is None else str(value)


def settings_env() -> dict[str, dict[str, Any]]:
    from pydantic import SecretStr  # noqa: PLC0415

    from alt_agi.config import Settings  # noqa: PLC0415

    env: dict[str, dict[str, Any]] = {}
    for name, field in Settings.model_fields.items():
        names = _env_names(name, field)
        secret = field.annotation is SecretStr or isinstance(field.default, SecretStr)
        entry: dict[str, Any] = {"source": "settings"}
        if secret:
            entry["secret"] = True
        else:
            entry["default"] = _json_default(field)
        env[names[0]] = entry
        for alias in names[1:]:
            env[alias] = {**entry, "alias_of": names[0]}
    return env


def direct_env() -> dict[str, dict[str, Any]]:
    """os.environ.get / os.getenv reads outside Settings (host-side tools shipped in the image)."""
    env: dict[str, dict[str, Any]] = {}
    for path in sorted((ROOT / "alt_agi").rglob("*.py")):
        if "engineer" in path.relative_to(ROOT / "alt_agi").parts:
            continue  # the engineer image has its own contract (contracts/engineer-deploy-contract.json)
        tree = _parse(path)
        consts = _module_str_constants(tree)
        rel = str(path.relative_to(ROOT))
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and node.args):
                continue
            f = node.func
            is_get = (
                isinstance(f, ast.Attribute)
                and f.attr in ("get", "getenv")
                and (
                    (isinstance(f.value, ast.Attribute) and f.value.attr == "environ")
                    or (isinstance(f.value, ast.Name) and f.value.id == "os" and f.attr == "getenv")
                )
            )
            if not is_get:
                continue
            arg = node.args[0]
            name = arg.value if isinstance(arg, ast.Constant) else consts.get(getattr(arg, "id", ""))
            if not isinstance(name, str) or not name.isupper():
                continue
            entry: dict[str, Any] = {"source": "direct", "read_in": rel}
            if SECRET_NAME.search(name):
                entry["secret"] = True
            env.setdefault(name, entry)
    return env


def retired_env() -> list[str]:
    from alt_agi.config.retired import RETIRED_ENV_VARS  # noqa: PLC0415

    return sorted(RETIRED_ENV_VARS)


# ── MCP tools, CLI commands, health routes ───────────────────────────────────


def mcp_tools() -> list[str]:
    for node in _parse(ROOT / "alt_agi" / "mcp_server" / "server.py").body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "TOOL_NAMES" for t in node.targets):
            return sorted(ast.literal_eval(node.value))
    raise SystemExit("TOOL_NAMES not found in alt_agi/mcp_server/server.py")


def export_commands() -> list[str]:
    """Every `alt-agi` CLI command (``python -m alt_agi <command>``)."""
    out: list[str] = []
    for node in _parse(ROOT / "alt_agi" / "cli.py").body:
        if not isinstance(node, ast.FunctionDef):
            continue
        for dec in node.decorator_list:
            if isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute) and dec.func.attr == "command":
                if dec.args and isinstance(dec.args[0], ast.Constant):
                    out.append(str(dec.args[0].value))
                else:
                    out.append(node.name.replace("_", "-"))
    return sorted(out)


def health() -> dict[str, Any]:
    paths = []
    for node in ast.walk(_parse(ROOT / "alt_agi" / "api" / "health.py")):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "get"
            and node.args
        ):
            arg = node.args[0]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and arg.value.startswith("/health"):
                paths.append(arg.value)
    return {"port": 8090, "liveness": "/health", "paths": sorted(set(paths)), "metrics": "/metrics"}


def hermes_roles() -> dict[str, Any]:
    """The agent office (spec 0002): one Hermes profile per role, exported by
    ``export-hermes-config`` to DEST/roles/<role>/, and the env each profile and the role-mode
    cron sync (``hermes-cron-sync --roles``) need from the deploy."""
    from alt_agi.agent_tier.roles import load_roles, profile_envs  # noqa: PLC0415
    from alt_agi.ops.hermes_cron import POTS_TOKEN_ENV  # noqa: PLC0415

    roles = load_roles()
    return {
        "export_dir": "roles/<role>",
        "files": ["config.yaml", "SOUL.md"],
        "mount": "/opt/data/profiles/<role>/",
        "roles": {
            r.name: {
                "principal": r.principal,
                "chat_principal": r.chat_servers.principal if r.chat_servers else None,
                "workspace_env": r.workspace_env,
                "profile_env": profile_envs(r),
                "chat": r.chat,
                "jobs": list(r.jobs),
                "pot_jobs": r.pot_jobs is not None,
            }
            for r in roles.values()
        },
        "sync_env": sorted({POTS_TOKEN_ENV, *(r.workspace_env for r in roles.values())}),
        "notes": {
            POTS_TOKEN_ENV: "a read-scoped principal with NO environments restriction (a restricted token "
            "silently sees fewer pots, and --prune would disable the others' jobs)",
            "chief": "its own class (ALT_AGI_CHIEF_PRINCIPALS, never an agent / role / copilot / worker principal "
            'or a producer): a token with exactly ["read"] and an environments list holding exactly one account '
            'environment (paper or live), optionally plus public, e.g. ["paper", "public"] — production refuses '
            "to start otherwise, so set it before deploying spec 0009. Production /mcp admits it; its office "
            "skills run in alt-agi's office run slot, which takes that environment",
            "holmesgpt": "production /mcp admits ALT_AGI_HOLMESGPT_PRINCIPALS for the get_ops_status and "
            "get_briefing (role sre) tools only; every other tool is refused server-side",
            "chat": "chat=actions (pm, coach) chats through the chat-slot principal (hermes-chat), writes behind "
            "Hermes' approvals; chat=read (chief, product; spec 0011) through the role's own chat reader "
            "(chat_principal) — one read server, no run, no write, no MATTERMOST_APPROVERS; chat=none never chats. "
            "Each chat token env (in profile_env) holds that chat principal's token, never the role's cron token",
            "chat_readers": "ALT_AGI_CHAT_READER_PRINCIPALS (default chief-chat,product-chat) is its own class: "
            "read-only, never a run, never an agent / chief / role / copilot / worker principal or a producer. "
            'Each needs an ALT_AGI_API_TOKENS entry with exactly ["read"] and an environments list holding exactly '
            'one account environment (paper or live), optionally plus public, e.g. ["paper", "public"] — an '
            "entry of another shape makes production refuse to start (no entry = that chat fails to "
            "authenticate, cron is unaffected). Production /mcp admits them. Put chief-chat in "
            "ALT_AGI_OWNER_PRINCIPALS (e.g. alt-ui,hermes-chat,chief-chat; with ALT_AGI_OWNER_PERSON_ID set, its "
            "account environment = the owner's pots') for @chief to read the owner's pots; product-chat is never "
            "an owner principal. ALT_AGI_CHIEF_CHAT_TOKEN / ALT_AGI_PRODUCT_CHAT_TOKEN in the Hermes pod hold "
            "these tokens; MATTERMOST_ALLOWED_USERS for the two bots = the owner",
            "switch": "hermes-cron-sync --roles reads every profile before writing (any unreadable profile "
            "= no write) and creates before it disables; mount the role profiles first. "
            "altagi-pot-reviews (+ altagi-pot-reviews-retry) is kept, for only the pots without a job of "
            "their own (no channel_id recorded yet, spec 0004), in the first stagger slot; per-pot jobs "
            "start one slot later; no fire crosses midnight ET",
            "API_SERVER_KEY": "every profile hermes-cron-sync reaches (the default, altagi-public and each role) "
            "needs API_SERVER_KEY (its own Hermes API key, read by Hermes, listed in each role's profile_env) set "
            "to the value of ALT_AGI_AGENT_API_KEY: the sync authenticates to all of them with that one key, and a "
            "different value means 401 and no write (spec 0013)",
        },
    }


def build() -> dict[str, Any]:
    env = {**direct_env(), **settings_env()}
    return {
        "schema_version": SCHEMA_VERSION,
        "repo": "rrbanda/alt-agi",
        "images": ["alt-agi"],
        "path_in_image": PATH_IN_IMAGE,
        "roles": ["alt-agi", "issue-filer"],
        "env": dict(sorted(env.items())),
        "secret_env": {},
        "setup_secret_files": [],
        "retired_env": retired_env(),
        "metrics": metrics(),
        "mcp_tools": mcp_tools(),
        "export_commands": export_commands(),
        "health": health(),
        "hermes_roles": hermes_roles(),
    }


def render() -> str:
    return json.dumps(build(), indent=2, sort_keys=False) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="exit 1 if the committed file is stale")
    args = ap.parse_args()
    os.environ.setdefault("ALT_AGI_ENVIRONMENT", "test")
    sys.path.insert(0, str(ROOT))
    new = render()
    if args.check:
        if not OUT.exists() or OUT.read_text() != new:
            print(
                "contracts/deploy-contract.json is stale: run uv run python scripts/gen_deploy_contract.py",
                file=sys.stderr,
            )
            return 1
        print("deploy contract up to date")
        return 0
    OUT.write_text(new)
    print(f"wrote {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
