#!/usr/bin/env python3
"""DEPRECATED path, kept for hosts that still fetch this file from git.

The issue filer lives in ``alt_agi/ops/issue_filer.py`` (standard library only). Deployments
extract it from the pinned image with ``python -m alt_agi export-issue-filer DEST``, and an
alt-agi environment runs ``python -m alt_agi file-agent-issues``. This shim runs the module
from a git checkout.
"""

import runpy
from pathlib import Path

if __name__ == "__main__":
    runpy.run_path(str(Path(__file__).resolve().parents[1] / "alt_agi" / "ops" / "issue_filer.py"), run_name="__main__")
