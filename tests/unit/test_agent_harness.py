"""Agent harness against a fake Hermes API server speaking the real /v1/runs wire format."""
from __future__ import annotations

import json

import pytest

from alt_agi.adapters import agent_harness
from tests.fakes.fake_hermes import API_KEY, FakeHermes, completed_scenario

SKILL_TEXT = "# session-debrief\nReviewed procedure."


@pytest.fixture(scope="module")
def hermes():
    fake = FakeHermes().start()
    yield fake
    fake.stop_server()


@pytest.fixture(autouse=True)
def _reset(hermes):
    hermes.scenario = []
    hermes.submissions.clear()
    hermes.submit_headers.clear()
    hermes.stops.clear()
    hermes.approvals.clear()


async def _run(hermes, skill="session-debrief", timeout=10.0, args=None):
    return await agent_harness.run_skill(
        hermes.base_url, API_KEY, skill, args or {"session_date": "2026-12-15"},
        session_ref="agr_test123", total_timeout=timeout, skill_text=SKILL_TEXT,
    )


async def test_completed_run_captures_usage_tools_and_skill_load(hermes):
    hermes.scenario = completed_scenario("session-debrief",
                                         tools=["mcp_altagi_get_session_summary",
                                                "mcp_altagi_publish_session_debrief"])
    res = await _run(hermes)
    assert res.status == "completed", res.error
    assert res.run_id and res.run_id.startswith("run_")
    assert res.skill_loaded is True
    assert res.tools_called == ["mcp_altagi_get_session_summary", "mcp_altagi_publish_session_debrief"]
    assert res.usage["total_tokens"] == 1500
    assert res.runtime["model"] == "fake-model"
    assert res.output == "debrief published"
    assert not hermes.stops


async def test_submit_body_is_explicit_skill_invocation_not_slash_command(hermes):
    hermes.scenario = completed_scenario("session-debrief")
    await _run(hermes, args={"session_date": "2026-12-15", "strategy_id": "ALT-ORB-01"})
    body = hermes.submissions[0]
    assert not body["input"].startswith("/")  # API server does not expand slash commands
    assert "skill_view" not in body["input"] and "<alt_agi_skill" not in body["input"]
    # trusted procedure in instructions (after the system instructions), never in input
    instr = body["instructions"]
    assert instr.startswith(agent_harness.SYSTEM_INSTRUCTIONS)
    assert '<alt_agi_skill name="session-debrief">\n' + SKILL_TEXT + "\n</alt_agi_skill>" in instr
    assert "2026-12-15" not in instr  # args never reach the instructions
    block = body["input"].split("```json\n", 1)[1].split("\n```", 1)[0]
    assert json.loads(block) == {"session_date": "2026-12-15", "strategy_id": "ALT-ORB-01"}
    assert body["session_id"] == "agr_test123"
    assert "untrusted" in body["instructions"].lower()
    assert hermes.submit_headers[0]["idempotency-key"] == "agr_test123"


async def test_skill_view_events_do_not_affect_skill_loaded(hermes):
    """skill_loaded/skill_sha256 come from the skill text alt-agi sent, not from tool events."""
    import hashlib

    hermes.scenario = [("event", "tool.started", {"tool": "skill_view", "preview": "catalyst-review"}),
                       ("event", "run.completed", {"completed": True, "output": "", "usage": {}})]
    res = await _run(hermes)
    assert res.status == "completed"
    assert res.skill_loaded is True
    assert res.skill_sha256 == hashlib.sha256(SKILL_TEXT.encode()).hexdigest()


@pytest.mark.parametrize("terminal,status", [
    ("run.failed", "failed"), ("run.cancelled", "cancelled"), ("run.interrupted", "interrupted"),
])
async def test_non_success_terminal_events(hermes, terminal, status):
    hermes.scenario = [("keepalive",),
                       ("event", terminal, {"completed": False, "partial": False,
                                            "interrupted": terminal != "run.failed",
                                            "error": "provider 401"})]
    res = await _run(hermes)
    assert res.status == status
    assert res.error


async def test_timeout_stops_run(hermes):
    hermes.scenario = [("hang",)]   # keepalives forever: per-read timeouts never fire
    res = await _run(hermes, timeout=0.5)
    assert res.status == "timeout"
    assert res.stopped is True
    assert hermes.stops == [res.run_id]


async def test_stream_drop_without_terminal_polls_status_until_timeout(hermes, monkeypatch):
    """A drop is not a failure: the harness polls GET /v1/runs/{id}; a run that stays
    'running' past the wall-clock budget is stopped as a timeout."""
    monkeypatch.setattr(agent_harness, "STATUS_POLL_SECONDS", 0.05)
    hermes.scenario = [("event", "tool.started", {"tool": "skill_view", "preview": "session-debrief"}),
                       ("close",)]
    res = await _run(hermes, timeout=1.0)
    assert res.status == "timeout"
    assert res.runtime["terminal_via"] == "status_poll"
    assert hermes.stops == [res.run_id]


async def test_stream_drop_then_gateway_completes_is_completed(hermes, monkeypatch):
    monkeypatch.setattr(agent_harness, "STATUS_POLL_SECONDS", 0.05)
    hermes.scenario = [("event", "tool.started", {"tool": "mcp_altagi_list_intelligence", "preview": ""}),
                       ("close", "completed")]
    res = await _run(hermes, timeout=5.0)
    assert res.status == "completed", res.error
    assert res.runtime["terminal_via"] == "status_poll"
    assert res.tools_called == ["mcp_altagi_list_intelligence"]
    assert not hermes.stops


async def test_stream_drop_then_gateway_failed_is_failed(hermes, monkeypatch):
    monkeypatch.setattr(agent_harness, "STATUS_POLL_SECONDS", 0.05)
    hermes.scenario = [("close", "failed")]
    res = await _run(hermes, timeout=5.0)
    assert res.status == "failed" and "failed" in res.error


async def test_gateway_forgetting_the_run_ends_it_quickly_as_retryable_error(hermes, monkeypatch):
    """GET /v1/runs/{id} → 404 repeatedly: end the run (bounded) instead of holding the
    agent lock until the 900 s budget; retryable while it produced nothing."""
    from alt_agi.storage.agent_runs import is_retryable_attempt
    monkeypatch.setattr(agent_harness, "STATUS_POLL_SECONDS", 0.01)
    hermes.scenario = [("close", "forget")]
    res = await _run(hermes, timeout=30.0)
    assert res.status == "error" and res.error.startswith("gateway lost run:")
    assert res.elapsed_seconds < 5
    row = {"status": "error", "error": res.error, "harness_run_id": res.run_id, "produced_record_ids": []}
    assert is_retryable_attempt(row)
    assert not is_retryable_attempt({**row, "produced_record_ids": ["rec-1"]})


async def test_harness_run_id_reported_right_after_submit(hermes):
    seen = []

    async def on_submitted(hid):
        seen.append((hid, len(hermes.stops)))
    hermes.scenario = completed_scenario("session-debrief")
    res = await agent_harness.run_skill(hermes.base_url, API_KEY, "session-debrief", {}, session_ref="agr_s",
                                        total_timeout=5, on_submitted=on_submitted, skill_text=SKILL_TEXT)
    assert seen == [(res.run_id, 0)]


async def test_cancelled_run_is_stopped_on_the_gateway(hermes):
    import asyncio
    hermes.scenario = [("hang",)]
    submitted = asyncio.Event()

    async def on_submitted(_hid):
        submitted.set()
    task = asyncio.create_task(agent_harness.run_skill(
        hermes.base_url, API_KEY, "session-debrief", {}, session_ref="agr_c", total_timeout=30,
        on_submitted=on_submitted, skill_text=SKILL_TEXT))
    await asyncio.wait_for(submitted.wait(), 5)
    await asyncio.sleep(0.1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(hermes.stops) == 1


async def test_approval_request_is_denied_and_run_stopped(hermes):
    hermes.scenario = [("event", "approval.request", {"request_id": "apr_1", "tool": "terminal",
                                                      "command": "rm -rf /", "choices": ["once", "deny"]})]
    res = await _run(hermes)
    assert res.status == "approval_denied"
    assert hermes.approvals == [(res.run_id, {"choice": "deny", "request_id": "apr_1"})]
    assert hermes.stops == [res.run_id]


async def test_bad_key_reports_submit_error(hermes):
    res = await agent_harness.run_skill(hermes.base_url, "wrong-key", "session-debrief", {},
                                        session_ref="agr_x", total_timeout=5, skill_text=SKILL_TEXT)
    assert res.status == "error"
    assert "HTTP 401" in res.error
    assert res.run_id is None


async def test_unreachable_gateway_reports_error():
    res = await agent_harness.run_skill("http://127.0.0.1:9", API_KEY, "session-debrief", {},
                                        session_ref="agr_x", total_timeout=5, skill_text=SKILL_TEXT)
    assert res.status == "error"
    assert "submit failed" in res.error


async def test_get_run_status_reads_gateway_status(hermes):
    hermes.scenario = completed_scenario("session-debrief")
    res = await _run(hermes)
    st = await agent_harness.get_run_status(hermes.base_url, API_KEY, res.run_id)
    assert st["status"] == "completed"


def test_sse_parser_ignores_comments_and_reads_event_key():
    payload, comments = agent_harness._parse_sse_block(
        ["id: 3", 'data: {"event": "run.failed", "run_id": "run_1", "seq": 3}'])
    assert payload["event"] == "run.failed" and comments == []
    payload, comments = agent_harness._parse_sse_block([": stream closed"])
    assert payload is None and comments == ["stream closed"]


@pytest.mark.asyncio
@pytest.mark.parametrize("model,expected", [(None, None), ("", None), ("glm-53-flash", "glm-53-flash")])
async def test_submit_sends_model_only_when_configured(model, expected):
    """Hermes uses the run's `model` as the provider model (no alias): sending a label
    like "hermes-agent" made a live gateway's provider return 404. Omit by default."""
    import httpx

    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/v1/runs":
            seen["body"] = json.loads(request.content)
            return httpx.Response(202, json={"run_id": "run_x", "status": "queued", "replayed": False})
        if request.url.path.endswith("/events"):
            frame = 'data: {"event": "run.completed", "run_id": "run_x", "seq": 1}\n\n: stream closed\n\n'
            return httpx.Response(200, text=frame, headers={"content-type": "text/event-stream"})
        return httpx.Response(200, json={"run_id": "run_x", "status": "completed"})

    await agent_harness.run_skill("http://gw", "k", "regime-review", {"session_date": "2026-12-16"},
                                  session_ref="agr_1", model=model, total_timeout=5, skill_text=SKILL_TEXT,
                                  transport=httpx.MockTransport(handler))
    assert seen["body"].get("model") == expected
    assert "model" not in seen["body"] or expected


@pytest.mark.asyncio
async def test_inline_skill_text_is_delivered_and_marks_loaded():
    """Reviewed skill text goes in the run instructions; loading does not depend on the
    model calling skill_view (the profile disables the skills toolset)."""
    import hashlib
    import httpx

    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/v1/runs":
            seen["body"] = json.loads(request.content)
            return httpx.Response(202, json={"run_id": "run_y", "status": "queued", "replayed": False})
        if request.url.path.endswith("/events"):
            frame = 'data: {"event": "run.completed", "run_id": "run_y", "seq": 1}\n\n: stream closed\n\n'
            return httpx.Response(200, text=frame, headers={"content-type": "text/event-stream"})
        return httpx.Response(200, json={"run_id": "run_y", "status": "completed"})

    text = "# regime-review\nDo the review."
    res = await agent_harness.run_skill("http://gw", "k", "regime-review", {"session_date": "2026-12-16"},
                                        session_ref="agr_2", total_timeout=5, skill_text=text,
                                        transport=httpx.MockTransport(handler))
    assert res.skill_loaded is True
    assert res.skill_sha256 == hashlib.sha256(text.encode()).hexdigest()
    instr = seen["body"]["instructions"]
    assert '<alt_agi_skill name="regime-review">' in instr and "Do the review." in instr
    assert "Do the review." not in seen["body"]["input"] and "skill_view" not in seen["body"]["input"]
