"""AppRuntime — the per-process container for mutable runtime state.

Background jobs, caches, throttles and de-dup markers used to live in module globals
scattered over the code base (``runner._last_premarket_scan_date``, ``service._active``,
the gateway probe cache, ...). They now live in typed state objects owned by one
``AppRuntime``; each module reaches its own state through an accessor
(``runner.state()``, ``service.state()``, ...) instead of a module global.

The container is generic so it sits at the bottom of the layering: a module registers
nothing, it asks for ``get_runtime().slot(MyState)`` and gets the one instance of
``MyState`` for this runtime (created on first use with ``MyState()``). ``main.lifespan``
attaches the runtime (and the scheduler it owns) to ``app.state.runtime``; tests get a
fresh runtime per test from ``reset_runtime()`` (tests/conftest.py).
"""

from __future__ import annotations

import threading
from typing import Any, TypeVar

T = TypeVar("T")


class AppRuntime:
    """Typed state slots for one process (one FastAPI app)."""

    def __init__(self) -> None:
        self._slots: dict[type, Any] = {}
        self._lock = threading.Lock()  # slots are created from worker threads too
        self.scheduler: Any = None  # alt_agi.scheduler.Scheduler while the app runs

    def slot(self, cls: type[T]) -> T:
        """The ``cls`` state object of this runtime (created with ``cls()`` on first use)."""
        try:
            return self._slots[cls]
        except KeyError:
            with self._lock:
                if cls not in self._slots:
                    self._slots[cls] = cls()
                return self._slots[cls]

    def close(self) -> None:
        """Release resources held by state objects (executors) — idempotent."""
        for obj in list(self._slots.values()):
            close = getattr(obj, "close", None)
            if callable(close):
                close()


class _Holder:
    """The composition root's single reference to the current runtime."""

    current: AppRuntime = AppRuntime()


def get_runtime() -> AppRuntime:
    return _Holder.current


def reset_runtime() -> AppRuntime:
    """Replace the runtime with a fresh one (tests; a restart in-process). Resources of
    the previous runtime are released."""
    old, _Holder.current = _Holder.current, AppRuntime()
    old.close()
    return _Holder.current


__all__ = ["AppRuntime", "get_runtime", "reset_runtime"]
