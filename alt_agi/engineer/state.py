"""Per-ET-day PR counters (daily cap) in the work volume."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")


def et_day(now: datetime | None = None) -> str:
    return (now or datetime.now(ET)).astimezone(ET).date().isoformat()


class State:
    def __init__(self, path: Path) -> None:
        self.path = path

    def _load(self) -> dict:
        try:
            return json.loads(self.path.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            return {}

    def count(self, task: str, day: str) -> int:
        return int(self._load().get(day, {}).get(task, 0))

    def bump(self, task: str, day: str) -> None:
        data = {d: v for d, v in self._load().items() if d >= day[:8]}  # keep this month
        data.setdefault(day, {})[task] = data.get(day, {}).get(task, 0) + 1
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, sort_keys=True))
        tmp.replace(self.path)
