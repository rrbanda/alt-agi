#!/usr/bin/env python3
"""The scope gate: no feature code without an approved spec, and no change outside it.

One stdlib-only script, run as the git pre-commit and pre-push hooks (every coding tool: Claude Code,
Codex, OpenCode, Pi, a person), the CI `scope-gate` required check, and a Claude Code PreToolUse hook.

The tier comes from the branch name, never from the author:
  spec/NNNN-slug   feature: specs/NNNN-*.md must be approved (a signed commit, or the 0000 bootstrap) and
                   unchanged since; files stay inside its `areas` (+ always-allowed paths); every changed
                   contract is declared in `contracts`; every `done_when` test exists.
  fix/<issue>-slug fix: <= fix_max_lines changed in code paths, a test changed, no contract change.
  chore/slug       chore: <= chore_max_lines changed in code paths, no contract change.
  anything else    only paths outside `code_paths` (docs, specs, tests) may change.

    scope_gate.py --staged                      # pre-commit
    scope_gate.py --range origin/main           # pre-push / CI (add --branch in CI)
    scope_gate.py --tool-check < hook.json      # Claude Code PreToolUse (exit 2 = blocked)

The PreToolUse check judges each file by its own checkout (a worktree on spec/NNNN is spec NNNN) and
refuses feature code until the spec's approval holds. `done_when` tests are required once code changed.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path.cwd() if (Path.cwd() / "specs").is_dir() else Path(__file__).resolve().parent.parent
CONFIG = ROOT / "specs" / "gate.json"
SIGNERS = ROOT / "specs" / "allowed_signers"
# The one bootstrap approval (spec 0000, approved in conversation) holds only for exactly this content:
# any edit to specs/0000-process.md ends it. Every other spec needs a signed approval.
BOOTSTRAP_SHA256 = "8eeb08e113060196aab5db896755d5bc7f58d7880ef6c33f182183e3f8cdbb5c"
SIGNERS_FILE = "specs/allowed_signers"
NEXT_STEP = (
    'Next step: run /triage. A feature needs an approved spec (scripts/spec new "<title>", then the owner '
    "runs scripts/spec approve NNNN) and a branch spec/NNNN-<slug>; an out-of-scope idea goes to an issue "
    "(parking lot), or the spec is amended and re-approved."
)


# ── spec files ────────────────────────────────────────────────────────────────


def parse_front_matter(text: str) -> dict:
    """The YAML subset the template uses: `key: value` and `key:` followed by `  - item` lines."""
    if not text.startswith("---"):
        return {}
    block = text.split("---", 2)[1]
    out: dict = {}
    key = None
    for raw in block.splitlines():
        line = raw.rstrip()
        if not line.strip():
            continue
        item = re.match(r"^\s+-\s*(.*)$", line)
        if item and key is not None:
            value = item.group(1).strip().strip('"')
            if value:
                out.setdefault(key, []).append(value)
            continue
        kv = re.match(r"^([A-Za-z_]+):\s*(.*)$", line)
        if kv:
            key, value = kv.group(1), kv.group(2).strip().strip('"')
            out[key] = value if value else []
    return out


@dataclass
class Spec:
    path: str
    meta: dict

    @property
    def id(self) -> str:
        return str(self.meta.get("id", ""))

    def items(self, key: str) -> list[str]:
        value = self.meta.get(key) or []
        return value if isinstance(value, list) else [value]


# ── rules (pure) ──────────────────────────────────────────────────────────────


def matches(path: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(path, p) or (p.endswith("/**") and path.startswith(p[:-2])) for p in patterns)


def tier_for(branch: str) -> tuple[str, str | None]:
    """(tier, spec id or issue number) from the branch name."""
    if m := re.match(r"^spec/(\d{4})-[\w.-]+$", branch):
        return "feature", m.group(1)
    if m := re.match(r"^fix/(\d+)-[\w.-]+$", branch):
        return "fix", m.group(1)
    if re.match(r"^chore/[\w.-]+$", branch):
        return "chore", None
    if branch in ("main", "HEAD", ""):
        return "main", None
    return "unnamed", None


def contracts_touched(files: list[str], config: dict) -> set[str]:
    return {name for name, pats in config["contracts"].items() if any(matches(f, pats) for f in files)}


@dataclass
class Change:
    files: list[str]
    lines: dict[str, int] = field(default_factory=dict)  # path -> added + removed


def _code_lines(change: Change, config: dict) -> int:
    return sum(n for f, n in change.lines.items() if matches(f, config["code_paths"]) and not f.startswith("tests/"))


def feature_problems(change: Change, spec: Spec | None, approved: str | None, config: dict) -> list[str]:
    """`approved` is None when the spec's approval holds, else why it does not."""
    if spec is None:
        return ["no spec file specs/NNNN-*.md for this branch"]
    problems = []
    if spec.meta.get("status") not in ("approved", "shipped"):
        problems.append(f"spec {spec.id} is {spec.meta.get('status') or 'draft'}, not approved")
    if approved is not None:
        problems.append(f"spec {spec.id} approval does not hold: {approved}")
    allowed = spec.items("areas") + config["always_allowed"]
    outside = [f for f in change.files if not matches(f, allowed)]
    if outside:
        problems.append(f"outside spec {spec.id}'s areas: {', '.join(sorted(outside)[:10])}")
    undeclared = contracts_touched(change.files, config) - set(spec.items("contracts"))
    if undeclared:
        problems.append(f"contract change not declared in spec {spec.id}: {', '.join(sorted(undeclared))}")
    return problems


def small_tier_problems(tier: str, change: Change, config: dict) -> list[str]:
    problems = []
    touched = contracts_touched(change.files, config)
    if touched:
        problems.append(f"a {tier} may not change contracts ({', '.join(sorted(touched))}) — that is a feature")
    cap = config[f"{tier}_max_lines"]
    if (n := _code_lines(change, config)) > cap:
        problems.append(f"a {tier} changes at most {cap} lines of code ({n}) — that is a feature")
    if tier == "fix" and not any(f.startswith("tests/") for f in change.files):
        problems.append("a fix needs a regression test (no file under tests/ changed)")
    return problems


def done_when_problems(spec: Spec, root: Path = ROOT) -> list[str]:
    missing = []
    for ref in spec.items("done_when"):
        path, _, name = ref.partition("::")
        file = root / path
        if not file.is_file() or (name and not re.search(rf"def {re.escape(name)}\b", file.read_text())):
            missing.append(ref)
    return [f"done_when tests missing: {', '.join(missing)}"] if missing else []


def first_key_only(change: Change, signers_text: str) -> bool:
    """The owner's first signing key: a change of nothing but the signers file while it is still empty
    (after that, the signers file is a process contract: a signed, approved spec only)."""
    return change.files == [SIGNERS_FILE] and not signers_text.strip()


def evaluate(branch: str, change: Change, spec: Spec | None, approved: str | None, config: dict) -> list[str]:
    tier, _ref = tier_for(branch)
    if tier == "main":
        return []
    code = [f for f in change.files if matches(f, config["code_paths"])]
    if tier == "unnamed":
        return [f"code changed on branch {branch!r}: {', '.join(sorted(code)[:10])}"] if code else []
    if tier == "feature":
        return feature_problems(change, spec, approved, config)
    return small_tier_problems(tier, change, config)


def push_problems(branch: str, change: Change, spec: Spec | None, approved: str | None, config: dict,
                  root: Path | None = None) -> list[str]:  # fmt: skip
    """Pre-push / CI: `evaluate`, plus the `done_when` tests once code paths changed (an approval-only
    branch, the signed spec commit and nothing else, can be pushed before any test exists)."""
    problems = evaluate(branch, change, spec, approved, config)
    tier, _ = tier_for(branch)
    if tier == "feature" and spec is not None and any(matches(f, config["code_paths"]) for f in change.files):
        problems += done_when_problems(spec, root or ROOT)
    return problems


def tool_check(branch: str, path: str, spec: Spec | None, config: dict, approved: str | None = None) -> str | None:
    """Why an edit to `path` is refused on this branch (None = allowed). Early, per file. `approved` is
    None when the spec's approval holds, else why it does not (feature code waits for the approval)."""
    rel = str(Path(path).resolve().relative_to(ROOT)) if Path(path).is_absolute() else path
    tier, _ = tier_for(branch)
    if not matches(rel, config["code_paths"]):
        return None
    if tier == "main":
        return f"editing code on main: {rel} (work on a spec/, fix/ or chore/ branch)"
    if tier == "unnamed":
        return f"editing code on branch {branch!r}: {rel}"
    if tier in ("fix", "chore"):
        touched = contracts_touched([rel], config)
        return f"a {tier} may not change contracts ({', '.join(sorted(touched))}): {rel}" if touched else None
    if spec is None:
        return f"no spec for branch {branch!r}"
    if spec.meta.get("status") not in ("approved", "shipped"):
        return f"spec {spec.id} is {spec.meta.get('status') or 'draft'}, not approved: {rel} waits for the approval"
    if approved is not None:
        return f"spec {spec.id} approval does not hold ({approved}): {rel} waits for the approval"
    if not matches(rel, spec.items("areas") + config["always_allowed"]):
        return f"{rel} is outside spec {spec.id}'s areas"
    undeclared = contracts_touched([rel], config) - set(spec.items("contracts"))
    return f"{rel} changes an undeclared contract ({', '.join(sorted(undeclared))})" if undeclared else None


# ── git ───────────────────────────────────────────────────────────────────────


def git(*args: str, cwd: Path | None = None) -> str:
    return subprocess.run(["git", *args], cwd=cwd or ROOT, capture_output=True, text=True, check=False).stdout


def current_branch(root: Path | None = None) -> str:
    return git("rev-parse", "--abbrev-ref", "HEAD", cwd=root).strip()


def find_spec(spec_id: str | None, root: Path | None = None) -> Spec | None:
    root = root or ROOT
    if not spec_id:
        return None
    found = sorted((root / "specs").glob(f"{spec_id}-*.md"))
    if not found:
        return None
    return Spec(str(found[0].relative_to(root)), parse_front_matter(found[0].read_text()))


def approval_problem(
    spec: Spec, staged: frozenset[str] | set[str] = frozenset(), root: Path | None = None
) -> str | None:
    """None when the latest commit touching the spec is signed by an allowed signer (or the 0000 bootstrap)
    and the spec is unchanged since (also not staged or modified in the working tree). `root` = another
    checkout (a worktree): its spec and its signers file."""
    signers = SIGNERS if root is None else root / "specs" / "allowed_signers"
    root = root or ROOT
    if spec.meta.get("approval") == "bootstrap":
        if spec.id != "0000":
            return "only spec 0000 may use the bootstrap approval"
        digest = hashlib.sha256((root / spec.path).read_bytes()).hexdigest()
        return None if digest == BOOTSTRAP_SHA256 else "spec 0000 changed after its bootstrap approval"
    if spec.path in staged or git("status", "--porcelain", "--", spec.path, cwd=root).strip():
        return "the spec has uncommitted edits (amend it, then re-approve)"
    sha = git("log", "-n1", "--format=%H", "--", spec.path, cwd=root).strip()
    if not sha:
        return "the spec is not committed"
    if not signers.is_file() or not signers.read_text().strip():
        return "no allowed signers (specs/allowed_signers) — the owner adds their signing key"
    ok = subprocess.run(
        ["git", "-c", f"gpg.ssh.allowedSignersFile={signers}", "verify-commit", sha],
        cwd=root, capture_output=True, text=True, check=False,
    )  # fmt: skip
    return None if ok.returncode == 0 else f"the last commit to {spec.path} ({sha[:9]}) is not signed by the owner"


def checkout_of(path: Path) -> Path | None:
    """The git checkout (main checkout or worktree) holding `path`, if it is a checkout of this repo
    (has specs/gate.json). The file may not exist yet: its nearest existing directory decides."""
    d = path.parent
    while not d.is_dir() and d != d.parent:
        d = d.parent
    top = subprocess.run(["git", "-C", str(d), "rev-parse", "--show-toplevel"], capture_output=True, text=True,
                         check=False).stdout.strip()  # fmt: skip
    return Path(top).resolve() if top and (Path(top) / "specs" / "gate.json").is_file() else None


def tool_check_file(target: str) -> str | None:
    """The PreToolUse check of one file, judged by its OWN checkout: that checkout's branch, spec, gate
    config and approval (a worktree on spec/NNNN is judged as spec NNNN, whatever the main checkout is on)."""
    path = Path(target) if Path(target).is_absolute() else Path.cwd() / target
    path = path.resolve()
    root = checkout_of(path)
    if root is None:
        return None  # not this repo (memory, another project): not the gate's business
    branch = current_branch(root)
    config = json.loads((root / "specs" / "gate.json").read_text())
    tier, ref = tier_for(branch)
    spec = find_spec(ref, root) if tier == "feature" else None
    approved = approval_problem(spec, root=root) if spec is not None else None
    try:
        rel = str(path.relative_to(root))
    except ValueError:  # e.g. other letter case on a case-insensitive filesystem: refuse, never fail open
        return f"cannot place {target} inside its checkout {root} (use the path exactly as on disk)"
    return tool_check(branch, rel, spec, config, approved)


_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
FETCH_HINT = "if you merged main, run `git fetch origin main` and commit again"


def merge_of_main() -> tuple[str | None, str | None]:
    """(base, None) while a merge of main is in progress (spec 0010): the base `range_change` will use
    once the merge is committed. (None, why) when a merge is in progress but judged against HEAD for a
    reason a fetch may fix; (None, None) otherwise — no merge, an empty or unusable MERGE_HEAD, or no
    merge base (fail closed: the diff against HEAD)."""
    path = git("rev-parse", "--path-format=absolute", "--git-path", "MERGE_HEAD").strip()
    if not path or not Path(path).is_file():
        return None, None
    ids = Path(path).read_text().split()
    heads = [git("rev-parse", "--verify", "--quiet", f"{i}^{{commit}}").strip() for i in ids]
    if not heads or not all(_SHA.fullmatch(h) for h in heads):
        return None, None
    main = git("rev-parse", "--verify", "--quiet", "refs/remotes/origin/main^{commit}").strip()
    if not _SHA.fullmatch(main):
        return None, "origin/main is missing"
    for given, sha in zip(ids, heads, strict=True):
        is_ancestor = subprocess.run(["git", "merge-base", "--is-ancestor", sha, main], cwd=ROOT,
                                     capture_output=True, check=False).returncode == 0  # fmt: skip
        if not is_ancestor:
            return None, f"`{given[:9]}` is not in origin/main as this clone last fetched it (`{main[:9]}`)"
    # Unrelated histories (the branch shares no commit with main): the diff against HEAD. With the merge
    # heads included the base would be main's own commit, so check the branch alone first.
    if not _SHA.fullmatch(git("merge-base", "refs/remotes/origin/main", "HEAD").strip()):
        return None, None
    base = git("merge-base", "refs/remotes/origin/main", "HEAD", *heads).strip()
    return (base, None) if _SHA.fullmatch(base) else (None, None)


def staged_change() -> Change:
    """The staged change: against HEAD, or during a merge of main against the base `--range origin/main`
    judges once it is committed (so main's own changes are not counted as this branch's)."""
    base, _ = merge_of_main()
    return _numstat(["diff", "--cached", "--numstat", *([base] if base else [])])


def range_change(base: str) -> Change:
    merge_base = git("merge-base", base, "HEAD").strip() or base
    return _numstat(["diff", "--numstat", f"{merge_base}...HEAD"])


def _numstat(args: list[str]) -> Change:
    lines: dict[str, int] = {}
    for row in git(*args).splitlines():
        added, removed, path = (row.split("\t") + ["", "", ""])[:3]
        if "=>" in path:  # rename: keep the new path
            path = re.sub(r"\{[^}]*=> ([^}]*)\}", r"\1", path).replace(" => ", "").strip()
        lines[path] = (int(added) if added.isdigit() else 0) + (int(removed) if removed.isdigit() else 0)
    return Change(sorted(lines), lines)


# ── entry ─────────────────────────────────────────────────────────────────────


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--staged", action="store_true")
    mode.add_argument("--range", metavar="BASE")
    mode.add_argument("--tool-check", action="store_true")
    ap.add_argument("--branch", help="branch name (CI runs detached)")
    ap.add_argument("--config", help="gate.json to use (CI: the base branch's, not the PR's)")
    ap.add_argument("--signers", help="allowed signers to trust (CI: the base branch's)")
    args = ap.parse_args(argv)
    global SIGNERS
    if args.signers:
        SIGNERS = Path(args.signers)
    if args.tool_check:
        payload = json.loads(sys.stdin.read() or "{}")
        target = (payload.get("tool_input") or {}).get("file_path") or (payload.get("tool_input") or {}).get(
            "notebook_path"
        )
        reason = tool_check_file(target) if target else None
        if reason:
            print(f"scope gate: {reason}. {NEXT_STEP}", file=sys.stderr)
            return 2
        return 0
    config = json.loads(Path(args.config).read_text() if args.config else CONFIG.read_text())
    branch = args.branch or current_branch()
    tier, ref = tier_for(branch)
    spec = find_spec(ref) if tier == "feature" else None
    change = staged_change() if args.staged else range_change(args.range)
    # The approval reads the files staged against HEAD, never the merge-mode set: on a spec branch the
    # signed spec differs from main, so it is always in that set (spec 0010).
    staged = set(_numstat(["diff", "--cached", "--numstat"]).files) if args.staged else set()
    approved = approval_problem(spec, staged) if spec is not None else None
    signers_text = SIGNERS.read_text() if SIGNERS.is_file() else ""
    if first_key_only(change, signers_text):
        print("scope gate: ok (the owner's first signing key)")
        return 0
    if args.staged:
        problems = evaluate(branch, change, spec, approved, config)
    else:
        problems = push_problems(branch, change, spec, approved, config)
    if problems:
        _, why = merge_of_main() if args.staged else (None, None)
        hint = f"\nthe merge is judged against HEAD because {why}; {FETCH_HINT}." if why else ""
        print("scope gate: blocked\n  - " + "\n  - ".join(problems) + f"{hint}\n{NEXT_STEP}", file=sys.stderr)
        return 1
    print(f"scope gate: ok ({tier}{' ' + ref if ref else ''}, {len(change.files)} files)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
