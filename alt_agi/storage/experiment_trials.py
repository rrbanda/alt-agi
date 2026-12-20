"""How many variants were evaluated on a primary window (the multiple-testing trial count)."""

from __future__ import annotations

import json
from typing import Any

from alt_agi.storage.duckdb_database import DuckDatabase


async def trials_on_window(db: DuckDatabase, window: dict[str, Any], exclude: str | None = None) -> int:
    """Experiments with a primary result evaluated on this primary window (``exclude`` not counted)."""

    def _do() -> list[tuple[Any, ...]]:
        return db._db.execute(
            "SELECT experiment_id, evaluation_plan FROM experiment_lifecycle WHERE primary_result_id IS NOT NULL"
        ).fetchall()

    same = 0
    for experiment_id, plan in await db.run_async(_do):
        loaded = json.loads(plan) if isinstance(plan, str) else (plan or {})
        primary = loaded.get("primary") or {}
        if experiment_id != exclude and (primary.get("start"), primary.get("end")) == (
            window.get("start"),
            window.get("end"),
        ):
            same += 1
    return same
