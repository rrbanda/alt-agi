"""Migrations are frozen and self-contained (refactoring plan S13).

Every ``alt_agi/storage/migrations/m*.py`` module imports only the standard library,
duckdb and the frozen helpers ``alt_agi.storage.migrations._*`` — never live feature code
(whose later edits would silently change what an old migration does). The helpers obey
the same rule. ``MIGRATIONS`` is built from the modules in strictly increasing version
order and each module's VERSION matches its file name.
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

from alt_agi.storage import duckdb_database as dd
from alt_agi.storage import migrations

MIGRATIONS_DIR = Path(migrations.__file__).parent
ALLOWED_THIRD_PARTY = {"duckdb"}
ALLOWED_ALT_AGI_PREFIX = "alt_agi.storage.migrations._"


def _imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(), filename=str(path))
    out: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, f"{path.name}: relative import"
            out.append(node.module or "")
    return out


def _frozen_modules() -> list[Path]:
    return sorted(p for p in MIGRATIONS_DIR.glob("*.py") if p.name != "__init__.py")


def test_migration_modules_import_no_live_code():
    offenders = []
    for path in _frozen_modules():
        for mod in _imports(path):
            top = mod.split(".")[0]
            if top in sys.stdlib_module_names or top == "__future__" or top in ALLOWED_THIRD_PARTY:
                continue
            if mod.startswith(ALLOWED_ALT_AGI_PREFIX):
                continue
            offenders.append(f"{path.name}: {mod}")
    assert offenders == []


def test_every_migration_module_is_registered_in_order():
    files = sorted(p.stem for p in MIGRATIONS_DIR.glob("m[0-9][0-9][0-9][0-9]_*.py"))
    assert files[0] == "m0001_base_schema"
    versions = [int(re.match(r"m(\d{4})_", f).group(1)) for f in files[1:]]
    assert [m.VERSION for m in migrations.MODULES] == versions
    assert [v for v, _, _ in migrations.MIGRATIONS] == versions == sorted(set(versions))
    for module in migrations.MODULES:
        assert module.DESCRIPTION and callable(module.apply)


def test_database_layer_uses_the_frozen_chain():
    assert dd.MIGRATIONS == migrations.MIGRATIONS
    assert dd._SCHEMA == migrations.BASE_SCHEMA
    assert dd.LATEST_SCHEMA_VERSION == migrations.MIGRATIONS[-1][0]
