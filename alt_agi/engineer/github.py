"""The engineer's GitHub client: an allowlist, not a general client.

It can list issues and PRs, open a PR and add labels on ENGINEER_REPO, and on ENGINEER_STRATEGY_REPO for the
Strategy Lab's implement-strategy task (spec 0017) — nothing else. A merge,
review, approval, auto-merge, GraphQL, ref update, settings call or any other repository is refused
before a request is made (:class:`SafetyError`). Auth: the 1-hour App installation token from the
netrc the mint sidecar writes (never an env var, never logged).
"""

from __future__ import annotations

import json
import netrc
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from alt_agi.engineer import config

_REPO_PATH = f"/repos/{config.REPO}"
REPOS = (config.REPO, config.STRATEGY_REPO)


def _allowed_for(repo_path: str) -> tuple[tuple[str, re.Pattern[str]], ...]:
    return (
        ("GET", re.compile(rf"^{re.escape(repo_path)}/issues$")),
        ("GET", re.compile(rf"^{re.escape(repo_path)}/pulls$")),
        ("POST", re.compile(rf"^{re.escape(repo_path)}/pulls$")),
        ("POST", re.compile(rf"^{re.escape(repo_path)}/issues/\d+/labels$")),
        # status comments on the handoff issue the runner is working on (runner-written templates,
        # never Pi text verbatim; alt-infra's bridge mirrors them into Mattermost #engineering)
        ("POST", re.compile(rf"^{re.escape(repo_path)}/issues/\d+/comments$")),
    )


_ALLOWED: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    rule for repo in dict.fromkeys(REPOS) for rule in _allowed_for(f"/repos/{repo}")
)


class SafetyError(RuntimeError):
    """A request outside the engineer's allowlist (merge, review, another repo, ...)."""


class RequestRefused(SafetyError):
    def __init__(self, method: str, path: str) -> None:
        super().__init__(f"engineer GitHub client refuses {method} {path}")


class BranchRefused(SafetyError):
    def __init__(self, branch: str) -> None:
        super().__init__(f"refusing branch {branch!r}: only {config.BRANCH_PREFIX}<lowercase name> branches")


class NoToken(RuntimeError):
    def __init__(self, path: Path) -> None:
        super().__init__(f"no api.github.com token in {path}")


def check_allowed(method: str, path: str) -> None:
    if not any(method == m and pattern.match(path) for m, pattern in _ALLOWED):
        raise RequestRefused(method, path)


Transport = Callable[[str, str, dict[str, Any] | None, dict[str, str]], Any]


def token_from_netrc(path: Path) -> str:
    auth = netrc.netrc(str(path)).authenticators("api.github.com")
    if not auth or not auth[2]:
        raise NoToken(path)
    return auth[2]


def _urllib_transport(method: str, url: str, body: dict[str, Any] | None, headers: dict[str, str]) -> Any:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as resp:  # fixed https://api.github.com
        return json.load(resp)


class GitHub:
    def __init__(self, token: str, transport: Transport | None = None, repo: str = config.REPO) -> None:
        if repo not in REPOS:
            raise RequestRefused("REPO", repo)
        self._token = token
        self._transport = transport or _urllib_transport
        self.repo = repo
        self._path = f"/repos/{repo}"

    def _call(self, method: str, path: str, query: dict[str, Any] | None = None, body: dict[str, Any] | None = None):
        check_allowed(method, path)
        url = config.API + path + ("?" + urllib.parse.urlencode(query) if query else "")
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {self._token}",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        return self._transport(method, url, body, headers)

    def open_issues(self, labels: tuple[str, ...]) -> list[dict[str, Any]]:
        query = {"state": "open", "labels": ",".join(labels), "sort": "created", "direction": "asc", "per_page": 50}
        return [i for i in self._call("GET", f"{self._path}/issues", query) if "pull_request" not in i]

    def open_agent_prs(self) -> list[dict[str, Any]]:
        query = {"state": "open", "labels": config.PR_LABEL, "per_page": 50}
        return [i for i in self._call("GET", f"{self._path}/issues", query) if "pull_request" in i]

    def pulls_for_branch(self, branch: str) -> list[dict[str, Any]]:
        owner = self.repo.split("/")[0]
        return self._call("GET", f"{self._path}/pulls", {"state": "all", "head": f"{owner}:{branch}", "per_page": 10})

    def open_pr(self, branch: str, title: str, body: str) -> dict[str, Any]:
        if not branch.startswith(config.BRANCH_PREFIX):
            raise BranchRefused(branch)
        pr = self._call(
            "POST", f"{self._path}/pulls", body={"title": title, "head": branch, "base": "main", "body": body}
        )
        self._call("POST", f"{self._path}/issues/{int(pr['number'])}/labels", body={"labels": [config.PR_LABEL]})
        return pr

    def comment_issue(self, number: int, text: str) -> None:
        """A status comment on the handoff issue (neutralised: no mentions, bounded)."""
        self._call("POST", f"{self._path}/issues/{int(number)}/comments", body={"body": neutralise(text)})


_COMMENT_MAX = 1500


def neutralise(text: str) -> str:
    """GitHub-safe text: no @-mentions (they notify people), no HTML comments, bounded length."""
    text = re.sub(r"@(?=[A-Za-z0-9])", "@\u200b", text).replace("<!--", "&lt;!--")
    return text if len(text) <= _COMMENT_MAX else text[: _COMMENT_MAX - 1] + "…"


def references_issue(pr_or_issue: dict[str, Any], number: int) -> bool:
    text = f"{pr_or_issue.get('title', '')}\n{pr_or_issue.get('body') or ''}"
    head = ((pr_or_issue.get("pull_request") or {}).get("html_url") or "") + str(pr_or_issue.get("head", ""))
    return bool(re.search(rf"(?i)\b(fixes|closes|resolves)\s+#{number}\b", text)) or f"agent/fix-{number}-" in head


def http_error_summary(exc: urllib.error.HTTPError) -> str:
    return f"GitHub HTTP {exc.code} {exc.reason}"
