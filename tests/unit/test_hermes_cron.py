"""Hermes cron provisioning (deploy tooling): the job file, the sync plan, the skill export."""

from __future__ import annotations

from pathlib import Path

import pytest

from alt_agi.ops import hermes_cron as hc


def test_repo_job_file_is_valid_and_spaced():
    all_jobs = hc.load_jobs()
    jobs = [j for j in all_jobs if not j.event_only]
    assert {j.skills[0] for j in jobs} == {
        "premarket-check",
        "session-debrief",
        "regime-review",
        "catalyst-review",
        "pipeline-audit",
        "strategy-optimization",
        "weekly-review",
        "profile-review",
    }
    [event] = [j for j in all_jobs if j.event_only]
    assert event.skills[0] == "alert-investigation" and "paused" not in event.body()
    assert event.schedule == hc.EVENT_ONLY_SCHEDULE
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
        {**j.body(), "id": f"j{i}", "schedule_display": j.schedule, "enabled": True, "state": "scheduled"}
        for i, j in enumerate(desired)
    ]
    assert hc.plan(desired, live, prune=True) == []


def test_export_skills_copies_every_reviewed_skill(tmp_path: Path):
    names = hc.export_skills(tmp_path / "out")
    assert "altagi-context" in names and "pipeline-audit" in names
    assert (tmp_path / "out" / "pipeline-audit" / "SKILL.md").read_text() == (
        hc.SKILLS_DIR / "pipeline-audit" / "SKILL.md"
    ).read_text()


def test_event_only_job_stays_enabled_on_a_never_due_interval():
    """Hermes refuses to fire a paused job from a webhook route (2026-12-19: the first alert
    forward was refused), so the event-only job is enabled on a ~10-year interval."""
    event = next(j for j in hc.load_jobs() if j.event_only)
    assert event.body()["schedule"] == "every 5256000m"
    # the old paused job (pause markers left) is converged through /resume, never a bare PATCH
    live = [
        {
            **event.body(),
            "id": "e1",
            "schedule_display": "0 0 1 1 *",
            "enabled": False,
            "state": "paused",
            "paused_reason": "event-only",
        }
    ]
    assert hc.plan([event], live, prune=False) == [("update", "e1", {"schedule": "every 5256000m", hc.RESUME: True})]


def test_sync_resumes_through_the_resume_endpoint():
    import httpx  # noqa: PLC0415

    event = next(j for j in hc.load_jobs() if j.event_only)
    calls: list[tuple[str, str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json  # noqa: PLC0415

        body = json.loads(request.content or b"{}")
        calls.append((request.method, request.url.path, body))
        if request.method == "GET":
            jobs = (
                []
                if "/p/" in request.url.path
                else [
                    {**j.body(), "id": f"j{i}", "schedule_display": j.schedule, "enabled": True, "state": "scheduled"}
                    for i, j in enumerate(hc.load_jobs())
                    if j.profile is None and not j.event_only
                ]
                + [
                    {
                        **event.body(),
                        "id": "e1",
                        "schedule_display": "0 0 1 1 *",
                        "enabled": False,
                        "state": "paused",
                        "paused_reason": "event-only",
                    }
                ]
            )
            return httpx.Response(200, json={"jobs": jobs})
        return httpx.Response(200, json={})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    hc.sync("http://h", client, prune=False, apply=True)
    writes = [(m, p, b) for m, p, b in calls if m != "GET" and "/p/" not in p]
    assert ("PATCH", "/api/jobs/e1", {"schedule": "every 5256000m"}) in writes
    assert ("POST", "/api/jobs/e1/resume", {}) in writes
    assert not any(m == "PATCH" and "enabled" in b for m, p, b in writes)


def test_export_hermes_config_writes_profile_and_skills(tmp_path: Path):
    out = hc.export_hermes_config(tmp_path / "hermes")
    assert (tmp_path / "hermes" / "config.yaml").read_text() == hc.PROFILE_FILE.read_text()
    assert (
        "pipeline-audit" in out["skills"] and (tmp_path / "hermes" / "skills" / "altagi-context" / "SKILL.md").is_file()
    )
    assert out["profiles"] == ["altagi-public"]
    public = (tmp_path / "hermes" / "profiles" / "altagi-public" / "config.yaml").read_text()
    assert "ALT_AGI_HERMES_PUBLIC_TOKEN" in public and "routes:" not in public


def test_account_jobs_post_results_and_failures_to_the_mattermost_home_channel():
    """Hermes-native delivery: account-profile jobs post their final reply (and failure notices) to
    the Mattermost home channel (#trading); public-profile jobs stay local — that profile must never
    hold a Mattermost identity (it would also receive chat, i.e. account data)."""
    jobs = hc.load_jobs()
    for job in jobs:
        body = job.body()
        if job.profile == "altagi-public":
            assert body["deliver"] == "local"
        else:
            assert body["deliver"] == "mattermost" and "failure_deliver" not in body  # failures ride deliver
        assert "run <run_id>" in job.prompt and "one-sentence verdict" in job.prompt
    [event] = [j for j in jobs if j.event_only]
    assert "Name the alert" in event.prompt


def test_sync_switches_live_local_jobs_to_mattermost_delivery():
    desired = [j for j in hc.load_jobs() if j.profile is None and not j.event_only][:1]
    live = [{**desired[0].body(), "id": "j1", "schedule_display": desired[0].schedule, "enabled": True,
             "deliver": "local"}]
    assert hc.plan(desired, live, prune=False) == [("update", "j1", {"deliver": "mattermost"})]


def test_a_job_may_set_its_delivery(tmp_path: Path):
    f = tmp_path / "jobs.yaml"
    f.write_text("jobs:\n  - {name: altagi-x, skill: session-debrief, schedule: '0 16 * * 1-5', deliver: local}\n")
    [job] = hc.load_jobs(f)
    assert job.body()["deliver"] == "local"
