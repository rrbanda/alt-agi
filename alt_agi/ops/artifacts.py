"""App-owned operational artifacts shipped in the image, exported for alt-infra.

alt-agi is source code only; alt-infra runs it. Content alt-agi owns but alt-infra deploys
(the Prometheus rules, the host-side issue filer) ships inside the image and is exported from
the PINNED image, so alt-infra never keeps a hand-copied version that can drift.
"""

from __future__ import annotations

import shutil
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]  # repo root / the image's /app
ALERT_RULES = _ROOT / "deploy" / "alerts" / "alt-agi.rules.yml"
ISSUE_FILER = Path(__file__).resolve().with_name("issue_filer.py")


def export_alert_rules(dest: Path) -> Path:
    """Write ``dest/alt-agi.rules.yml`` (the Prometheus rule file alt-infra mounts)."""
    dest.mkdir(parents=True, exist_ok=True)
    out = dest / ALERT_RULES.name
    shutil.copyfile(ALERT_RULES, out)
    return out


def export_issue_filer(dest: Path) -> Path:
    """Write ``dest/file_agent_issues.py``: the stdlib-only host filer (run with the host's gh)."""
    dest.mkdir(parents=True, exist_ok=True)
    out = dest / "file_agent_issues.py"
    shutil.copyfile(ISSUE_FILER, out)
    out.chmod(0o755)
    return out
