"""A restart across the backup slot runs a catch-up backup soon after start (not the next trading day)."""

import json
from datetime import UTC, datetime, timedelta

from alt_agi.scheduler.core import CatchUpDailyAtET
from alt_agi.storage.backup import missed_backup_slot

FRI_SLOT = datetime(2026, 12, 18, 21, 30, tzinfo=UTC)  # Fri 2026-12-18 16:30 ET


def _backup(root, created: datetime) -> None:
    d = root / f"alt-agi-{created.strftime('%Y%m%dT%H%M%SZ')}"
    d.mkdir()
    (d / "manifest.json").write_text(json.dumps({"created_at": created.isoformat()}))


def test_a_slot_with_no_backup_after_it_is_missed(tmp_path):
    sat = datetime(2026, 12, 19, 15, 0, tzinfo=UTC)
    assert missed_backup_slot(sat, str(tmp_path), "16:30") is True  # never backed up
    _backup(tmp_path, FRI_SLOT - timedelta(days=1))
    assert missed_backup_slot(sat, str(tmp_path), "16:30") is True  # only Thursday's
    _backup(tmp_path, FRI_SLOT + timedelta(hours=4))  # Friday's, late
    assert missed_backup_slot(sat, str(tmp_path), "16:30") is False
    assert missed_backup_slot(sat + timedelta(days=1), str(tmp_path), "16:30") is False  # weekend: no slot


def test_the_trigger_catches_up_once_at_start_then_follows_the_schedule():
    now = datetime(2026, 12, 19, 15, 0, tzinfo=UTC)
    missed = CatchUpDailyAtET(lambda: "16:30", missed=lambda _now: True)
    assert missed.first(now) == now + timedelta(seconds=120)
    assert missed.next(now) == datetime(2026, 12, 21, 21, 30, tzinfo=UTC)  # Monday's slot
    on_time = CatchUpDailyAtET(lambda: "16:30", missed=lambda _now: False)
    assert on_time.first(now) == datetime(2026, 12, 21, 21, 30, tzinfo=UTC)
