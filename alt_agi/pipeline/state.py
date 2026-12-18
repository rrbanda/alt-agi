"""Pipeline runtime state — owned by ``alt_agi.runtime.AppRuntime`` (no module globals).

``state()`` is this process's :class:`PipelineState`: the premarket jobs' in-memory
per-session de-dup markers, the throttled poll-failure counters, the run log behind
GET /v1/pipeline/status and /runs, and the dedicated skill executors.
"""

from __future__ import annotations

import asyncio
import threading
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from alt_agi.config import settings
from alt_agi.runtime import get_runtime


def _initial_status() -> dict[str, Any]:
    return {
        "enabled": False,
        "running": False,
        "last_check": None,
        "last_run_session": None,
        "last_run_result": None,
        "last_error": None,
        "total_runs": 0,
        "total_errors": 0,
    }


@dataclass
class PipelineState:
    """Per-process runtime state of the pipeline (owned by ``alt_agi.runtime.AppRuntime``).

    The ``last_*`` markers are the in-memory per-session de-dup state of the premarket
    jobs (lost on restart; the jobs re-check the store where it matters). ``run_log`` /
    ``status`` back GET /v1/pipeline/status and /runs.
    """

    last_auto_import_date: str | None = None  # prevents duplicate imports per session day
    last_premarket_scan_date: str | None = None  # "<date>:early" / "<date>:late"
    last_premarket_regime_date: str | None = None  # one premarket regime per session day
    last_premarket_regime_attempt: float | None = None  # time.monotonic() of the last attempt
    last_event_calendar_key: str | None = None  # "<date>:early" / "<date>:late"
    last_eligibility_halt_slot: str | None = None  # "<date>:<HH:MM>" of the last 5-min slot run
    halt_refresh_task: asyncio.Task | None = None  # in-flight background halt re-check, if any
    counters_session: str | None = None  # ET session date the failure counters belong to
    # consecutive poll-failure counters per kind (see _warn_throttled)
    poll_failures: dict[str, int] = field(default_factory=dict)
    run_log: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=100))
    status: dict[str, Any] = field(default_factory=_initial_status)
    # Dedicated, bounded executor for pipeline skill execution. Provider calls that hang
    # (yfinance, SEC, TradingView) occupy at most PIPELINE_EXECUTOR_WORKERS threads here and
    # can never starve the default executor that API request handlers use.
    executor: ThreadPoolExecutor | None = None
    # Own single thread: the halt re-check never takes a worker from the chain's pool.
    halt_executor: ThreadPoolExecutor | None = None
    executor_lock: threading.Lock = field(default_factory=threading.Lock)

    def get_executor(self) -> ThreadPoolExecutor:
        with self.executor_lock:
            if self.executor is None:
                self.executor = ThreadPoolExecutor(
                    max_workers=max(1, settings.PIPELINE_EXECUTOR_WORKERS),
                    thread_name_prefix="pipeline",
                )
            return self.executor

    def get_halt_executor(self) -> ThreadPoolExecutor:
        with self.executor_lock:
            if self.halt_executor is None:
                self.halt_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pipeline-halts")
            return self.halt_executor

    def abandon_halt_executor(self) -> None:
        """Drop the (possibly hung) single-thread halts executor; the next slot gets a fresh one."""
        with self.executor_lock:
            stale, self.halt_executor = self.halt_executor, None
        if stale is not None:
            stale.shutdown(wait=False, cancel_futures=True)

    def close(self) -> None:
        """Shut both executors down (without waiting); the next use creates fresh ones."""
        with self.executor_lock:
            if self.executor is not None:
                self.executor.shutdown(wait=False, cancel_futures=True)
                self.executor = None
            if self.halt_executor is not None:
                self.halt_executor.shutdown(wait=False, cancel_futures=True)
                self.halt_executor = None


def state() -> PipelineState:
    """This process's pipeline runtime state."""
    return get_runtime().slot(PipelineState)


__all__ = ["PipelineState", "state"]
