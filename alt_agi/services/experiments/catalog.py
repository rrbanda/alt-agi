"""Backtest parameter catalog (PUT by the runner, GET for every reader)."""

from __future__ import annotations

from typing import Any

from alt_agi.config import settings
from alt_agi.contracts.experiments import ExperimentCatalog, effective_fidelity, param_fidelity
from alt_agi.services.experiments.common import BACKTEST_CAVEATS, loop, parse_model, require_runner


async def put_catalog(body: dict[str, Any], principal: Any) -> dict[str, Any]:
    """Runner only; ``{"created": bool, ...}`` (201 when created, else 200)."""
    name = require_runner(principal)
    catalog = parse_model(ExperimentCatalog, body)
    return await loop().put_catalog(catalog.model_dump(mode="json"), name)  # ConflictError -> 409


async def get_catalog() -> dict[str, Any]:
    """The current parameter catalog (``catalog: null`` when none is published yet — then
    no variant is runnable) and the agent queue state."""
    repo = loop()
    latest = await repo.latest_catalog()
    queue = await repo.queue_state(settings.EXPERIMENT_MAX_QUEUED)
    if latest is None:
        return {"catalog": None, "queue": queue, "detail": "no catalog published — no experiment is runnable yet"}
    return {
        **latest,
        "fidelity": effective_fidelity(latest["catalog"]),
        "param_fidelity": param_fidelity(latest["catalog"]),
        "queue": queue,
        "caveats": BACKTEST_CAVEATS,
    }
