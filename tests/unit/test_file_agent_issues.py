"""scripts/file_agent_issues.py — host-side gh filer: idempotent, never prints the token."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "file_agent_issues.py"
TOKEN = "filer-secret-token-do-not-print"


@pytest.fixture
def mod():
    spec = importlib.util.spec_from_file_location("file_agent_issues", SCRIPT)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _item(fid="fnd_abc"):
    return {"finding_id": fid, "title": "[agent-finding][high] gap: wrong sign", "body": f"<!-- alt-agi-finding: {fid} -->\nbody",
            "labels": ["agent-finding", "severity:high"], "marker": f"<!-- alt-agi-finding: {fid} -->"}


class FakeWorld:
    def __init__(self, existing=None, issue_state=("CLOSED", "COMPLETED")):
        self.posts: list[tuple[str, dict]] = []
        self.gh_calls: list[list[str]] = []
        self.existing = existing or []
        self.issue_state = issue_state

    def api(self, base, token, method, path, body=None, params=None):
        assert token == TOKEN
        if method == "GET" and path == "/v1/agent/findings/escalations":
            return {"enabled": True, "items": [_item()]}
        if method == "GET" and path == "/v1/agent/findings":
            return {"items": [{"finding_id": "fnd_old"}]}
        if method == "GET" and path == "/v1/agent/findings/fnd_old":
            return {"issue": {"issue_number": 9, "state": "open"}}
        self.posts.append((path, body))
        return {"created": True}

    def gh(self, args, stdin=None):
        self.gh_calls.append(args)
        if args[:2] == ["issue", "list"]:
            return json.dumps(self.existing)
        if args[:2] == ["issue", "create"]:
            assert stdin.startswith("<!-- alt-agi-finding: fnd_abc -->")
            return "https://github.com/o/r/issues/17\n"
        if args[:2] == ["issue", "view"]:
            return json.dumps({"state": self.issue_state[0], "stateReason": self.issue_state[1]})
        if args[:2] == ["label", "create"]:
            raise RuntimeError("gh label create failed: label already exists")
        raise AssertionError(args)


def _run(mod, monkeypatch, world, *extra):
    monkeypatch.setenv("ALT_AGI_ISSUE_FILER_TOKEN", TOKEN)
    monkeypatch.setattr(mod, "_api", world.api)
    monkeypatch.setattr(mod, "_gh", world.gh)
    return mod.main(["--repo", "o/r", "--url", "http://alt-agi:8090", *extra])


def test_creates_issue_with_labels_and_posts_back(mod, monkeypatch, capsys):
    world = FakeWorld()
    assert _run(mod, monkeypatch, world) == 0
    create = next(c for c in world.gh_calls if c[:2] == ["issue", "create"])
    assert create[create.index("--repo") + 1] == "o/r"
    assert [create[i + 1] for i, a in enumerate(create) if a == "--label"] == ["agent-finding", "severity:high"]
    assert ("/v1/agent/findings/fnd_abc/issue-filed",
            {"issue_url": "https://github.com/o/r/issues/17", "issue_number": 17}) in world.posts
    assert ("/v1/agent/findings/fnd_old/issue-state", {"state": "closed", "state_reason": "completed"}) in world.posts
    out = capsys.readouterr()
    assert TOKEN not in out.out + out.err


def test_existing_issue_with_marker_is_linked_not_recreated(mod, monkeypatch):
    world = FakeWorld(existing=[{"number": 5, "url": "https://github.com/o/r/issues/5",
                                 "body": "x <!-- alt-agi-finding: fnd_abc --> y"},
                                {"number": 6, "url": "https://github.com/o/r/issues/6", "body": "mentions fnd_abc"}])
    assert _run(mod, monkeypatch, world) == 0
    assert not any(c[:2] == ["issue", "create"] for c in world.gh_calls)
    assert ("/v1/agent/findings/fnd_abc/issue-filed",
            {"issue_url": "https://github.com/o/r/issues/5", "issue_number": 5}) in world.posts


def test_dry_run_changes_nothing_and_errors_hide_token(mod, monkeypatch, capsys):
    world = FakeWorld()
    assert _run(mod, monkeypatch, world, "--dry-run") == 0
    assert world.posts == [] and not any(c[:2] == ["issue", "create"] for c in world.gh_calls)

    def boom(*_a, **_k):
        raise mod.ApiError("alt-agi GET /v1/agent/findings/escalations -> HTTP 403: forbidden")
    monkeypatch.setattr(mod, "_api", boom)
    assert mod.main(["--repo", "o/r"]) == 1
    out = capsys.readouterr()
    assert "HTTP 403" in out.err and TOKEN not in out.out + out.err


def test_requires_token_and_repo(mod, monkeypatch):
    monkeypatch.delenv("ALT_AGI_ISSUE_FILER_TOKEN", raising=False)
    assert mod.main(["--repo", "o/r"]) == 2
    monkeypatch.setenv("ALT_AGI_ISSUE_FILER_TOKEN", TOKEN)
    assert mod.main(["--repo", "not a repo"]) == 2
