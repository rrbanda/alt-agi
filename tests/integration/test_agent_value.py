"""Agent value measurement: findings extracted from advisory records, human review,
the value report and the alert gauges (migration 10)."""

from __future__ import annotations

from datetime import datetime

from alt_agi.agent_tier import service
from alt_agi.agent_tier.value import agent_value, refresh_metrics
from alt_agi.storage.agent_findings import AgentFindingsRepo, normalize_statement
from alt_agi.storage.agent_runs import AgentRunRepo
from alt_agi.storage.duckdb_database import LATEST_SCHEMA_VERSION
from tests.integration.test_agent_tier import (  # noqa: F401 — fixtures
    ADMIN_TOK,
    ET,
    HERMES_TOK,
    READ_TOK,
    RESEARCH_TOK,
    H,
    _activate,
    _advisory,
    _ledger_entry,
    _seed_exec_snapshot,
    auth_on,
    client,
    db,
    mcp_session,
)


async def test_migration_10_creates_agent_findings(db):
    assert LATEST_SCHEMA_VERSION >= 10
    cols = {r[0] for r in await db.run_async(lambda: db._db.execute("DESCRIBE agent_findings").fetchall())}
    assert {
        "finding_id",
        "run_id",
        "intelligence_id",
        "kind",
        "statement",
        "grounded_in",
        "status",
        "reviewer",
        "review_note",
        "actioned_ref",
        "created_at",
        "reviewed_at",
        "occurrences",
    } <= cols


def test_normalization_merges_restatements_only():
    """Case, punctuation, whitespace and ISO dates are ignored; numbers are NOT (M4)."""
    a = normalize_statement("VIX closed at 27.4 on 2026-12-15 — the override is undocumented!")
    b = normalize_statement("vix closed at 27.4 on 2026-12-16:  the override is UNDOCUMENTED")
    c = normalize_statement("VIX closed at 31.0 on 2026-12-16: the override is undocumented")
    d = normalize_statement("VIX closed at 27.4; breadth disagrees with the regime")
    assert a == b and a != c and a != d


async def _seed_vix_snapshot(client) -> None:
    from tests.integration.test_agent_tier import PIPE_TOK
    from tests.integration.test_data_integrity import _snap

    r = await client.post(
        "/v1/snapshots",
        json=_snap("snap-vix-1", snapshot_type="MARKET", payload={"vix": [27.4, 31.2], "override_threshold": 25}),
        headers=H(PIPE_TOK),
    )
    assert r.status_code == 201, r.text


async def _publish_review(sess, ev_id: str, *, disagreement: str, hypothesis: str, question: str):
    res = await sess.call_tool(
        "publish_advisory_analysis",
        {
            "skill_name": "regime-review",
            "analysis_kind": "REGIME_REVIEW",
            "summary": "Regime review",
            "session_date": "2026-12-15",
            "observations": [{"statement": "Record says BULLISH", "grounded_in": [ev_id]}],
            "disagreements": [{"statement": disagreement, "grounded_in": [ev_id]}],
            "hypotheses": [{"statement": hypothesis, "grounded_in": [ev_id], "test_plan": "replay 60 sessions"}],
            "open_questions": [question],
        },
    )
    assert not res.is_error, res.content
    return res.structured_content["id"]


async def test_agent_advisory_populates_findings_and_dedupes_across_days(db, client):
    await _seed_vix_snapshot(client)
    run1 = await _activate("agr_valuerun0001", skill="regime-review")
    async with mcp_session(HERMES_TOK) as sess:
        ev = (await sess.call_tool("get_snapshot", {"snapshot_id": "snap-vix-1"})).structured_content["evidence_id"]
        intel1 = await _publish_review(
            sess,
            ev,
            disagreement="VIX closed at 27.4 but the record does not document the VIX>25 override.",
            hypothesis="A VIX>25 override should downgrade sizing",
            question="Is breadth computed pre-open?",
        )
    repo = AgentFindingsRepo(db)
    items = await repo.list()
    assert sorted(i["kind"] for i in items) == ["disagreement", "hypothesis", "open_question"]
    dis = next(i for i in items if i["kind"] == "disagreement")
    assert dis["run_id"] == run1 and dis["intelligence_id"] == intel1 and dis["status"] == "open"
    assert dis["grounded_in"] == [ev] and dis["skill"] == "regime-review" and dis["occurrences"] == 1
    assert dis["environment"] == "paper" and dis["strategy_id"] == "ALT-ORB-01"
    hyp = next(i for i in items if i["kind"] == "hypothesis")
    assert hyp["details"] == {"test_plan": "replay 60 sessions"}
    assert next(i for i in items if i["kind"] == "open_question")["details"] == {"ungrounded": True}

    # next day: the same disagreement restated (other case/punctuation) counts once; the
    # same sentence with a DIFFERENT number is a different finding (numbers are kept).
    await AgentRunRepo(db).finish(run1, status="completed")
    run2 = await _activate("agr_valuerun0002", skill="regime-review")
    async with mcp_session(HERMES_TOK) as sess:
        ev = (await sess.call_tool("get_snapshot", {"snapshot_id": "snap-vix-1"})).structured_content["evidence_id"]
        await _publish_review(
            sess,
            ev,
            disagreement="vix closed at 27.4, but the record does NOT document the VIX>25 override",
            hypothesis="A VIX>25 override should downgrade sizing!",
            question="Is breadth computed pre-open?",
        )
    items = await repo.list()
    assert len(items) == 3
    dis = next(i for i in items if i["kind"] == "disagreement")
    assert dis["occurrences"] == 2 and dis["last_run_id"] == run2 and dis["run_id"] == run1
    assert next(i for i in items if i["kind"] == "open_question")["occurrences"] == 2
    await AgentRunRepo(db).finish(run2, status="completed")
    run3 = await _activate("agr_valuerun0003", skill="regime-review")
    async with mcp_session(HERMES_TOK) as sess:
        ev = (await sess.call_tool("get_snapshot", {"snapshot_id": "snap-vix-1"})).structured_content["evidence_id"]
        await _publish_review(
            sess,
            ev,
            disagreement="VIX closed at 31.2 but the record does not document the VIX>25 override.",
            hypothesis="A VIX>25 override should downgrade sizing",
            question="Is breadth computed pre-open?",
        )
    items = await repo.list()
    assert len([i for i in items if i["kind"] == "disagreement"]) == 2
    assert run3


async def test_findings_dedupe_is_scoped_by_strategy_and_skill(db):
    repo = AgentFindingsRepo(db)
    typed = {"disagreements": [{"statement": "Same claim", "grounded_in": ["ev_1"]}]}
    for i, (strategy, skill) in enumerate(
        [
            ("ALT-ORB-01", "regime-review"),
            ("ALT-ORB-02", "regime-review"),
            ("ALT-ORB-01", "catalyst-review"),
            ("ALT-ORB-01", "regime-review"),
        ]
    ):
        await repo.record_from_advisory(
            intelligence_id=f"i{i}",
            run_id="agr_x",
            typed_output=typed,
            skill=skill,
            session_date="2026-12-15",
            strategy_id=strategy,
            environment="paper",
        )
    items = await repo.list()
    assert len(items) == 3 and sorted(i["occurrences"] for i in items) == [1, 1, 2]


async def test_non_agent_advisory_creates_no_findings(db, client):
    body = _advisory("research-adv-1", "research-run-1")
    body["typed_output"] = {**body["typed_output"], "open_questions": ["Why?"]}
    r = await client.post("/v1/intelligence", json=body, headers=H(RESEARCH_TOK))
    assert r.status_code == 201, r.text
    assert await AgentFindingsRepo(db).list() == []


async def _seed_findings(
    db, n: int, *, run_id: str = "agr_seed0001", verified: bool = True, environment: str = "paper"
) -> list[str]:
    runs = AgentRunRepo(db)
    if await runs.get(run_id) is None:
        await runs.create(
            run_id=run_id,
            skill="session-debrief",
            trigger="test",
            args={"environment": environment},
            session_date="2026-12-15",
            requested_by="test",
        )
        await runs.finish(run_id, status="completed", verified=verified)
    repo = AgentFindingsRepo(db)
    for i in range(n):
        await repo.record_from_advisory(
            intelligence_id=f"intel-{run_id}-{i}",
            run_id=run_id,
            typed_output={
                "disagreements": [
                    {"statement": f"distinct claim {chr(97 + i % 26)} {'x' * (i // 26)}", "grounded_in": ["ev_1"]}
                ]
            },
            skill="session-debrief",
            session_date="2026-12-15",
            strategy_id="ALT-ORB-01",
            environment=environment,
        )
    return [f["finding_id"] for f in await repo.list(limit=500) if f["run_id"] == run_id]


async def test_review_is_admin_only_validated_and_audited(db, client):
    [fid] = await _seed_findings(db, 1)
    body = {"verdict": "confirmed", "note": "Real gap — fixed in the regime record"}
    assert (await client.post(f"/v1/agent/findings/{fid}/review", json=body, headers=H(HERMES_TOK))).status_code == 403
    assert (await client.post(f"/v1/agent/findings/{fid}/review", json=body, headers=H(READ_TOK))).status_code == 403
    r = await client.post(
        f"/v1/agent/findings/{fid}/review", json={"verdict": "actioned", "note": "done"}, headers=H(ADMIN_TOK)
    )
    assert r.status_code == 422 and "actioned_ref" in r.text
    r = await client.post(
        f"/v1/agent/findings/{fid}/review",
        json={"verdict": "actioned", "note": "documented the override", "actioned_ref": "bb69a7d"},
        headers=H(ADMIN_TOK),
    )
    assert r.status_code == 200, r.text
    row = r.json()
    assert row["status"] == "actioned" and row["reviewer"] == "operator" and row["actioned_ref"] == "bb69a7d"
    assert row["reviewed_at"]
    assert (await client.post("/v1/agent/findings/fnd_nope/review", json=body, headers=H(ADMIN_TOK))).status_code == 404
    audit = (await client.get("/v1/audit/admin", headers=H(ADMIN_TOK))).json()["items"]
    assert any(
        a["path"] == f"/v1/agent/findings/{fid}/review" and a["outcome"] == "ALLOWED" and a["actor"] == "operator"
        for a in audit
    )
    assert any(a["path"] == f"/v1/agent/findings/{fid}/review" and a["outcome"] == "DENIED" for a in audit)


async def test_list_findings_filters(db, client):
    ids = await _seed_findings(db, 3)
    await AgentFindingsRepo(db).review(ids[0], verdict="rejected", note="noise", reviewer="op", actioned_ref=None)
    r = await client.get("/v1/agent/findings", params={"status": "open"}, headers=H(READ_TOK))
    assert r.status_code == 200 and r.json()["count"] == 2
    r = await client.get("/v1/agent/findings", params={"kind": "hypothesis"}, headers=H(READ_TOK))
    assert r.json()["count"] == 0
    assert (await client.get("/v1/agent/findings", params={"status": "bogus"}, headers=H(READ_TOK))).status_code == 422
    assert (await client.get(f"/v1/agent/findings/{ids[1]}", headers=H(READ_TOK))).json()["finding_id"] == ids[1]


# ── value report ─────────────────────────────────────────────────────────────


async def _run(db, run_id: str, *, trigger="schedule", status="completed", verified=True, tokens=60_000):
    repo = AgentRunRepo(db)
    await repo.create(
        run_id=run_id,
        skill="session-debrief",
        trigger=trigger,
        args={},
        session_date="2026-12-15",
        requested_by="scheduler",
    )
    if status == "skipped":
        await db.run_async(
            lambda: db._db.execute("UPDATE agent_runs SET status='skipped', error='budget' WHERE run_id=?", [run_id])
        )
        return
    await repo.finish(run_id, status=status, verified=verified, usage={"total_tokens": tokens}, runtime={})


async def test_value_without_runs_says_tier_not_exercised(db, client):
    r = await client.get("/v1/agent/value", headers=H(READ_TOK))
    assert r.status_code == 200
    assert "not being exercised" in r.json()["assessment"]


async def test_value_with_few_reviews_is_not_yet_demonstrated(db, client):
    await _run(db, "agr_r1")
    await _run(db, "agr_r2", trigger="on_demand", status="failed", verified=False, tokens=20_000)
    await _run(db, "agr_r3", status="skipped")
    ids = await _seed_findings(db, 5, run_id="agr_r1")
    await AgentFindingsRepo(db).review(ids[0], verdict="confirmed", note="ok", reviewer="op", actioned_ref=None)
    body = (await client.get("/v1/agent/value", params={"window_days": 30}, headers=H(READ_TOK))).json()
    runs = body["runs"]
    assert runs["total"] == 3 and runs["scheduled"] == 2 and runs["on_demand"] == 1 and runs["skipped"] == 1
    assert runs["attempted"] == 2 and runs["completion_rate"] == 0.5 and runs["verified_rate"] == 0.5
    assert body["tokens"] == {"total": 80_000, "avg_per_run": 40_000, "per_verified_run": 80_000}
    assert body["findings"]["reviewed"] == 1 and body["findings"]["by_status"]["open"] == 4
    assert body["assessment"].startswith("1 reviewed finding(s) (<10)")
    assert "value not yet demonstrated" in body["assessment"]
    assert "Only 50% of attempted runs were verified" in body["assessment"]


async def test_value_demonstrated_and_low_value(db, client):
    for i in range(4):
        await _run(db, f"agr_ok{i}")
    ids = await _seed_findings(db, 12, run_id="agr_ok0")
    repo = AgentFindingsRepo(db)
    for fid in ids[:5]:
        await repo.review(fid, verdict="confirmed", note="real", reviewer="op", actioned_ref=None)
    await repo.review(ids[5], verdict="actioned", note="fixed", reviewer="op", actioned_ref="PR#3")
    for fid in ids[6:]:
        await repo.review(fid, verdict="rejected", note="noise", reviewer="op", actioned_ref=None)
    body = await agent_value(30)
    f = body["findings"]
    assert f["reviewed"] == 12 and f["confirmed_rate"] == 0.5 and f["actioned"] == 1
    assert f["median_hours_to_review"] is not None and f["median_hours_to_review"] >= 0
    assert body["assessment"].startswith("Value demonstrated: 50% of 12 reviewed findings")
    # flip most verdicts to rejected → honest low-value wording
    for fid in ids[:6]:
        await repo.review(fid, verdict="rejected", note="on reflection, noise", reviewer="op", actioned_ref=None)
    assert (await agent_value(30))["assessment"].startswith("Low value: only 0%")


async def test_value_counts_agent_proposed_experiments(db, client):
    await _run(db, "agr_exp1")
    await db.run_async(
        lambda: db._db.execute(
            "INSERT INTO experiments (experiment_id, hypothesis, spec, created_at, recorded_at) VALUES "
            "('exp-agent', 'h', ?, now(), now()), ('exp-human', 'h', ?, now(), now())",
            ['{"status": "PROPOSED", "producer_run_id": "agr_exp1"}', '{"status": "PROPOSED", "producer_run_id": "r"}'],
        )
    )
    exp = (await agent_value(30))["experiments"]
    assert exp["proposed"] == 1 and exp["items"][0]["experiment_id"] == "exp-agent"
    assert exp["by_status"] == {"PROPOSED": 1} and exp["with_results"] == 0


# ── alert gauges ─────────────────────────────────────────────────────────────


def _gauge(metric, **labels) -> float:
    return (metric.labels(**labels) if labels else metric)._value.get()


async def test_refresh_metrics_flags_missing_failed_and_backlog(db, monkeypatch):
    from alt_agi import observability as obs

    # 17:00 ET on a trading day: debrief failed, regime-review missing, catalyst-review not yet late
    now = datetime(2026, 12, 15, 16, 52, tzinfo=ET)
    repo = AgentRunRepo(db)
    await repo.create(
        run_id="agr_dbf",
        skill="session-debrief",
        trigger="schedule",
        args={},
        session_date="2026-12-15",
        requested_by="scheduler",
    )
    await repo.finish("agr_dbf", status="completed", verified=False, error="unverified: ...")
    ids = await _seed_findings(db, 2)
    await db.run_async(
        lambda: db._db.execute(
            "UPDATE agent_findings SET created_at = created_at - INTERVAL 8 DAY WHERE finding_id=?", [ids[0]]
        )
    )
    await AgentFindingsRepo(db).review(ids[1], verdict="confirmed", note="ok", reviewer="op", actioned_ref=None)
    await refresh_metrics(now)
    assert _gauge(obs.AGENT_SCHEDULED_FAILED, skill="session-debrief") == 1
    assert _gauge(obs.AGENT_SCHEDULED_MISSING, skill="session-debrief") == 0
    assert _gauge(obs.AGENT_SCHEDULED_MISSING, skill="regime-review") == 1
    assert _gauge(obs.AGENT_SCHEDULED_MISSING, skill="catalyst-review") == 0  # 16:25 + 30 min not reached
    assert _gauge(obs.AGENT_FINDINGS, status="open") == 1 and _gauge(obs.AGENT_FINDINGS, status="confirmed") == 1
    assert _gauge(obs.AGENT_FINDINGS_OLDEST_OPEN_AGE) > 7 * 86400
    # weekend: nothing is missing
    await refresh_metrics(datetime(2026, 12, 19, 18, 0, tzinfo=ET))
    assert _gauge(obs.AGENT_SCHEDULED_MISSING, skill="regime-review") == 0


async def test_missed_slot_skip_still_counts_as_missing(db, monkeypatch):
    """An outage from 16:00 to 20:30 ET: the slots are recorded skipped("missed: after
    cutoff"), which must keep AGENT_SCHEDULED_MISSING raised (and not set FAILED)."""
    from alt_agi import observability as obs
    from alt_agi.agent_tier import service

    monkeypatch.setattr(service.settings, "AGENT_SCHEDULE", "session-debrief@16:15,regime-review@16:20")
    late = datetime(2026, 12, 15, 20, 30, tzinfo=ET)
    await service.maybe_start_scheduled(late)
    rows = await AgentRunRepo(db).attempts_for(skill="regime-review", trigger="schedule", session_date="2026-12-15")
    assert [r["status"] for r in rows] == ["skipped"]
    await refresh_metrics(late)
    for skill in ("session-debrief", "regime-review"):
        assert _gauge(obs.AGENT_SCHEDULED_MISSING, skill=skill) == 1
        assert _gauge(obs.AGENT_SCHEDULED_FAILED, skill=skill) == 0
    # another skip reason (not a missed slot) is not "missing"
    await db.run_async(
        lambda: db._db.execute("UPDATE agent_runs SET error='invalid scope: environment' WHERE skill='regime-review'")
    )
    await refresh_metrics(late)
    assert _gauge(obs.AGENT_SCHEDULED_MISSING, skill="regime-review") == 0


def test_value_measurement_stays_off_the_order_path():
    """The value report and findings never feed the deterministic chain."""
    import inspect

    from alt_agi.pipeline import deterministic, runner

    for mod in (deterministic, runner):
        src = inspect.getsource(mod)
        assert "agent_findings" not in src and "agent_value" not in src
    assert service.AGENT_SKILLS.isdisjoint({"market-regime", "catalyst-research", "opportunity-ranking"})


# ── Hermes-cron runs are alerted too (agentic-first: AGENT_SCHEDULE is empty) ──


def test_cron_time_today_parses_the_job_schedules():
    mon = datetime(2026, 12, 21, 9, 0, tzinfo=ET)  # Monday
    fri = datetime(2026, 12, 18, 9, 0, tzinfo=ET)  # Friday
    assert service._cron_time_today("50 8 * * 1-5", mon) == "08:50"
    assert service._cron_time_today("45 17 * * 5", mon) is None
    assert service._cron_time_today("45 17 * * 5", fri) == "17:45"
    assert service._cron_time_today("every 5256000m", mon) is None  # event-only interval
    assert service._cron_time_today("0 9 1 * *", mon) is None  # day-of-month: not expected daily


async def test_hermes_cron_runs_raise_missing_and_failed(db, monkeypatch):
    from alt_agi import observability as obs

    monkeypatch.setattr(service.settings, "AGENT_SCHEDULE", "")  # Hermes cron owns the schedule
    now = datetime(2026, 12, 21, 17, 10, tzinfo=ET)  # Monday 17:10 ET (trading day)
    repo = AgentRunRepo(db)
    # premarket-check 08:50 ran verified; session-debrief 16:20 failed; regime-review 16:36 never ran
    await repo.create(
        run_id="agr_pm",
        skill="premarket-check",
        trigger="harness",
        args={},
        session_date="2026-12-21",
        requested_by="hermes-public",
    )
    await repo.finish("agr_pm", status="completed", verified=True)
    await repo.create(
        run_id="agr_sd",
        skill="session-debrief",
        trigger="harness",
        args={},
        session_date="2026-12-21",
        requested_by="hermes",
    )
    await repo.finish("agr_sd", status="error", verified=False, error="LLM 503 no healthy upstream")
    await refresh_metrics(now)
    assert _gauge(obs.AGENT_SCHEDULED_MISSING, skill="premarket-check") == 0
    assert _gauge(obs.AGENT_SCHEDULED_FAILED, skill="premarket-check") == 0
    assert _gauge(obs.AGENT_SCHEDULED_FAILED, skill="session-debrief") == 1
    assert _gauge(obs.AGENT_SCHEDULED_MISSING, skill="regime-review") == 1  # 16:36 + grace passed
    assert _gauge(obs.AGENT_SCHEDULED_MISSING, skill="pipeline-audit") == 0  # 17:08 not yet due
    # the event-only alert job is never "expected"
    entries = await service.harness_schedule_state(now)
    assert "alert-investigation" not in {e["skill"] for e in entries}
    # weekend: nothing expected
    assert await service.harness_schedule_state(datetime(2026, 12, 19, 18, 0, tzinfo=ET)) == []


async def test_staff_review_is_expected_only_on_the_months_first_session(db):
    """#134: altagi-staff-review fires every weekday but begin_run refuses it except on the month's
    first trading day, so the scheduled-run gauges expect it only then."""
    def jobs(now):
        return {e.get("job") for e in entries[now]}

    entries = {}
    for now in (datetime(2026, 12, 15, 13, 30, tzinfo=ET), datetime(2026, 12, 1, 13, 30, tzinfo=ET)):
        entries[now] = await service.harness_schedule_state(now)
    mid, first = entries
    assert "altagi-staff-review" not in jobs(mid)  # a mid-month session: not expected, no false alert
    assert "altagi-staff-review" in jobs(first)  # the month's first trading day: expected
    assert "altagi-chief-brief" in jobs(mid) and "altagi-chief-brief" in jobs(first)  # daily jobs unaffected
