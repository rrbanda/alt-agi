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
  imports     import-linter contracts in .importlinter (today's violations are listed as
              ignored_imports there; any new upward import fails)
Coverage has its own floor (pyproject [tool.coverage.report] fail_under), enforced by
the pytest run in CI.
"""

from __future__ import annotations

import argparse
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


def check_mypy(base: dict, now: dict) -> list[str]:
    if now["total"] > base["total"]:
        grew = {c: n for c, n in now["by_code"].items() if n > base["by_code"].get(c, 0)}
        return [
            f"mypy: {now['total']} errors > baseline {base['total']} (increased: {grew}); run `uv run mypy` to see them"
        ]
    return []


def check_imports() -> list[str]:
    proc = _run(["lint-imports", "--no-cache"])
    if proc.returncode != 0:
        return ["import-linter contracts broken:\n" + proc.stdout[-4000:]]
    return []


GATES = {
    "ruff": ("ruff_baseline.json", measure_ruff, check_ruff),
    "format": ("format_baseline.json", measure_format, check_format),
    "complexity": ("complexity_baseline.json", measure_complexity, check_complexity),
    "mypy": ("mypy_baseline.json", measure_mypy, check_mypy),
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
        summary = now.get("total", now.get("would_reformat", len(now.get("functions_cc_ge_threshold", {}))))
        print(f"[{gate}] {'FAIL' if problems else 'ok'} ({summary})")
    for f in failures:
        print("  - " + f, file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
