"""Shadow annotation of deterministic catalyst items with extractor outputs.

Called from DeterministicSkillRunner.run_catalyst_research when an extractor is
configured. It only ADDS ``llm_*`` / ``*extractor_run_id`` keys to catalyst items;
status, category, catalyst_type and catalyst_confidence (which drive the ranking
boost) are never read or written here. Anything that goes wrong is reported as a
limitation string and the deterministic items are returned untouched.
"""

from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime
from typing import Any

from alt_agi.extractors.extractor import ExtractionOutcome, Extractor
from alt_agi.extractors.tasks import TASKS, build_input

logger = logging.getLogger(__name__)

# Keys this module may add to a catalyst item. Tests assert nothing else changes.
SHADOW_KEYS = frozenset(
    {
        "llm_label",
        "llm_direction",
        "llm_confidence",
        "llm_is_material",
        "llm_evidence_refs",
        "llm_flags",
        "extractor_run_id",
        "llm_dilutive",
        "llm_dilution_instrument",
        "llm_dilution_confidence",
        "dilution_extractor_run_id",
    }
)


def _attach(item: dict[str, Any], outcome: ExtractionOutcome) -> None:
    p = outcome.parsed or {}
    refs = [outcome.id_map.get(e, e) for e in p.get("evidence_ids", [])]
    if outcome.task == "catalyst_classification":
        item.update(
            {
                "llm_label": p["label"],
                "llm_direction": p["direction"],
                "llm_confidence": round(float(p["confidence"]), 4),
                "llm_is_material": p["is_material"],
                "llm_evidence_refs": refs,
                "llm_flags": list(outcome.flags),
                "extractor_run_id": outcome.run_id,
            }
        )
    elif outcome.task == "dilution_detection":
        item.update(
            {
                "llm_dilutive": p["is_dilutive"],
                "llm_dilution_instrument": p["instrument"],
                "llm_dilution_confidence": round(float(p["confidence"]), 4),
                "dilution_extractor_run_id": outcome.run_id,
            }
        )


def annotate_catalysts(
    extractor: Extractor,
    catalysts: list[dict[str, Any]],
    inputs_by_symbol: dict[str, tuple[list[dict], list[dict]]],
    as_of: datetime,
    intelligence_id: str,
    task_names: list[str],
    budget_seconds: float,
    max_concurrency: int = 4,
) -> dict[str, Any]:
    """Run extractor tasks per symbol within a wall-clock budget; annotate in place.

    Returns a summary: {"limitations": [...], "annotated": int, "runs": int,
    "failed": int, "unfinished": int}.
    """
    tasks = [TASKS[n] for n in task_names if n in TASKS]
    unknown = [n for n in task_names if n not in TASKS]
    limitations: list[str] = []
    if unknown:
        limitations.append(f"LLM_EXTRACTOR_CONFIG: unknown task(s) ignored: {unknown}")
    by_symbol = {c.get("symbol"): c for c in catalysts}
    jobs = []
    for sym, (filings, articles) in inputs_by_symbol.items():
        if sym not in by_symbol:
            continue
        inp, id_map, _dropped = build_input(sym, as_of, filings, articles)
        if not inp.items:
            continue  # nothing point-in-time to classify — never ask a model to guess
        for task in tasks:
            jobs.append((sym, task, inp, id_map))

    summary: dict[str, Any] = {
        "limitations": limitations,
        "annotated": 0,
        "runs": len(jobs),
        "failed": 0,
        "unfinished": 0,
    }
    if not jobs:
        return summary

    started = time.monotonic()
    pool = ThreadPoolExecutor(max_workers=max(1, max_concurrency), thread_name_prefix="extractor")
    try:
        futures = {
            pool.submit(
                extractor.run, task, inp, intelligence_id=intelligence_id, id_map=id_map, metadata={"symbol": sym}
            ): sym
            for sym, task, inp, id_map in jobs
        }
        done, not_done = wait(futures, timeout=max(0.0, budget_seconds))
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    annotated_symbols: set[str] = set()
    errors: list[str] = []
    for fut in done:
        sym = futures[fut]
        try:
            outcome = fut.result()
        except Exception as exc:  # Extractor.run is designed not to raise
            summary["failed"] += 1
            errors.append(f"{sym}: {type(exc).__name__}")
            continue
        if outcome.usable:
            _attach(by_symbol[sym], outcome)
            annotated_symbols.add(sym)
        else:
            summary["failed"] += 1
            reason = outcome.error or ("provenance not recorded" if not outcome.recorded else "unknown")
            errors.append(f"{sym}/{outcome.task}: {reason[:120]}")
    summary["unfinished"] = len(not_done)
    summary["annotated"] = len(annotated_symbols)

    model = getattr(extractor.backend, "model", "?")
    provider = getattr(extractor.backend, "provider", "?")
    versions = ", ".join(f"{t.name}@{t.version}/{t.prompt_sha256[:12]}" for t in tasks)
    limitations.append(
        f"LLM_SHADOW: llm_* fields are shadow features from {provider}:{model} ({versions}); "
        f"NOT used for status, catalyst_type or ranking boost until promoted"
    )
    if summary["failed"]:
        limitations.append(
            f"LLM_EXTRACTOR_DEGRADED: {summary['failed']}/{len(jobs)} extractor runs invalid or "
            f"unrecorded — deterministic classification unaffected ({'; '.join(errors[:5])})"
        )
    if not_done:
        limitations.append(
            f"LLM_EXTRACTOR_BUDGET: {len(not_done)}/{len(jobs)} extractor runs did not finish "
            f"within {budget_seconds:.0f}s ({time.monotonic() - started:.1f}s elapsed)"
        )
    return summary
