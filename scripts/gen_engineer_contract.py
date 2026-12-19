"""Generate (or check) contracts/engineer-deploy-contract.json — the deploy contract of the
``ghcr.io/rrbanda/alt-agi-engineer`` image, shipped inside it at /app/contracts/deploy-contract.json.

    uv run python scripts/gen_engineer_contract.py           # write the file
    uv run python scripts/gen_engineer_contract.py --check   # exit 1 if stale (CI test)

Schema v1 like the main image's (schema_version, repo, images, path_in_image, roles, env,
secret_env, setup_secret_files, metrics) plus: mounts, entrypoints, schedule, pi. Everything comes
from alt_agi/engineer/config.py (ENV_SPEC, MOUNTS, ENTRYPOINTS), engineer/schedule.toml and the
pinned engineer/package.json — stdlib only, deterministic.
"""

from __future__ import annotations

import argparse
import json
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "contracts" / "engineer-deploy-contract.json"


def build() -> dict:
    sys.path.insert(0, str(ROOT))
    from alt_agi.engineer import config  # noqa: PLC0415

    env = {}
    for name, (default, secret, desc) in sorted(config.ENV_SPEC.items()):
        entry: dict = {"source": "direct", "description": desc}
        if secret:
            entry["secret"] = True
        elif default is not None:
            entry["default"] = default
        else:
            entry["required"] = True
        env[name] = entry
    schedule = tomllib.loads((ROOT / "engineer" / "schedule.toml").read_text())
    pkg = json.loads((ROOT / "engineer" / "package.json").read_text())
    return {
        "schema_version": 1,
        "repo": "rrbanda/alt-agi",
        "images": ["alt-agi-engineer"],
        "path_in_image": "/app/contracts/deploy-contract.json",
        "roles": ["engineer", "mint"],
        "env": env,
        "secret_env": {},
        "setup_secret_files": [],
        "metrics": [],
        "mounts": {p: {"mode": m, "written_by": w, "description": d} for p, (m, w, d) in config.MOUNTS.items()},
        "entrypoints": config.ENTRYPOINTS,
        "schedule": {"timezone": schedule["timezone"], "jobs": schedule["job"]},
        "pi": {
            "package": "@mariozechner/pi-coding-agent",
            "version": pkg["dependencies"]["@mariozechner/pi-coding-agent"],
        },
        "github": {
            "repo": config.REPO,
            "branch_prefix": config.BRANCH_PREFIX,
            "pr_label": config.PR_LABEL,
            "issue_labels": list(config.FIX_LABELS),
            "max_open_agent_prs": config.MAX_OPEN_AGENT_PRS,
        },
    }


def render() -> str:
    return json.dumps(build(), indent=2) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    new = render()
    if args.check:
        if not OUT.exists() or OUT.read_text() != new:
            print(
                "contracts/engineer-deploy-contract.json is stale: run scripts/gen_engineer_contract.py",
                file=sys.stderr,
            )
            return 1
        print("engineer contract up to date")
        return 0
    OUT.write_text(new)
    print(f"wrote {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
