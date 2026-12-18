"""Storage boundary guard (refactoring plan S6): SQL lives only in ``alt_agi/storage``.

Outside the storage package no module may touch the DuckDB connection
(``DuckDatabase._db``), call ``.execute`` / ``.executemany`` / ``.sql`` on it, or import
``duckdb``. Add a repository method under ``alt_agi/storage`` instead.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "alt_agi"
STORAGE = ROOT / "storage"
_FORBIDDEN_ATTRS = {"_db", "execute", "executemany", "sql"}


def _violations() -> list[str]:
    out: list[str] = []
    for path in sorted(ROOT.rglob("*.py")):
        if STORAGE in path.parents:
            continue
        tree = ast.parse(path.read_text(), filename=str(path))
        rel = path.relative_to(ROOT.parent)
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in _FORBIDDEN_ATTRS:
                out.append(f"{rel}:{node.lineno}: .{node.attr}")
            elif isinstance(node, ast.Import) and any(a.name.split(".")[0] == "duckdb" for a in node.names):
                out.append(f"{rel}:{node.lineno}: import duckdb")
            elif isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "duckdb":
                out.append(f"{rel}:{node.lineno}: from duckdb import")
    return out


def test_no_sql_or_connection_access_outside_storage():
    assert _violations() == []


def test_guard_detects_connection_access(tmp_path, monkeypatch):
    pkg = tmp_path / "alt_agi"
    (pkg / "storage").mkdir(parents=True)
    (pkg / "api").mkdir()
    (pkg / "storage" / "ok.py").write_text("def f(db):\n    return db._db.execute('SELECT 1')\n")
    (pkg / "api" / "bad.py").write_text("def f(db):\n    return db._db.execute('SELECT 1')\n")
    module = sys.modules[__name__]
    monkeypatch.setattr(module, "ROOT", pkg)
    monkeypatch.setattr(module, "STORAGE", pkg / "storage")
    assert sorted(_violations()) == ["alt_agi/api/bad.py:2: ._db", "alt_agi/api/bad.py:2: .execute"]
