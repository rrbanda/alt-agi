"""alt-agi is source code only: deployment lives in rrbanda/alt-infra. Fails if deploy-shaped
files come back (compose for production, kube/ansible/launchd, DB init SQL, host scripts that
deploy or restart the stack)."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SKIP = {
    ".git",
    ".venv",
    ".claude",
    "node_modules",
    "site",
    "__pycache__",
    ".mypy_cache",
    ".ruff_cache",
    ".pytest_cache",
    "vendor",
}


def _files():
    for path in ROOT.rglob("*"):
        if path.is_file() and not SKIP & set(path.relative_to(ROOT).parts):
            yield path


def test_no_production_deploy_files():
    rel = {str(p.relative_to(ROOT)) for p in _files()}
    forbidden = [r for r in rel if re.fullmatch(r"(docker-)?compose(\.prod.*)?\.ya?ml", r)]
    forbidden += [r for r in rel if r.split("/")[0] in {"ansible", "kube", "k8s", "helm", "postgres-init", "host"}]
    forbidden += [r for r in rel if r.endswith(".plist") or r.endswith(".plist.j2")]
    assert not forbidden, f"deployment belongs in rrbanda/alt-infra: {sorted(forbidden)}"


def test_no_host_scripts_that_deploy_or_restart_the_stack():
    pattern = re.compile(r"podman\s+kube\s+play|ansible-playbook|launchctl\s+(load|bootstrap|kickstart)")
    offenders = []
    for path in _files():
        if path.suffix in {".sh", ".py", ".bash"} and "tests" not in path.relative_to(ROOT).parts:
            if pattern.search(path.read_text(errors="ignore")):
                offenders.append(str(path.relative_to(ROOT)))
    assert not offenders, f"host deploy/restart scripts belong in rrbanda/alt-infra: {offenders}"


def test_no_dev_or_deploy_runtime_files_in_the_app_repo():
    """Dev compose, deployment docs, deployment smoke tests and host-job shims live in
    rrbanda/alt-infra (dev/alt-agi/, ops/, scripts/smoke_test.sh, host/alt-agi/issue-filer/)."""
    for rel in ("compose.yaml", "compose.dev.yaml", "docker-compose.yml", "docs/deployment",
                "scripts/smoke_test.sh", "scripts/file_agent_issues.py", "postgres-init"):
        assert not (ROOT / rel).exists(), rel
