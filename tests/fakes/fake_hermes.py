"""Fake Hermes API server reproducing the real /v1/runs wire format.

Source of truth: Hermes gateway/platforms/api_server_runs.py (main @ 4ff69a6e):
  * POST /v1/runs → 202 {"run_id": "run_<hex>", "status": "started", "replayed": false}
  * GET /v1/runs/{id}/events → text/event-stream:
      ": open" comment first; each event ``id: <seq>\\ndata: <json>\\n\\n`` where the JSON is
      {"event": <name>, "run_id", "timestamp", ...fields, "seq"}; ": keepalive" comments
      while idle; the stream ends with ": stream closed" — there is no "[DONE]".
  * terminal events run.completed | run.failed | run.cancelled | run.interrupted
  * approval.request parks the run in waiting_for_approval
  * GET /v1/runs/{id}, POST /v1/runs/{id}/stop, POST /v1/runs/{id}/approval

A scenario is a list of steps:
  ("event", name, fields) | ("keepalive",) | ("sleep", seconds) | ("hang",) | ("close",)
"hang" emits keepalives forever (the stream never ends on its own). "close" ends the
stream with ": stream closed" even without a terminal event; ("close", status) also sets
the run's GET /v1/runs/{id} status (e.g. "completed") as the stream drops.
``submit_status`` (int) makes POST /v1/runs fail with that HTTP status.
"""
from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
import uuid
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route

API_KEY = "fake-hermes-key-0123456789"


class FakeHermes:
    def __init__(self) -> None:
        self.scenario: list[tuple] = []
        self.submissions: list[dict[str, Any]] = []
        self.submit_headers: list[dict[str, str]] = []
        self.stops: list[str] = []
        self.approvals: list[tuple[str, dict]] = []
        self.statuses: dict[str, str] = {}
        self.keepalive_interval = 0.05
        self.submit_status: int | None = None
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None
        self.base_url = ""

    # ── app ────────────────────────────────────────────────────────────────
    def _authorized(self, request: Request) -> bool:
        return request.headers.get("authorization") == f"Bearer {API_KEY}"

    async def submit(self, request: Request):
        if not self._authorized(request):
            return JSONResponse({"error": {"message": "unauthorized"}}, status_code=401)
        body = await request.json()
        if self.submit_status:
            return JSONResponse({"error": {"message": "unavailable"}}, status_code=self.submit_status)
        self.submissions.append(body)
        self.submit_headers.append(dict(request.headers))
        run_id = f"run_{uuid.uuid4().hex}"
        self.statuses[run_id] = "queued"
        return JSONResponse({"run_id": run_id, "status": "started", "replayed": False}, status_code=202)

    async def events(self, request: Request):
        if not self._authorized(request):
            return JSONResponse({"error": {"message": "unauthorized"}}, status_code=401)
        run_id = request.path_params["run_id"]
        scenario = list(self.scenario)

        async def gen():
            seq = 0
            yield b": open\n\n"
            self.statuses[run_id] = "running"
            for step in scenario:
                kind = step[0]
                if kind == "event":
                    _, name, fields = step
                    payload = {"event": name, "run_id": run_id, "timestamp": time.time(), **fields, "seq": seq}
                    if name.startswith("run."):
                        self.statuses[run_id] = name.split(".", 1)[1]
                    elif name == "approval.request":
                        self.statuses[run_id] = "waiting_for_approval"
                    yield f"id: {seq}\ndata: {json.dumps(payload)}\n\n".encode()
                    seq += 1
                    if name.startswith("run."):
                        yield b": stream closed\n\n"
                        return
                elif kind == "keepalive":
                    yield b": keepalive\n\n"
                elif kind == "sleep":
                    await asyncio.sleep(step[1])
                elif kind == "hang":
                    while run_id not in self.stops:
                        await asyncio.sleep(self.keepalive_interval)
                        yield b": keepalive\n\n"
                    self.statuses[run_id] = "cancelled"
                    payload = {"event": "run.cancelled", "run_id": run_id, "timestamp": time.time(),
                               "completed": False, "partial": False, "interrupted": True, "seq": seq}
                    yield f"id: {seq}\ndata: {json.dumps(payload)}\n\n".encode()
                    yield b": stream closed\n\n"
                    return
                elif kind == "close":
                    # ("close", status) — the stream drops, then the gateway's status
                    # endpoint reports `status` (e.g. completed): exercises status polling.
                    # ("close", "forget") — the gateway forgets the run (GET → 404).
                    if len(step) > 1 and step[1] == "forget":
                        self.statuses.pop(run_id, None)
                    elif len(step) > 1:
                        self.statuses[run_id] = step[1]
                    yield b": stream closed\n\n"
                    return
            # scenario exhausted: idle with keepalives until stopped
            while run_id not in self.stops:
                await asyncio.sleep(self.keepalive_interval)
                yield b": keepalive\n\n"
            yield b": stream closed\n\n"

        return StreamingResponse(gen(), media_type="text/event-stream")

    async def status(self, request: Request):
        run_id = request.path_params["run_id"]
        if run_id not in self.statuses:
            return JSONResponse({"error": {"message": "not found"}}, status_code=404)
        return JSONResponse({"object": "hermes.run", "run_id": run_id, "status": self.statuses[run_id]})

    async def stop(self, request: Request):
        run_id = request.path_params["run_id"]
        self.stops.append(run_id)
        return JSONResponse({"run_id": run_id, "status": "stopping"})

    async def approval(self, request: Request):
        run_id = request.path_params["run_id"]
        self.approvals.append((run_id, await request.json()))
        return JSONResponse({"run_id": run_id, "resolved": 1})

    def app(self) -> Starlette:
        return Starlette(routes=[
            Route("/v1/runs", self.submit, methods=["POST"]),
            Route("/v1/runs/{run_id}/events", self.events, methods=["GET"]),
            Route("/v1/runs/{run_id}", self.status, methods=["GET"]),
            Route("/v1/runs/{run_id}/stop", self.stop, methods=["POST"]),
            Route("/v1/runs/{run_id}/approval", self.approval, methods=["POST"]),
        ])

    # ── lifecycle ──────────────────────────────────────────────────────────
    def start(self) -> "FakeHermes":
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        config = uvicorn.Config(self.app(), log_level="warning", lifespan="off")
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, kwargs={"sockets": [sock]}, daemon=True)
        self._thread.start()
        deadline = time.time() + 10
        while not self._server.started and time.time() < deadline:
            time.sleep(0.01)
        self.base_url = f"http://127.0.0.1:{port}"
        return self

    def stop_server(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=5)


def completed_scenario(skill: str, tools: list[str] | None = None) -> list[tuple]:
    steps: list[tuple] = [
        ("keepalive",),
        ("event", "tool.started", {"tool": "skill_view", "preview": f"skill_view {skill}", "tool_call_id": "c1"}),
        ("event", "tool.completed", {"tool": "skill_view", "duration": 0.01, "error": False,
                                     "tool_call_id": "c1", "preview": "..."}),
    ]
    for i, t in enumerate(tools or []):
        steps.append(("event", "tool.started", {"tool": t, "preview": t, "tool_call_id": f"t{i}"}))
        steps.append(("event", "tool.completed", {"tool": t, "duration": 0.01, "error": False,
                                                  "tool_call_id": f"t{i}", "preview": "{}"}))
    steps.append(("event", "message.delta", {"delta": "done"}))
    steps.append(("event", "run.completed", {
        "completed": True, "partial": False, "interrupted": False, "output": "debrief published",
        "usage": {"input_tokens": 1200, "output_tokens": 300, "total_tokens": 1500},
        "runtime": {"provider": "openai", "model": "fake-model"}}))
    return steps
