"""Hermes cron provisioning (deploy tooling): the job file, the sync plan, the skill export."""

from __future__ import annotations

from pathlib import Path

import pytest

from alt_agi.ops import hermes_cron as hc


def test_repo_job_file_is_valid_and_spaced():
    all_jobs = hc.load_jobs()
    jobs = [j for j in all_jobs if not j.event_only]
    assert {j.skills[0] for j in jobs} == {
        "premarket-check", "session-debrief", "regime-review", "catalyst-review", "pipeline-audit",
        "strategy-optimization", "weekly-review",
    }
    [event] = [j for j in all_jobs if j.event_only]
    assert event.skills[0] == "alert-investigation" and event.body()["paused"] is True
    assert "subject=" in event.prompt
    public = {j.skills[0] for j in all_jobs if j.profile == "altagi-public"}
    assert public == {"premarket-check", "regime-review", "catalyst-review"}
    assert all(j.skills[1] == "altagi-context" and j.timezone == "America/New_York" for j in jobs)
    assert all("begin_run" in j.prompt and "end_run" in j.prompt for j in jobs)
    daily = [j for j in jobs if j.schedule.endswith("1-5")]
    minutes = sorted(int(j.schedule.split()[1]) * 60 + int(j.schedule.split()[0]) for j in daily)
    assert all(b - a >= 15 for a, b in zip(minutes, minutes[1:], strict=False))  # > the 870 s run budget


def test_job_file_rules(tmp_path: Path):
    bad = tmp_path / "jobs.yaml"
    bad.write_text("jobs:\n  - {name: debrief, skill: session-debrief, schedule: '0 16 * * 1-5'}\n")
    with pytest.raises(ValueError, match="altagi-"):
        hc.load_jobs(bad)
    bad.write_text("jobs:\n  - {name: altagi-x, skill: no-such-skill, schedule: '0 16 * * 1-5'}\n")
    with pytest.raises(ValueError, match="no skills/no-such-skill"):
        hc.load_jobs(bad)


def test_plan_creates_updates_and_prunes():
    desired = hc.load_jobs()[:2]
    live = [
        {**desired[1].body(), "id": "j2", "schedule_display": "0 18 * * 1-5", "enabled": True},
        {"id": "j9", "name": "altagi-retired", "enabled": True},
        {"id": "j8", "name": "someone-elses-job", "enabled": True},
    ]
    actions = hc.plan(desired, live, prune=True)
    assert ("create", desired[0].name, desired[0].body()) in actions
    assert ("update", "j2", {"schedule": desired[1].schedule}) in actions
    assert ("disable", "j9", {"enabled": False}) in actions
    assert not any(ref == "j8" for _, ref, _ in actions)  # never touches jobs it does not own
    assert hc.plan(desired, live, prune=False)[-1][0] != "disable"


def test_plan_is_empty_when_up_to_date():
    desired = hc.load_jobs()
    live = [
        {**j.body(), "id": f"j{i}", "schedule_display": j.schedule, "enabled": not j.event_only}
        for i, j in enumerate(desired)
    ]
    assert hc.plan(desired, live, prune=True) == []


def test_export_skills_copies_every_reviewed_skill(tmp_path: Path):
    names = hc.export_skills(tmp_path / "out")
    assert "altagi-context" in names and "pipeline-audit" in names
    assert (tmp_path / "out" / "pipeline-audit" / "SKILL.md").read_text() == (
        hc.SKILLS_DIR / "pipeline-audit" / "SKILL.md"
    ).read_text()


def test_event_only_job_is_kept_paused():
    event = next(j for j in hc.load_jobs() if j.event_only)
    live = [{**event.body(), "id": "e1", "schedule_display": event.schedule, "enabled": True}]
    assert hc.plan([event], live, prune=False) == [("update", "e1", {"enabled": False})]


def test_export_hermes_config_writes_profile_and_skills(tmp_path: Path):
    out = hc.export_hermes_config(tmp_path / "hermes")
    assert (tmp_path / "hermes" / "config.yaml").read_text() == hc.PROFILE_FILE.read_text()
    assert "pipeline-audit" in out["skills"] and (tmp_path / "hermes" / "skills" / "altagi-context" / "SKILL.md").is_file()
    assert out["profiles"] == ["altagi-public"]
    public = (tmp_path / "hermes" / "profiles" / "altagi-public" / "config.yaml").read_text()
    assert "ALT_AGI_HERMES_PUBLIC_TOKEN" in public and "routes:" not in public
