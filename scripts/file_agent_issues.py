#!/usr/bin/env python3
"""File alt-agi's auto-escalated agent findings as GitHub issues, and sync issue state back.

Runs on a HOST where the ``gh`` CLI is already authenticated (alt-agi holds no GitHub
token). Uses only the standard library + ``gh``. Idempotent: before creating an issue it
searches the repo for an issue whose body carries the finding's marker
(``<!-- alt-agi-finding: fnd_… -->``) and records that one instead.

    ALT_AGI_URL=http://localhost:8090 \\
    ALT_AGI_ISSUE_FILER_TOKEN=<plaintext of the issue-filer token> \\
    python3 scripts/file_agent_issues.py --repo rrbanda/alt-agi [--dry-run]

Steps:
  1. GET /v1/agent/findings/escalations → for each item: find-or-create the issue
     (labels ``agent-finding`` + ``severity:<s>``), then
     POST /v1/agent/findings/{id}/issue-filed {issue_url, issue_number}.
  2. For every finding with status ``escalated`` → read the issue state with ``gh`` and
     POST /v1/agent/findings/{id}/issue-state {state, state_reason} (closed as completed
     confirms the defect; not planned / duplicate rejects it).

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

LABEL_COLORS = {"agent-finding": "5319e7", "severity:blocker": "b60205", "severity:high": "d93f0b",
                "severity:medium": "fbca04", "severity:low": "c2e0c6"}
_ISSUE_URL = re.compile(r"https://github\.com/[^/\s]+/[^/\s]+/issues/(\d+)")


class ApiError(RuntimeError):
    pass


def _api(base: str, token: str, method: str, path: str, body: dict | None = None,
         params: dict | None = None) -> dict:
    url = base.rstrip("/") + path + ("?" + urllib.parse.urlencode(params) if params else "")
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:   # noqa: S310 — operator-supplied URL
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        detail = exc.read()[:500].decode("utf-8", "replace")
        raise ApiError(f"alt-agi {method} {path} -> HTTP {exc.code}: {detail}") from None
    except urllib.error.URLError as exc:
        raise ApiError(f"alt-agi {method} {path} unreachable: {exc.reason}") from None


def _gh(args: list[str], stdin: str | None = None) -> str:
    proc = subprocess.run(["gh", *args], input=stdin, capture_output=True, text=True, timeout=60, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"gh {args[0]} {args[1] if len(args) > 1 else ''} failed: {proc.stderr.strip()[:300]}")
    return proc.stdout


def find_existing(repo: str, finding_id: str, marker: str) -> tuple[str, int] | None:
    out = _gh(["issue", "list", "--repo", repo, "--state", "all", "--limit", "20",
               "--search", f"{finding_id} in:body", "--json", "number,url,body"])
    for issue in json.loads(out or "[]"):
        if marker in (issue.get("body") or ""):
            return issue["url"], int(issue["number"])
    return None


def ensure_labels(repo: str, labels: list[str]) -> None:
    for label in labels:
        try:
            _gh(["label", "create", label, "--repo", repo, "--color", LABEL_COLORS.get(label, "ededed"),
                 "--description", "alt-agi auto-escalated agent finding"])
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
        raise RuntimeError(f"could not parse the issue URL from gh output: {out.strip()[:200]}")
    return m.group(0), int(m.group(1))


def file_escalations(base: str, token: str, repo: str, dry_run: bool) -> int:
    data = _api(base, token, "GET", "/v1/agent/findings/escalations", params={"limit": "50"})
    if not data.get("enabled"):
        print("auto-escalation disabled (ALT_AGI_AGENT_AUTO_ESCALATE_SEVERITIES empty)")
        return 0
    filed = 0
    for item in data.get("items") or []:
        fid = item["finding_id"]
        existing = find_existing(repo, fid, item["marker"])
        if dry_run:
            print(f"[dry-run] {fid}: {'existing ' + existing[0] if existing else 'would create'} — {item['title']}")
            continue
        url, number = existing if existing else create_issue(repo, item)
        res = _api(base, token, "POST", f"/v1/agent/findings/{fid}/issue-filed",
                   body={"issue_url": url, "issue_number": number})
        print(f"{fid}: {'filed' if not existing else 'linked existing'} {url} (recorded: {res.get('created')})")
        filed += 1
    return filed


def sync_states(base: str, token: str, repo: str, dry_run: bool) -> int:
    rows = _api(base, token, "GET", "/v1/agent/findings",
                params={"status": "escalated", "kind": "defect", "limit": "500"}).get("items") or []
    synced = 0
    for row in rows:
        fid = row["finding_id"]
        issue = (_api(base, token, "GET", f"/v1/agent/findings/{fid}").get("issue") or {})
        if not issue.get("issue_number"):
            continue
        view = json.loads(_gh(["issue", "view", str(issue["issue_number"]), "--repo", repo,
                               "--json", "state,stateReason"]) or "{}")
        state = str(view.get("state") or "").lower()
        reason = str(view.get("stateReason") or "").lower() or None
        if state not in ("open", "closed") or (state == "open" and issue.get("state") == "open"):
            continue
        if reason not in (None, "completed", "not_planned", "duplicate", "reopened"):
            reason = None
        if dry_run:
            print(f"[dry-run] {fid}: issue #{issue['issue_number']} is {state} ({reason})")
            continue
        _api(base, token, "POST", f"/v1/agent/findings/{fid}/issue-state",
             body={"state": state, "state_reason": reason})
        print(f"{fid}: issue #{issue['issue_number']} {state} ({reason}) synced")
        synced += 1
    return synced


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--repo", default=os.environ.get("ALT_AGI_GITHUB_ISSUES_REPO", ""),
                    help="owner/name of the tracker (or ALT_AGI_GITHUB_ISSUES_REPO)")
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
        filed = file_escalations(args.url, token, args.repo, args.dry_run)
        synced = sync_states(args.url, token, args.repo, args.dry_run)
    except (ApiError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"done: {filed} filed/linked, {synced} state change(s) synced")
    return 0


if __name__ == "__main__":
    sys.exit(main())
