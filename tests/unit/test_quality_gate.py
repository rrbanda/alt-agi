"""The ratchet gate's hard caps for new code (scripts/quality_gate.py, plan Phase 8)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _gate():
    spec = importlib.util.spec_from_file_location("quality_gate", ROOT / "scripts" / "quality_gate.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _size(files=None, functions=None, globals_=None):
    return {
        "file_sloc_limit": 600,
        "files_sloc_gt_limit": files or {},
        "function_lines_limit": 80,
        "functions_lines_gt_limit": functions or {},
        "global_statements": globals_ or {},
    }


def test_size_gate_blocks_new_big_files_long_functions_and_globals():
    gate = _gate()
    base = _size(files={"a.py": 700}, functions={"a.py::f": 90})
    assert gate.check_size(base, base) == []
    # existing offenders may shrink, never grow
    assert gate.check_size(base, _size(files={"a.py": 650}, functions={"a.py::f": 85})) == []
    grown = gate.check_size(base, _size(files={"a.py": 701}, functions={"a.py::f": 91}))
    assert len(grown) == 2 and all("grew" in p for p in grown)
    new = gate.check_size(base, _size(files={"a.py": 700, "b.py": 601}, functions={"a.py::f": 90, "b.py::g": 81}))
    assert len(new) == 2 and all("new" in p for p in new)
    assert "global" in gate.check_size(base, _size(files=base["files_sloc_gt_limit"],
                                                   functions=base["functions_lines_gt_limit"],
                                                   globals_={"c.py": 1}))[0]


def test_function_lengths_qualify_nested_and_duplicate_names(tmp_path):
    gate = _gate()
    src = tmp_path / "m.py"
    src.write_text(
        "class C:\n"
        "    def a(self):\n"
        "        def _do():\n"
        "            return 1\n"
        "        return _do()\n"
        "    def b(self):\n"
        "        def _do():\n"
        "            return 2\n"
        "        return _do()\n"
    )
    assert gate._function_lengths(src) == {"C.a": 4, "C.a._do": 2, "C.b": 4, "C.b._do": 2}


def test_import_linter_contracts_allow_no_exceptions(tmp_path):
    gate = _gate()
    assert gate.import_exceptions() == []  # the checked-in .importlinter
    cfg = tmp_path / ".importlinter"
    cfg.write_text(
        "[importlinter]\nroot_package = x\n\n"
        "[importlinter:contract:a]\nname = a\ntype = forbidden\nsource_modules = x.a\nforbidden_modules = x.b\n"
        "ignore_imports =\n    x.a.m -> x.b.n\n"
    )
    assert gate.import_exceptions(cfg) == ["importlinter:contract:a"]
