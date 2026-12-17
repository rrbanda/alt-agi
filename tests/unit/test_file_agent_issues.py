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
    def __init__(self, existing=None, issue_state=("CLOSED", "COMPLETED"), escalations=None, stored_issue=None):
        self.posts: list[tuple[str, dict]] = []
        self.gh_calls: list[list[str]] = []
        self.existing = existing or []
        self.issue_state = issue_state
        self.escalations = escalations or {"enabled": True, "items": [_item()]}
        self.stored_issue = stored_issue or {"issue_url": "https://github.com/o/r/issues/9", "issue_number": 9,
                                             "state": "open"}

    def api(self, base, token, method, path, body=None, params=None):
        assert token == TOKEN
        if method == "GET" and path == "/v1/agent/findings/escalations":
            return self.escalations
        if method == "GET" and path == "/v1/agent/findings":
            return {"items": [{"finding_id": "fnd_old"}]}
        if method == "GET" and path == "/v1/agent/findings/fnd_old":
            return {"issue": self.stored_issue}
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
            repo = args[args.index("--repo") + 1]
            return json.dumps({"number": int(args[2]), "url": f"https://github.com/{repo}/issues/{args[2]}",
                               "state": self.issue_state[0], "stateReason": self.issue_state[1]})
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
    assert ("/v1/agent/findings/fnd_old/issue-state",
            {"state": "closed", "state_reason": "completed", "issue_url": "https://github.com/o/r/issues/9"}) in world.posts
    view = next(c for c in world.gh_calls if c[:2] == ["issue", "view"])
    assert view[2] == "9" and view[view.index("--repo") + 1] == "o/r"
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


def test_files_only_the_servers_list_and_never_more_than_remaining(mod, monkeypatch, capsys):
    items = [_item("fnd_abc"), _item("fnd_abc")]
    world = FakeWorld(escalations={"enabled": True, "items": items, "remaining_today": 1, "max_per_day": 3,
                                   "filed_today": 2, "held_by_daily_cap": 4, "held_by_record_cap": 1})
    assert _run(mod, monkeypatch, world) == 0
    filed = [p for p, _ in world.posts if p.endswith("/issue-filed")]
    assert filed == ["/v1/agent/findings/fnd_abc/issue-filed"]
    assert "5 eligible finding(s) held by the escalation caps" in capsys.readouterr().out


@pytest.mark.parametrize("stored", [
    {"issue_url": "https://github.com/o/r/issues/9", "issue_number": 10, "state": "open"},       # number mismatch
    {"issue_url": "https://github.com/evil/other/issues/9", "issue_number": 9, "state": "open"},  # other repo
    {"issue_url": "https://example.com/o/r/issues/9", "issue_number": 9, "state": "open"},        # not GitHub
    {"issue_url": "", "issue_number": 9, "state": "open"},                                       # missing
])
def test_state_sync_uses_stored_url_and_skips_mismatches(mod, monkeypatch, capsys, stored):
    world = FakeWorld(escalations={"enabled": True, "items": []}, stored_issue=stored)
    assert _run(mod, monkeypatch, world) == 0
    assert not any(c[:2] == ["issue", "view"] for c in world.gh_calls)
    assert not any(p.endswith("/issue-state") for p, _ in world.posts)
    assert "skip fnd_old" in capsys.readouterr().err


def test_state_sync_skips_when_gh_returns_a_different_issue(mod, monkeypatch, capsys):
    world = FakeWorld(escalations={"enabled": True, "items": []})
    real_gh = world.gh

    def gh(args, stdin=None):
        if args[:2] == ["issue", "view"]:
            return json.dumps({"number": 99, "url": "https://github.com/o/r/issues/99", "state": "CLOSED",
                               "stateReason": "COMPLETED"})
        return real_gh(args, stdin)
    world.gh = gh
    assert _run(mod, monkeypatch, world) == 0
    assert not any(p.endswith("/issue-state") for p, _ in world.posts)
    assert "different issue" in capsys.readouterr().err


def test_parse_issue_url(mod):
    assert mod.parse_issue_url("https://github.com/o/r/issues/12") == ("o/r", 12)
    assert mod.parse_issue_url("https://github.com/o/r/issues/12/extra") is None
    assert mod.parse_issue_url("https://github.com/o/r/pull/12") is None


def test_one_failing_item_does_not_stop_the_run_and_exits_non_zero(mod, monkeypatch, capsys):
    items = [_item("fnd_bad"), _item("fnd_abc")]
    items[0]["marker"] = "<!-- alt-agi-finding: fnd_bad -->"
    world = FakeWorld(escalations={"enabled": True, "items": items})
    real_gh = world.gh

    def gh(args, stdin=None):
        if args[:2] == ["issue", "list"] and "fnd_bad in:body" in args:
            raise RuntimeError("gh issue list failed: HTTP 502")
        if args[:2] == ["issue", "view"]:
            raise RuntimeError("gh issue view failed: not found")
        return real_gh(args, stdin)
    world.gh = gh
    assert _run(mod, monkeypatch, world) == 1
    assert [p for p, _ in world.posts] == ["/v1/agent/findings/fnd_abc/issue-filed"]   # kept going
    err = capsys.readouterr()
    assert "error: fnd_bad: gh issue list failed" in err.err and "error: fnd_old: gh issue view failed" in err.err
    assert "1 filed/linked, 0 state change(s) synced, 2 failed" in err.out
    assert TOKEN not in err.out + err.err
