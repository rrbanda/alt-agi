"""Model backends behind one interface.

- ``OpenAICompatibleBackend``: any /v1/chat/completions endpoint. temperature=0,
  fixed seed, JSON-schema constrained output (``response_format``), no tools.
- ``NemotronBackend``: wraps ``NemotronDecisionAdapter`` (POST /v1/systemone choice
  questions) and synthesises the task's JSON output from its answers.
- ``RecordedBackend``: replays recorded responses — CI and offline evaluation.

A backend returns raw text and never raises for provider errors; it reports them
in ``BackendResponse.error`` so the extractor can record a failed run.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from alt_agi.extractors.schemas import (
    CatalystLabel,
    Direction,
    DilutionInstrument,
    ExtractionInput,
)


@dataclass
class BackendRequest:
    task_name: str
    messages: list[dict[str, str]]
    json_schema: dict[str, Any]
    schema_name: str
    extraction_input: ExtractionInput
    timeout: float
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class BackendResponse:
    content: str  # text the extractor parses as the task JSON
    raw: str  # provider response body as received (stored for audit)
    model: str  # model id/version reported by the provider (or configured)
    latency_ms: int
    error: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)  # e.g. system_fingerprint, citation_mode


class ExtractorBackend(Protocol):
    provider: str
    model: str

    def params(self) -> dict[str, Any]:
        """Request parameters recorded with every run (never includes credentials)."""
        ...

    def complete(self, request: BackendRequest) -> BackendResponse: ...


class OpenAICompatibleBackend:
    provider = "openai-compatible"

    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str = "",
        response_format: str = "json_schema",
        seed: int | None = 7,
        max_tokens: int = 600,
        completions_path: str = "/chat/completions",
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if response_format not in ("json_schema", "json_object", "none"):
            raise ValueError(f"unsupported response_format {response_format!r}")
        base = base_url.rstrip("/")
        # Accept both ".../v1" and bare host base URLs.
        self._url = base + (completions_path if base.endswith("/v1") else "/v1" + completions_path)
        self.model = model
        self._api_key = api_key
        self._response_format = response_format
        self._seed = seed
        self._max_tokens = max_tokens
        self._transport = transport

    def params(self) -> dict[str, Any]:
        return {
            "temperature": 0,
            "top_p": 1,
            "seed": self._seed,
            "max_tokens": self._max_tokens,
            "response_format": self._response_format,
            "tools": None,
        }

    def _body(self, request: BackendRequest) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": request.messages,
            "temperature": 0,
            "top_p": 1,
            "max_tokens": self._max_tokens,
            # No "tools"/"functions": the extractor is a pure classifier with no
            # capability for untrusted text to invoke.
        }
        if self._seed is not None:
            body["seed"] = self._seed
        if self._response_format == "json_schema":
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": request.schema_name, "strict": True, "schema": request.json_schema},
            }
        elif self._response_format == "json_object":
            body["response_format"] = {"type": "json_object"}
        return body

    def complete(self, request: BackendRequest) -> BackendResponse:
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        t0 = time.monotonic()
        raw = ""
        try:
            with httpx.Client(timeout=request.timeout, transport=self._transport) as client:
                resp = client.post(self._url, json=self._body(request), headers=headers)
            raw = resp.text
            latency = int((time.monotonic() - t0) * 1000)
            if not resp.is_success:
                return BackendResponse("", raw[:4000], self.model, latency, error=f"HTTP {resp.status_code}")
            data = resp.json()
            choice = (data.get("choices") or [{}])[0]
            msg = choice.get("message") or {}
            if msg.get("tool_calls"):
                return BackendResponse(
                    "",
                    raw,
                    data.get("model") or self.model,
                    latency,
                    error="model attempted a tool call; tools are not permitted",
                )
            content = msg.get("content") or ""
            if not content and msg.get("refusal"):
                return BackendResponse("", raw, data.get("model") or self.model, latency, error="model refused")
            return BackendResponse(
                content=content,
                raw=raw,
                model=data.get("model") or self.model,
                latency_ms=latency,
                meta={
                    "system_fingerprint": data.get("system_fingerprint"),
                    "finish_reason": choice.get("finish_reason"),
                    "usage": data.get("usage"),
                },
            )
        except httpx.TimeoutException:
            return BackendResponse("", raw, self.model, int((time.monotonic() - t0) * 1000), error="timeout")
        except (httpx.HTTPError, ValueError) as exc:
            return BackendResponse(
                "",
                raw[:4000],
                self.model,
                int((time.monotonic() - t0) * 1000),
                error=f"{type(exc).__name__}: {exc}"[:300],
            )


class NemotronBackend:
    """Nemotron Decision as an extractor backend.

    The Decision model answers choice questions with calibrated probabilities but
    cannot cite individual items, so evidence is attributed to the whole context
    (every non-flagged input item) and ``citation_mode=whole_context`` is recorded.
    """

    provider = "nemotron-decision"

    def __init__(self, adapter: Any, model: str = "nemotron-3.5-decision-8b") -> None:
        self._adapter = adapter
        self.model = model

    def params(self) -> dict[str, Any]:
        return {"endpoint": "/v1/systemone", "question_type": "choice", "citation_mode": "whole_context"}

    def _questions(self, task_name: str) -> dict[str, dict[str, Any]]:
        if task_name == "catalyst_classification":
            return {
                "label": {
                    "instructions": "What type of pre-market catalyst is this? "
                    "Negative events dominate; a secondary sale by selling shareholders "
                    "is not a company offering.",
                    "criteria": {c.value: None for c in CatalystLabel},
                },
                "direction": {
                    "instructions": "Expected price impact of the catalyst?",
                    "criteria": {d.value: None for d in Direction},
                },
                "is_material": {
                    "instructions": "Is this a material, credibly-sourced catalyst that explains a gap today?",
                    "criteria": {"yes": None, "no": None},
                },
            }
        if task_name == "dilution_detection":
            return {
                "instrument": {
                    "instructions": "Is the company issuing NEW shares or "
                    "equity-linked securities? Choose the instrument, or NONE.",
                    "criteria": {i.value: None for i in DilutionInstrument},
                },
            }
        raise ValueError(f"NemotronBackend does not support task {task_name!r}")

    def complete(self, request: BackendRequest) -> BackendResponse:
        t0 = time.monotonic()
        if not self._adapter.available():
            return BackendResponse("", "", self.model, 0, error="nemotron not configured")
        # Same sanitized, quoted data block the chat backends receive.
        state = request.messages[-1]["content"]
        try:
            answers = self._adapter.decide(state, self._questions(request.task_name))
        except Exception as exc:  # adapter already swallows errors; belt and braces
            answers = None
            err = f"{type(exc).__name__}"
        else:
            err = "no answers (timeout, HTTP error or empty response)"
        latency = int((time.monotonic() - t0) * 1000)
        if not answers:
            return BackendResponse("", "", self.model, latency, error=err)
        raw = json.dumps(
            {
                qid: {"choice": r.label, "confidence": r.confidence, "probabilities": r.probabilities}
                for qid, r in answers.items()
            },
            sort_keys=True,
        )
        ids = [i.item_id for i in request.extraction_input.items if not i.instruction_like]
        try:
            if request.task_name == "catalyst_classification":
                lab = answers["label"]
                out = {
                    "label": lab.label,
                    "direction": answers["direction"].label,
                    "is_material": answers["is_material"].label == "yes",
                    "confidence": lab.confidence,
                    "evidence_ids": [] if lab.label == "NONE" else ids,
                    "rationale": "nemotron-decision whole-context classification",
                    "suspected_injection_ids": [],
                }
            else:
                ins = answers["instrument"]
                out = {
                    "is_dilutive": ins.label != "NONE",
                    "instrument": ins.label,
                    "confidence": ins.confidence,
                    "evidence_ids": [] if ins.label == "NONE" else ids,
                    "rationale": "nemotron-decision whole-context classification",
                    "suspected_injection_ids": [],
                }
        except KeyError as exc:
            return BackendResponse("", raw, self.model, latency, error=f"missing answer {exc}")
        return BackendResponse(json.dumps(out), raw, self.model, latency, meta={"citation_mode": "whole_context"})


class RecordedBackend:
    """Replays recorded responses keyed by ``metadata['case_id']`` (or input digest).

    ``responses[key][task_name]`` is a list of raw content strings; successive calls
    for the same key/task (e.g. a repair attempt) consume them in order.
    """

    provider = "recorded"

    def __init__(self, responses: dict[str, dict[str, list[str]]], model: str = "recorded") -> None:
        self._responses = responses
        self.model = model
        self._cursor: dict[tuple[str, str], int] = {}

    @classmethod
    def from_file(cls, path: str) -> "RecordedBackend":
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return cls(data["responses"], model=data.get("meta", {}).get("model", "recorded"))

    def params(self) -> dict[str, Any]:
        return {"temperature": 0, "replay": True}

    def complete(self, request: BackendRequest) -> BackendResponse:
        key = request.metadata.get("case_id") or request.metadata.get("input_digest", "")
        seq = (self._responses.get(key) or {}).get(request.task_name)
        if not seq:
            return BackendResponse("", "", self.model, 0, error=f"no recorded response for {key}")
        i = self._cursor.get((key, request.task_name), 0)
        self._cursor[(key, request.task_name)] = i + 1
        content = seq[min(i, len(seq) - 1)]
        if content == "__TIMEOUT__":
            return BackendResponse("", "", self.model, 0, error="timeout")
        return BackendResponse(content, content, self.model, 0)
