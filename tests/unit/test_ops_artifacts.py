"""App-owned ops artifacts alt-infra exports from the pinned image (alt-agi is source only)."""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import yaml
from click.testing import CliRunner

from alt_agi.cli import cli
from alt_agi.ops import artifacts

ROOT = Path(__file__).resolve().parents[2]


def test_export_alert_rules_writes_the_repo_rule_file(tmp_path: Path):
    result = CliRunner().invoke(cli, ["export-alert-rules", str(tmp_path / "out")])
    assert result.exit_code == 0, result.output
    out = tmp_path / "out" / "alt-agi.rules.yml"
    assert out.read_bytes() == (ROOT / "deploy" / "alerts" / "alt-agi.rules.yml").read_bytes()
    assert yaml.safe_load(out.read_text())["groups"]


def test_export_issue_filer_is_a_standalone_stdlib_script(tmp_path: Path):
    result = CliRunner().invoke(cli, ["export-issue-filer", str(tmp_path)])
    assert result.exit_code == 0, result.output
    script = tmp_path / "file_agent_issues.py"
    assert script.stat().st_mode & 0o111
    tree = ast.parse(script.read_text())
    imported = {n.names[0].name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import)}
    imported |= {(n.module or "").split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert not imported - sys.stdlib_module_names, imported - sys.stdlib_module_names  # host needs no deps
    # runs isolated from the repo (-I: no cwd / site-packages on the path)
    run = subprocess.run([sys.executable, "-I", str(script), "--help"], capture_output=True, text=True, cwd=tmp_path)
    assert run.returncode == 0 and "--repo" in run.stdout


def test_file_agent_issues_cli_passes_arguments_through(monkeypatch):
    from alt_agi.ops import issue_filer  # noqa: PLC0415

    seen: dict[str, list[str]] = {}

    def fake_main(argv):
        seen["argv"] = argv
        return 0

    monkeypatch.setattr(issue_filer, "main", fake_main)
    result = CliRunner().invoke(cli, ["file-agent-issues", "--repo", "rrbanda/alt-agi", "--dry-run"])
    assert result.exit_code == 0, result.output
    assert seen["argv"] == ["--repo", "rrbanda/alt-agi", "--dry-run"]


def test_deprecated_script_path_still_runs():
    run = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "file_agent_issues.py"), "--help"], capture_output=True, text=True
    )
    assert run.returncode == 0 and "--repo" in run.stdout
