#!/usr/bin/env python3
"""Quality gates in RATCHET mode (refactoring plan, Phase 0 step 4).

Today's violations are recorded in quality/*.json; a change may never make a metric
worse. When a metric improves, tighten the baseline in the same PR with ``--update``
(the diff of quality/*.json is then part of the review).

    uv run python scripts/quality_gate.py            # check every gate (CI)
    uv run python scripts/quality_gate.py ruff mypy  # check selected gates
    uv run python scripts/quality_gate.py --update   # rewrite baselines from the tree

Gates
  ruff        expanded rule set (quality/ruff-expanded.toml): per-rule count <= baseline
  format      files `ruff format --check` would reformat: count <= baseline
  complexity  radon: no new function with cyclomatic complexity >= 15, no new file with
              maintainability index < 20 (existing offenders may not get worse either);
              xenon: average complexity grade must stay <= the baseline grade
  mypy        error count <= baseline
  size        hard caps for NEW code (plan S1/S2/S9): no new file > 600 SLOC, no new
              function > 80 lines, no `global` statement anywhere; the files / functions
              in quality/size_baseline.json may not grow
  imports     import-linter contracts in .importlinter, STRICT: no `ignore_imports`
              exceptions are allowed in any contract (the gate fails if one appears)
Coverage has its own floor (pyproject [tool.coverage.report] fail_under), enforced by
the pytest run in CI.
"""

from __future__ import annotations

import argparse
import ast
import configparser
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
QUALITY = ROOT / "quality"
SRC = "alt_agi"
CC_LIMIT = 15
MI_LIMIT = 20.0
FILE_SLOC_LIMIT = 600  # plan S1 hard limit (target 400)
FUNCTION_LINES_LIMIT = 80  # plan S2 hard limit (target 40); lines = def .. last line


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)


def _load(name: str) -> dict:
    path = QUALITY / name
    if not path.exists():
        raise SystemExit(f"missing baseline {path} — run scripts/quality_gate.py --update")
    return json.loads(path.read_text())


def _save(name: str, data: dict) -> None:
    QUALITY.mkdir(exist_ok=True)
    (QUALITY / name).write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")


# ── measurements ────────────────────────────────────────────────────────────


def measure_ruff() -> dict:
    proc = _run(
        ["ruff", "check", "--config", "quality/ruff-expanded.toml", SRC, "--output-format", "json", "--exit-zero"]
    )
    counts = Counter(v["code"] or "syntax" for v in json.loads(proc.stdout or "[]"))
    return {"total": sum(counts.values()), "by_rule": dict(sorted(counts.items()))}


def measure_format() -> dict:
    proc = _run(["ruff", "format", "--config", "quality/ruff-expanded.toml", "--check", SRC])
    m = re.search(r"(\d+) files? would be reformatted", proc.stdout + proc.stderr)
    return {"would_reformat": int(m.group(1)) if m else 0}


def measure_complexity() -> dict:
    cc = json.loads(_run(["radon", "cc", "-j", SRC]).stdout)
    functions: dict[str, int] = {}
    for path, blocks in sorted(cc.items()):
        if not isinstance(blocks, list):
            continue
        seen: Counter = Counter()
        for b in blocks:
            if b.get("type") not in ("function", "method") or b["complexity"] < CC_LIMIT:
                continue
            name = f"{b['classname']}.{b['name']}" if b.get("classname") else b["name"]
            seen[name] += 1
            key = f"{path}::{name}" + (f"#{seen[name]}" if seen[name] > 1 else "")
            functions[key] = b["complexity"]
    mi = json.loads(_run(["radon", "mi", "-j", SRC]).stdout)
    files = {p: round(v["mi"], 2) for p, v in sorted(mi.items()) if v["mi"] < MI_LIMIT}
    avg = _run(["radon", "cc", "-a", "-s", SRC]).stdout.strip().splitlines()[-1]
    m = re.search(r"Average complexity: ([A-F])", avg)
    return {
        "cc_threshold": CC_LIMIT,
        "functions_cc_ge_threshold": functions,
        "mi_threshold": MI_LIMIT,
        "files_mi_lt_threshold": files,
        "average_grade": m.group(1) if m else "F",
    }


def measure_mypy() -> dict:
    proc = _run(["mypy", "--no-error-summary", "--hide-error-context", "--no-pretty"])
    errors = [line for line in proc.stdout.splitlines() if ": error:" in line]
    by_code = Counter((re.search(r"\[([a-z0-9-]+)\]$", e) or [None, "misc"])[1] for e in errors)
    return {"total": len(errors), "by_code": dict(sorted(by_code.items()))}


def _function_lengths(path: Path) -> dict[str, int]:
    """``qualname -> lines`` (def line through last line, decorators excluded) for every
    function in ``path``; nested functions are qualified by their parents."""
    out: dict[str, int] = {}
    seen: Counter = Counter()

    def visit(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                name = f"{prefix}{child.name}"
                if not isinstance(child, ast.ClassDef):
                    seen[name] += 1
                    key = name + (f"#{seen[name]}" if seen[name] > 1 else "")
                    out[key] = (child.end_lineno or child.lineno) - child.lineno + 1
                visit(child, name + ".")
            else:
                visit(child, prefix)

    visit(ast.parse(path.read_text()), "")
    return out


def measure_size() -> dict:
    raw = json.loads(_run(["radon", "raw", "-j", SRC]).stdout)
    files = {p: v["sloc"] for p, v in sorted(raw.items()) if isinstance(v, dict) and v.get("sloc", 0) > FILE_SLOC_LIMIT}
    functions: dict[str, int] = {}
    global_statements: dict[str, int] = {}
    for path in sorted((ROOT / SRC).rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        for name, lines in _function_lengths(path).items():
            if lines > FUNCTION_LINES_LIMIT:
                functions[f"{rel}::{name}"] = lines
        n = sum(isinstance(node, ast.Global) for node in ast.walk(ast.parse(path.read_text())))
        if n:
            global_statements[rel] = n
    return {
        "file_sloc_limit": FILE_SLOC_LIMIT,
        "files_sloc_gt_limit": files,
        "function_lines_limit": FUNCTION_LINES_LIMIT,
        "functions_lines_gt_limit": functions,
        "global_statements": global_statements,
    }


# ── comparisons ─────────────────────────────────────────────────────────────


def check_ruff(base: dict, now: dict) -> list[str]:
    worse = [
        f"{rule}: {n} > baseline {base['by_rule'].get(rule, 0)}"
        for rule, n in now["by_rule"].items()
        if n > base["by_rule"].get(rule, 0)
    ]
    return [f"ruff (expanded) rule count increased — {w}" for w in worse]


def check_format(base: dict, now: dict) -> list[str]:
    if now["would_reformat"] > base["would_reformat"]:
        return [
            f"ruff format: {now['would_reformat']} files need formatting > baseline "
            f"{base['would_reformat']} (format new/touched files with `ruff format`)"
        ]
    return []


def check_complexity(base: dict, now: dict) -> list[str]:
    out = []
    bf = base["functions_cc_ge_threshold"]
    for key, cc in now["functions_cc_ge_threshold"].items():
        if key not in bf:
            out.append(f"complexity: new function with CC {cc} >= {CC_LIMIT}: {key}")
        elif cc > bf[key]:
            out.append(f"complexity: {key} CC {cc} > baseline {bf[key]}")
    bm = base["files_mi_lt_threshold"]
    for path, mi in now["files_mi_lt_threshold"].items():
        if path not in bm:
            out.append(f"maintainability: new file with MI {mi} < {MI_LIMIT}: {path}")
        elif mi < bm[path] - 0.5:  # small tolerance: MI moves with any edit to the file
            out.append(f"maintainability: {path} MI {mi} < baseline {bm[path]}")
    if now["average_grade"] > base["average_grade"]:
        out.append(f"complexity: average grade {now['average_grade']} worse than {base['average_grade']}")
    xenon = _run(["xenon", "--max-absolute", "F", "--max-modules", "F", "--max-average", base["average_grade"], SRC])
    if xenon.returncode != 0:
        out.append("xenon: " + (xenon.stderr.strip() or xenon.stdout.strip()))
    return out


def check_size(base: dict, now: dict) -> list[str]:
    out = []
    bf = base["files_sloc_gt_limit"]
    for path, sloc in now["files_sloc_gt_limit"].items():
        if path not in bf:
            out.append(f"size: new file with {sloc} SLOC > {FILE_SLOC_LIMIT}: {path} (split it)")
        elif sloc > bf[path]:
            out.append(f"size: {path} grew to {sloc} SLOC > baseline {bf[path]}")
    bfn = base["functions_lines_gt_limit"]
    for key, lines in now["functions_lines_gt_limit"].items():
        if key not in bfn:
            out.append(f"size: new function with {lines} lines > {FUNCTION_LINES_LIMIT}: {key}")
        elif lines > bfn[key]:
            out.append(f"size: {key} grew to {lines} lines > baseline {bfn[key]}")
    for path, n in now["global_statements"].items():
        out.append(f"state: {n} `global` statement(s) in {path} — keep state on alt_agi.runtime / a holder")
    return out


def check_mypy(base: dict, now: dict) -> list[str]:
    if now["total"] > base["total"]:
        grew = {c: n for c, n in now["by_code"].items() if n > base["by_code"].get(c, 0)}
        return [
            f"mypy: {now['total']} errors > baseline {base['total']} (increased: {grew}); run `uv run mypy` to see them"
        ]
    return []


def import_exceptions(path: Path | None = None) -> list[str]:
    """Contracts in .importlinter that carry ``ignore_imports`` (exceptions are not allowed)."""
    cfg = configparser.ConfigParser()
    cfg.read(path or ROOT / ".importlinter")
    return [
        section
        for section in cfg.sections()
        if section.startswith("importlinter:contract:") and cfg.get(section, "ignore_imports", fallback="").strip()
    ]


def check_imports() -> list[str]:
    out = [
        f"import-linter: {c} has ignore_imports — exceptions are not allowed; fix the import"
        for c in import_exceptions()
    ]
    proc = _run(["lint-imports", "--no-cache"])
    if proc.returncode != 0:
        out.append("import-linter contracts broken:\n" + proc.stdout[-4000:])
    return out


GATES = {
    "ruff": ("ruff_baseline.json", measure_ruff, check_ruff),
    "format": ("format_baseline.json", measure_format, check_format),
    "complexity": ("complexity_baseline.json", measure_complexity, check_complexity),
    "mypy": ("mypy_baseline.json", measure_mypy, check_mypy),
    "size": ("size_baseline.json", measure_size, check_size),
}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("gates", nargs="*", metavar="gate", help=f"subset of {[*GATES, 'imports']}")
    ap.add_argument("--update", action="store_true", help="rewrite the baselines from the current tree")
    args = ap.parse_args()
    selected = args.gates or [*GATES, "imports"]
    unknown = set(selected) - {*GATES, "imports"}
    if unknown:
        ap.error(f"unknown gate(s): {sorted(unknown)}")
    failures: list[str] = []
    for gate in selected:
        if gate == "imports":
            if not args.update:
                problems = check_imports()
                failures += problems
                print(f"[imports] {'FAIL' if problems else 'ok'}")
            continue
        fname, measure, check = GATES[gate]
        now = measure()
        if args.update:
            _save(fname, now)
            print(f"[{gate}] baseline written: quality/{fname}")
            continue
        problems = check(_load(fname), now)
        failures += problems
        summary = now.get("total", now.get("would_reformat"))
        if summary is None:
            summary = len(now.get("functions_cc_ge_threshold", now.get("functions_lines_gt_limit", {})))
        print(f"[{gate}] {'FAIL' if problems else 'ok'} ({summary})")
    for f in failures:
        print("  - " + f, file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
