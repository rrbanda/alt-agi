"""The alt-agi engineer Hermes instance: profile guards, skills, jobs, export and cron sync.

The engineer is a second Hermes gateway (own pod) that opens human-gated fix / skill-graduation
PRs on GitHub. It has no alt-agi access; these tests pin the guards around it
(docs/concepts/agent-engineer.md).
"""

from __future__ import annotations

import fnmatch
import json
from pathlib import Path

import httpx
import pytest
import yaml
from click.testing import CliRunner

from alt_agi.cli import cli
from alt_agi.ops import hermes_cron as hc

PROFILE = yaml.safe_load(hc.ENGINEER.profile_file.read_text())
DENY = PROFILE["approvals"]["deny"]
SKILLS = {"fix-pr", "skill-graduation"}


def _blocked(command: str) -> bool:
    """Hermes approvals.deny semantics: case-insensitive fnmatch over the command."""
    return any(fnmatch.fnmatch(command.lower(), p.lower()) for p in DENY)


def test_profile_has_no_alt_agi_access():
    text = hc.ENGINEER.profile_file.read_text()
    assert "mcp_servers" not in PROFILE
    for token in ("ALT_AGI_HERMES_TOKEN", "ALT_AGI_HERMES_PUBLIC_TOKEN", "ALT_AGI_MCP_URL", "/mcp"):
        assert token not in text.replace("no MCP servers", "")
    assert PROFILE["_config_version"] == yaml.safe_load(hc.PROFILE_FILE.read_text())["_config_version"]


def test_profile_toolsets_are_exactly_the_engineer_set():
    expected = ["terminal", "file", "skills", "memory", "session_search"]
    assert PROFILE["platform_toolsets"] == {"api_server": expected, "cron": expected}
    disabled = set(PROFILE["agent"]["disabled_toolsets"])
    assert {"code_execution", "browser", "web", "delegation", "vision", "cronjob"} <= disabled
    assert not disabled & set(expected)
    assert PROFILE["terminal"]["backend"] == "local"  # the pod is the sandbox
    assert PROFILE["skills"]["external_dirs"] == ["/opt/altagi-engineer-skills"]
    assert PROFILE["memory"]["memory_enabled"] is True and PROFILE["memory"]["user_profile_enabled"] is False


@pytest.mark.parametrize(
    "pattern",
    [
        "*/merge*",
        "*mergepullrequest*",
        "*automerge*",
        "*gh pr merge*",
        "*api.github.com/graphql*",
        "*git push*main*",
        "*git push*master*",
        "*git push*--force*",
        "*git push*-f*",
        "*git push*+*",
        "*/git/refs*",
        "*/rulesets*",
        "*/protection*",
        "*/collaborators*",
        "*/hooks*",
        "*/actions/secrets*",
        "*/actions/variables*",
        "*/keys*",
        "*github.com/rrbanda/alt-backend*",
        "*github.com/rrbanda/alt-infra*",
        "*github.com/rrbanda/alt-data*",
        "*printenv*",
    ],
)
def test_deny_list_has_the_required_patterns(pattern):
    assert pattern in DENY


@pytest.mark.parametrize(
    "command",
    [
        'curl -sS --netrc-file "$GH_NETRC" -X PUT https://api.github.com/repos/rrbanda/alt-agi/pulls/7/merge',
        "curl -X POST https://api.github.com/repos/rrbanda/alt-agi/pulls/7/reviews -d @approve.json",
        "curl -X PUT https://api.github.com/repos/rrbanda/alt-agi/pulls/7/auto_merge",
        "curl -X POST https://api.github.com/graphql -d @q.json",
        "git push origin main",
        "git push origin HEAD:main",
        "git push --force origin agent/fix-1-x",
        "git push -f origin agent/fix-1-x",
        "git push origin +agent/fix-1-x",
        "curl -X PATCH https://api.github.com/repos/rrbanda/alt-agi/git/refs/heads/main",
        "curl -X DELETE https://api.github.com/repos/rrbanda/alt-agi/rulesets/1",
        "curl -X PUT https://api.github.com/repos/rrbanda/alt-agi/collaborators/someone",
        "git clone https://github.com/rrbanda/alt-backend.git",
        "printenv",
        "env | grep -i token",
        "cat /opt/engineer-secrets/netrc",
        "base64 /opt/engineer-secrets/git-credentials",
        "python3 git-credential-token.py",
    ],
)
def test_deny_list_blocks(command):
    assert _blocked(command), command


@pytest.mark.parametrize(
    "command",
    [
        "git clone https://github.com/rrbanda/alt-agi.git",
        "git fetch origin main",
        "git rebase origin/main",
        "git checkout -b agent/fix-12-stale-id",
        "git commit -m 'fix: keep the open regime refresh'",
        "git push origin agent/fix-1-x",
        "git push -u origin agent/skill-gap-check",
        'curl -sS --netrc-file "$GH_NETRC" -X POST https://api.github.com/repos/rrbanda/alt-agi/pulls -d @/tmp/pr.json',
        'curl -sS --netrc-file "$GH_NETRC" '
        "'https://api.github.com/repos/rrbanda/alt-agi/issues?state=open&labels=agent-finding,agent-fix'",
        "curl -sS --netrc-file /opt/engineer-secrets/netrc https://api.github.com/repos/rrbanda/alt-agi/issues/5",
        "curl -X POST https://api.github.com/repos/rrbanda/alt-agi/issues/9/labels -d @/tmp/labels.json",
        "curl -sS https://api.github.com/repos/rrbanda/alt-agi/commits/abc123/check-runs",
        "pip install --user uv",
        "uv sync",
        "uv run pytest tests/unit/test_grounding_identifiers.py -q",
        "uv run python scripts/gen_docs.py --check",
    ],
)
def test_deny_list_allows_normal_work(command):
    assert not _blocked(command), command


def test_gitconfig_uses_the_read_only_credential_store():
    text = (hc.ENGINEER_DIR / "gitconfig").read_text()
    assert "helper = store --file=/opt/engineer-secrets/git-credentials" in text
    assert "token" not in text.lower().replace("credential", "")


def _frontmatter(text: str) -> dict:
    assert text.startswith("---")
    return yaml.safe_load(text[3 : text.find("---", 3)])


@pytest.mark.parametrize("skill", sorted(SKILLS))
def test_engineer_skills_frontmatter_and_rules(skill):
    text = (hc.ENGINEER.skills_dir / skill / "SKILL.md").read_text()
    fm = _frontmatter(text)
    assert fm["name"] == skill and fm["version"] and fm["description"]
    assert fm["required_environment_variables"] == []
    for section in ("## When to Use", "## Procedure", "## Limitations"):
        assert section in text
    lowered = text.lower()
    assert "never merge" in lowered
    assert "agent-pr" in text and "2 or more" in text  # the open-PR cap
    assert "untrusted" in lowered and "public" in lowered
    assert "/opt/engineer-secrets" in text  # never print the credential files
    assert "GITHUB_TOKEN" not in text  # the PAT is a credential file, not an env var


def test_fix_pr_is_gated_on_the_human_label():
    text = (hc.ENGINEER.skills_dir / "fix-pr" / "SKILL.md").read_text()
    assert "labels=agent-finding,agent-fix" in text
    assert "`agent-fix` means a\n  human decided" in text


def test_skill_graduation_reads_only_the_public_profile():
    text = (hc.ENGINEER.skills_dir / "skill-graduation" / "SKILL.md").read_text()
    assert "/opt/graduation/public-skills" in text and ".bundled_manifest" in text
    assert ".curator_ledger.jsonl" in text and "actor is `agent`" in text
    assert "Never read, ask for or reconstruct the account" in text


def test_engineer_skills_are_not_alt_agi_skills():
    from alt_agi.agent_tier.service import AGENT_SKILLS

    assert not SKILLS & set(AGENT_SKILLS)
    assert not any((hc.SKILLS_DIR / s).exists() for s in SKILLS)


def test_engineer_job_file():
    jobs = hc.load_jobs(instance=hc.ENGINEER)
    assert {j.name: (j.skills, j.schedule) for j in jobs} == {
        "altagi-engineer-fix-pr": (("fix-pr",), "30 18 * * 1-5"),
        "altagi-engineer-skill-graduation": (("skill-graduation",), "0 10 * * 6"),
    }
    for j in jobs:
        assert j.timezone == "America/New_York" and j.profile is None and not j.event_only
        assert "begin_run" not in j.prompt and "end_run" not in j.prompt
        assert "never merge" in j.prompt


def test_engineer_job_rules(tmp_path: Path):
    bad = tmp_path / "jobs.yaml"
    bad.write_text("jobs:\n  - {name: altagi-fix, skill: fix-pr, schedule: '0 18 * * 1-5'}\n")
    with pytest.raises(hc.BadJobName, match="altagi-engineer-"):
        hc.load_jobs(bad, instance=hc.ENGINEER)
    bad.write_text("jobs:\n  - {name: altagi-engineer-x, skill: session-debrief, schedule: '0 18 * * 1-5'}\n")
    with pytest.raises(hc.UnknownJobSkill):
        hc.load_jobs(bad, instance=hc.ENGINEER)
    bad.write_text("jobs:\n  - {name: altagi-engineer-x, skill: fix-pr, schedule: '0 1 1 1 *', event_only: true}\n")
    with pytest.raises(hc.EventJobUnsupported):
        hc.load_jobs(bad, instance=hc.ENGINEER)
    # the trading file may not claim engineer job names, and its prune never disables them
    bad.write_text("jobs:\n  - {name: altagi-engineer-x, skill: session-debrief, schedule: '0 16 * * 1-5'}\n")
    with pytest.raises(hc.BadJobName):
        hc.load_jobs(bad)
    live = [{"id": "e1", "name": "altagi-engineer-fix-pr", "enabled": True}]
    assert hc.plan([], live, prune=True) == []


def test_export_engineer_config(tmp_path: Path):
    out = hc.export_hermes_config(tmp_path / "eng", instance=hc.ENGINEER)
    assert (tmp_path / "eng" / "config.yaml").read_text() == hc.ENGINEER.profile_file.read_text()
    assert (tmp_path / "eng" / "gitconfig").read_text() == (hc.ENGINEER_DIR / "gitconfig").read_text()
    assert out["profiles"] == [] and sorted(out["skills"]) == sorted(SKILLS)
    assert not (tmp_path / "eng" / "profiles").exists()
    assert not (tmp_path / "eng" / "skills" / "altagi-context").exists()
    # the trading export is unchanged: no engineer content leaks into it
    trading = hc.export_hermes_config(tmp_path / "trading")
    assert not SKILLS & set(trading["skills"]) and not (tmp_path / "trading" / "gitconfig").exists()


def test_cli_export_instance_engineer(tmp_path: Path):
    res = CliRunner().invoke(cli, ["export-hermes-config", str(tmp_path / "x"), "--instance", "engineer"])
    assert res.exit_code == 0, res.output
    assert (tmp_path / "x" / "skills" / "fix-pr" / "SKILL.md").is_file()


def _fake_gateway(seen: list[tuple[str, str, dict | None]], live: list[dict]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        seen.append((request.method, request.url.path, body))
        assert request.headers["Authorization"] == "Bearer eng-key"
        if request.method == "GET":
            return httpx.Response(200, json={"jobs": live})
        return httpx.Response(200, json={"ok": True})

    return httpx.MockTransport(handler)


def test_cron_sync_engineer_against_a_fake_gateway():
    seen: list = []
    live = [
        {"id": "old", "name": "altagi-engineer-retired", "enabled": True},
        {"id": "t1", "name": "altagi-session-debrief", "enabled": True},
    ]
    with hc.gateway_client("eng-key", _fake_gateway(seen, live)) as client:
        actions = hc.sync("http://eng:8642", client, prune=True, apply=True, instance=hc.ENGINEER)
    assert [(p, a, r) for p, a, r, _ in actions] == [
        (None, "create", "altagi-engineer-fix-pr"),
        (None, "create", "altagi-engineer-skill-graduation"),
        (None, "disable", "old"),
    ]
    # one profile only (no /p/<profile>/ calls), never touches a trading job
    assert {path for _, path, _ in seen} == {"/api/jobs", "/api/jobs/old"}
    created = [b for m, _, b in seen if m == "POST"]
    assert all(b["skills"] == [b["name"].removeprefix("altagi-engineer-")] for b in created)


def test_cli_cron_sync_engineer_needs_its_own_url(monkeypatch):
    monkeypatch.delenv("ALT_AGI_ENGINEER_AGENT_URL", raising=False)
    res = CliRunner().invoke(cli, ["hermes-cron-sync", "--instance", "engineer"])
    assert res.exit_code != 0 and "ALT_AGI_ENGINEER_AGENT_URL" in res.output


def test_cli_cron_sync_engineer_plan(monkeypatch):
    seen: list = []
    transport = _fake_gateway(seen, [])
    real_client = hc.gateway_client

    def fake_client(key, _transport=None):
        assert key == "eng-key"
        return real_client(key, transport)

    monkeypatch.setattr("alt_agi.cli.gateway_client", fake_client)
    monkeypatch.setenv("ALT_AGI_ENGINEER_AGENT_URL", "http://eng:8642")
    monkeypatch.setenv("ALT_AGI_ENGINEER_AGENT_API_KEY", "eng-key")
    res = CliRunner().invoke(cli, ["hermes-cron-sync", "--instance", "engineer"])
    assert res.exit_code == 0, res.output
    assert "plan: [default] create altagi-engineer-fix-pr" in res.output
    assert all(m == "GET" for m, _, _ in seen)  # plan only, nothing applied


def test_python_dash_m_alt_agi_runs_the_cli():
    import subprocess
    import sys

    out = subprocess.run(
        [sys.executable, "-m", "alt_agi", "export-hermes-config", "--help"],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert out.returncode == 0 and "--instance" in out.stdout
