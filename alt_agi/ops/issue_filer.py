#!/usr/bin/env python3
"""File alt-agi's auto-escalated agent findings as GitHub issues, and sync issue state back.

Runs on a HOST where the ``gh`` CLI is already authenticated (alt-agi holds no GitHub
token). Uses only the standard library + ``gh``. Idempotent: before creating an issue it
searches the repo for an issue whose body carries the finding's marker
(``<!-- alt-agi-finding: fnd_… -->``) and records that one instead. Only issues AUTHORED BY
the authenticated ``gh`` identity (``gh api user``) are ever linked or synced: on a public
repo anyone can open an issue carrying the marker, and linking it would let an outsider
close it as completed and inflate "confirmed".

    ALT_AGI_URL=http://localhost:8090 \\
    ALT_AGI_ISSUE_FILER_TOKEN=<plaintext of the issue-filer token> \\
    python3 file_agent_issues.py --repo rrbanda/alt-agi [--dry-run]

This module is self-contained (standard library only, no alt_agi imports) so the host can run
it as a single file: ``python -m alt_agi export-issue-filer DEST`` writes it from the pinned image
as ``DEST/file_agent_issues.py``. Inside an alt-agi environment the same entry point is
``python -m alt_agi file-agent-issues --repo …``.

Steps:
  1. GET /v1/agent/findings/escalations → for each item: find-or-create the issue
     (labels ``agent-finding`` + ``severity:<s>``), then
     POST /v1/agent/findings/{id}/issue-filed {issue_url, issue_number}.
     The server applies the hard caps (ALT_AGI_AGENT_MAX_ESCALATIONS_PER_DAY per ET day,
     one per (record, check) per day); the script files only the returned items, never
     more than the server's ``remaining_today``, and does not re-fetch within a run.
  2. For every finding with status ``escalated`` → read the state of the issue at the
     STORED ``issue_url`` (owner/repo/number parsed from it; skipped when it does not
     parse, its number differs from the stored ``issue_number`` or its repo is not
     ``--repo``, or the issue's author is not the filer identity) and
     POST /v1/agent/findings/{id}/issue-state {state, state_reason, issue_url}
     (closed as completed confirms the defect; not planned / duplicate rejects it).

The token is read from the environment, sent only in the Authorization header and never
printed or logged. Run it from cron / a systemd timer (e.g. every 30 min after 16:30 ET).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import NamedTuple

LABEL_COLORS = {
    "agent-finding": "5319e7",
    "severity:blocker": "b60205",
    "severity:high": "d93f0b",
    "severity:medium": "fbca04",
    "severity:low": "c2e0c6",
}
_ISSUE_URL = re.compile(r"https://github\.com/[^/\s]+/[^/\s]+/issues/(\d+)")
_STORED_URL = re.compile(r"https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/issues/([1-9]\d*)")


class ApiError(RuntimeError):
    """An alt-agi API call failed (HTTP error or unreachable)."""

    def __init__(self, method: str, path: str | None = None, problem: str = "") -> None:
        super().__init__(method if path is None else f"alt-agi {method} {path} {problem}")


class GhError(RuntimeError):
    """A ``gh`` invocation failed, timed out or could not run."""

    def __init__(self, what: str, problem: str) -> None:
        super().__init__(f"{what} {problem}")


class UnknownLogin(GhError):
    def __init__(self, got: str) -> None:
        super().__init__("could not determine the gh login", f"(got {got[:60]!r})")


class NoIssueUrl(GhError):
    def __init__(self, out: str) -> None:
        super().__init__("could not parse the issue URL from gh output:", out.strip()[:200])


class Api:
    """alt-agi REST client; the token is only ever sent in the Authorization header."""

    def __init__(self, base: str, token: str) -> None:
        self.base = base.rstrip("/")
        self._token = token

    def call(self, method: str, path: str, body: dict | None = None, params: dict | None = None) -> dict:
        url = self.base + path + ("?" + urllib.parse.urlencode(params) if params else "")
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Authorization": f"Bearer {self._token}", "Content-Type": "application/json"}
        req = urllib.request.Request(url, data=data, method=method, headers={**headers, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as exc:
            detail = exc.read()[:500].decode("utf-8", "replace")
            raise ApiError(method, path, f"-> HTTP {exc.code}: {detail}") from None
        except urllib.error.URLError as exc:
            raise ApiError(method, path, f"unreachable: {exc.reason}") from None


def _gh(args: list[str], stdin: str | None = None) -> str:
    what = f"gh {args[0]} {args[1] if len(args) > 1 else ''}".strip()
    try:
        proc = subprocess.run(["gh", *args], input=stdin, capture_output=True, text=True, timeout=60, check=False)
    except subprocess.TimeoutExpired:
        raise GhError(what, "timed out after 60s") from None
    except OSError as exc:
        raise GhError(what, f"could not run: {exc}") from None
    if proc.returncode != 0:
        raise GhError(what, f"failed: {proc.stderr.strip()[:300]}")
    return proc.stdout


# Per-item failures: gh/alt-agi errors, gh timeouts / missing binary, malformed JSON or items.
ITEM_ERRORS = (ApiError, RuntimeError, subprocess.TimeoutExpired, OSError, KeyError, ValueError)


def filer_login() -> str:
    """Login of the account ``gh`` is authenticated as (the only author whose issues we trust)."""
    login = _gh(["api", "user", "--jq", ".login"]).strip()
    if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\[bot\])?", login):
        raise UnknownLogin(login)
    return login


def _author(issue: dict) -> str:
    author = issue.get("author")
    return str((author.get("login") if isinstance(author, dict) else author) or "")


def find_existing(repo: str, finding_id: str, marker: str, filer: str) -> tuple[str, int] | None:
    out = _gh(
        [
            "issue",
            "list",
            "--repo",
            repo,
            "--state",
            "all",
            "--limit",
            "20",
            "--author",
            "@me",
            "--search",
            f"{finding_id} in:body",
            "--json",
            "number,url,body,author",
        ]
    )
    for issue in json.loads(out or "[]"):
        if _author(issue).lower() != filer.lower():  # defence in depth on top of --author @me
            continue
        if marker in (issue.get("body") or ""):
            return issue["url"], int(issue["number"])
    return None


def ensure_labels(repo: str, labels: list[str]) -> None:
    for label in labels:
        try:
            _gh(
                [
                    "label",
                    "create",
                    label,
                    "--repo",
                    repo,
                    "--color",
                    LABEL_COLORS.get(label, "ededed"),
                    "--description",
                    "alt-agi auto-escalated agent finding",
                ]
            )
        except RuntimeError as exc:
            if "already exists" not in str(exc):
                raise


def create_issue(repo: str, item: dict) -> tuple[str, int]:
    ensure_labels(repo, item["labels"])
    args = ["issue", "create", "--repo", repo, "--title", item["title"], "--body-file", "-"]
    for label in item["labels"]:
        args += ["--label", label]
    out = _gh(args, stdin=item["body"])
    m = _ISSUE_URL.search(out)
    if not m:
        raise NoIssueUrl(out)
    return m.group(0), int(m.group(1))


class Run(NamedTuple):
    api: Api
    repo: str
    dry_run: bool
    filer: str  # the gh login: the only author whose issues are linked or synced


def file_escalations(run: Run) -> tuple[int, int]:
    """Returns (filed, failed). Fetching the list is fatal; a failing item is not."""
    repo, dry_run, filer = run.repo, run.dry_run, run.filer
    data = run.api.call("GET", "/v1/agent/findings/escalations", params={"limit": "50"})
    if not data.get("enabled"):
        print("auto-escalation disabled (ALT_AGI_AGENT_AUTO_ESCALATE_SEVERITIES empty)")
        return 0, 0
    items = list(data.get("items") or [])
    budget = data.get("remaining_today")
    if isinstance(budget, int) and budget < len(items):  # defence in depth: never exceed the server cap
        items = items[: max(0, budget)]
    held = (data.get("held_by_daily_cap") or 0) + (data.get("held_by_record_cap") or 0)
    if held:
        print(
            f"{held} eligible finding(s) held by the escalation caps "
            f"(max {data.get('max_per_day')}/day, {data.get('filed_today')} filed today)"
        )
    filed = failed = 0
    for item in items:
        fid = item.get("finding_id", "?")
        try:
            existing = find_existing(repo, fid, item["marker"], filer)
            if dry_run:
                print(f"[dry-run] {fid}: {'existing ' + existing[0] if existing else 'would create'} — {item['title']}")
                continue
            url, number = existing if existing else create_issue(repo, item)
            res = run.api.call(
                "POST", f"/v1/agent/findings/{fid}/issue-filed", body={"issue_url": url, "issue_number": number}
            )
        except ITEM_ERRORS as exc:  # one bad item never stops the run
            print(f"error: {fid}: {exc}", file=sys.stderr)
            failed += 1
            continue
        print(f"{fid}: {'filed' if not existing else 'linked existing'} {url} (recorded: {res.get('created')})")
        filed += 1
    return filed, failed


def parse_issue_url(url: str) -> tuple[str, int] | None:
    """``owner/repo`` and issue number of a stored issue URL (None if it does not parse)."""
    m = _STORED_URL.fullmatch(url or "")
    return (f"{m.group(1)}/{m.group(2)}", int(m.group(3))) if m else None


def sync_states(run: Run) -> tuple[int, int]:
    """Returns (synced, failed). Listing is fatal; a failing finding is not."""
    params = {"status": "escalated", "kind": "defect", "limit": "500"}
    rows = run.api.call("GET", "/v1/agent/findings", params=params).get("items") or []
    synced = failed = 0
    for row in rows:
        fid = row.get("finding_id", "?")
        try:
            done = _sync_one(run, fid)
        except ITEM_ERRORS as exc:  # json errors are ValueError
            print(f"error: {fid}: {exc}", file=sys.stderr)
            failed += 1
            continue
        synced += 1 if done else 0
    return synced, failed


def _stored_issue(run: Run, fid: str) -> tuple[str, int, dict] | None:
    """The finding's stored issue (url, number, record) when it is safe to sync, else None."""
    issue = run.api.call("GET", f"/v1/agent/findings/{fid}").get("issue") or {}
    url = str(issue.get("issue_url") or "")
    parsed = parse_issue_url(url)
    problem = None
    if parsed is None:
        problem = f"stored issue_url does not parse: {url[:120]!r}"
    elif issue.get("issue_number") != parsed[1]:
        problem = f"issue_number {issue.get('issue_number')} != {url}"
    elif parsed[0].lower() != run.repo.lower():
        problem = f"issue {url} is not in --repo {run.repo}"
    if problem or parsed is None:
        print(f"skip {fid}: {problem}", file=sys.stderr)
        return None
    return url, parsed[1], issue


def _view_is_trusted(run: Run, fid: str, view: dict, url: str, number: int) -> bool:
    """gh returned the stored issue, and the filer identity authored it."""
    if view.get("number") not in (None, number) or (view.get("url") and view["url"] != url):
        print(f"skip {fid}: gh returned a different issue for {url}", file=sys.stderr)
        return False
    if _author(view).lower() != run.filer.lower():
        print(
            f"warning: skip {fid}: issue {url} was authored by {_author(view)[:60]!r}, not the filer {run.filer!r}",
            file=sys.stderr,
        )
        return False
    return True


def _state_change(view: dict, issue: dict) -> tuple[str, str | None] | None:
    """(state, reason) to record, or None when there is nothing new to sync."""
    state = str(view.get("state") or "").lower()
    reason = str(view.get("stateReason") or "").lower() or None
    if state not in ("open", "closed") or (state == "open" and issue.get("state") == "open"):
        return None
    if reason not in (None, "completed", "not_planned", "duplicate", "reopened"):
        reason = None
    return state, reason


def _sync_one(run: Run, fid: str) -> bool:
    stored = _stored_issue(run, fid)
    if stored is None:
        return False
    url, number, issue = stored
    url_repo = parse_issue_url(url)[0]  # type: ignore[index]  # validated by _stored_issue
    fields = "number,url,state,stateReason,author"
    view = json.loads(_gh(["issue", "view", str(number), "--repo", url_repo, "--json", fields]) or "{}")
    change = _state_change(view, issue) if _view_is_trusted(run, fid, view, url, number) else None
    if change is None:
        return False
    state, reason = change
    if run.dry_run:
        print(f"[dry-run] {fid}: issue {url} is {state} ({reason})")
        return False
    body = {"state": state, "state_reason": reason, "issue_url": url}
    run.api.call("POST", f"/v1/agent/findings/{fid}/issue-state", body=body)
    print(f"{fid}: issue {url} {state} ({reason}) synced")
    return True


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument(
        "--repo",
        default=os.environ.get("ALT_AGI_GITHUB_ISSUES_REPO", ""),
        help="owner/name of the tracker (or ALT_AGI_GITHUB_ISSUES_REPO)",
    )
    ap.add_argument("--url", default=os.environ.get("ALT_AGI_URL", "http://localhost:8090"))
    ap.add_argument("--dry-run", action="store_true", help="show what would be filed/synced; change nothing")
    args = ap.parse_args(argv)
    token = os.environ.get("ALT_AGI_ISSUE_FILER_TOKEN", "")
    if not token:
        print("ALT_AGI_ISSUE_FILER_TOKEN is not set", file=sys.stderr)
        return 2
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", args.repo or ""):
        print("--repo owner/name (or ALT_AGI_GITHUB_ISSUES_REPO) is required", file=sys.stderr)
        return 2
    try:
        run = Run(Api(args.url, token), args.repo, args.dry_run, filer_login())
        filed, file_failed = file_escalations(run)
        synced, sync_failed = sync_states(run)
    except (ApiError, RuntimeError, subprocess.TimeoutExpired, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    failed = file_failed + sync_failed
    print(f"done: {filed} filed/linked, {synced} state change(s) synced, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
