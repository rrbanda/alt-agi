"""Structured-classification client: one call = one recorded, validated run.

Flow for ``Extractor.run(task, input)``:
  render (system prompt + quoted untrusted data) → backend (hard timeout) →
  parse JSON → Pydantic (extra=forbid) → semantic + citation checks →
  on failure, ONE repair attempt → record provenance → return outcome.

The extractor never raises for model/provider failures — callers get an outcome
with ``valid=False`` and an error, so the deterministic path is unaffected.
An outcome is only usable as a feature when ``usable`` is true: valid AND its
provenance row was recorded.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from alt_agi.extractors.backends import BackendRequest, BackendResponse, ExtractorBackend
from alt_agi.extractors.recorder import NullRecorder, RunRecorder
from alt_agi.extractors.sanitize import validate_citations
from alt_agi.extractors.schemas import ExtractionInput
from alt_agi.extractors.tasks import REPAIR_TEMPLATE, ExtractorTask, input_digest

logger = logging.getLogger(__name__)

_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL)
# Shared pool that enforces the hard wall-clock timeout around backend calls.
_CALL_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="extractor-call")


@dataclass
class ExtractionOutcome:
    run_id: str
    task: str
    task_version: str
    prompt_sha256: str
    model: str
    provider: str
    input_digest: str
    valid: bool
    parsed: dict[str, Any] | None
    error: str | None
    latency_ms: int
    attempts: int
    flags: list[str] = field(default_factory=list)
    recorded: bool = False
    cached: bool = False
    id_map: dict[str, str] = field(default_factory=dict)

    @property
    def usable(self) -> bool:
        return self.valid and self.recorded and self.parsed is not None


def _parse_json(content: str) -> Any:
    text = content.strip()
    m = _FENCE_RE.match(text)
    if m:
        text = m.group(1)
    return json.loads(text)


class Extractor:
    def __init__(
        self,
        backend: ExtractorBackend,
        recorder: RunRecorder | None = None,
        timeout: float = 8.0,
        cache_ttl_seconds: int = 0,
        repair: bool = True,
    ) -> None:
        self.backend = backend
        self.recorder = recorder or NullRecorder()
        self.timeout = timeout
        self._repair = repair
        self._cache_ttl = cache_ttl_seconds
        self._cache: dict[tuple[str, str, str, str], tuple[float, ExtractionOutcome]] = {}
        self._cache_lock = threading.Lock()

    # ── public ────────────────────────────────────────────────────────────────

    def run(
        self,
        task: ExtractorTask,
        inp: ExtractionInput,
        *,
        intelligence_id: str | None = None,
        id_map: dict[str, str] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> ExtractionOutcome:
        digest = input_digest(inp)
        key = (task.name, task.prompt_sha256, self.backend.model, digest)
        cached = self._cache_get(key)
        if cached is not None:
            return cached

        messages = [
            {"role": "system", "content": task.system_prompt},
            {"role": "user", "content": task.render_user(inp)},
        ]
        meta = {**(metadata or {}), "input_digest": digest}
        attempts_log: list[dict[str, Any]] = []
        parsed: dict[str, Any] | None = None
        flags: list[str] = []
        errors: list[str] = []
        resp: BackendResponse | None = None
        total_latency = 0
        max_attempts = 2 if self._repair else 1

        for attempt in range(1, max_attempts + 1):
            resp = self._call(task, messages, inp, meta)
            total_latency += resp.latency_ms
            if resp.error:
                errors = [resp.error]
                attempts_log.append({"attempt": attempt, "error": resp.error, "raw": resp.raw[:4000]})
                break  # transport/provider errors are not repaired
            parsed, flags, errors = self._validate(task, inp, resp.content)
            if not errors:
                break
            attempts_log.append({"attempt": attempt, "error": "; ".join(errors), "raw": resp.raw[:4000]})
            parsed = None
            if attempt < max_attempts:
                messages = messages + [
                    {"role": "assistant", "content": resp.content[:4000]},
                    {"role": "user", "content": REPAIR_TEMPLATE.format(errors="; ".join(errors)[:800])},
                ]

        assert resp is not None
        valid = not errors and parsed is not None
        outcome = ExtractionOutcome(
            run_id=f"xr-{uuid.uuid4().hex}",
            task=task.name,
            task_version=task.version,
            prompt_sha256=task.prompt_sha256,
            model=resp.model or self.backend.model,
            provider=self.backend.provider,
            input_digest=digest,
            valid=valid,
            parsed=parsed if valid else None,
            error=None if valid else "; ".join(errors)[:2000],
            latency_ms=total_latency,
            attempts=len(attempts_log) + (1 if valid else 0),
            flags=flags if valid else [],
            id_map=dict(id_map or {}),
        )
        params = {
            **self.backend.params(),
            "configured_model": self.backend.model,
            "timeout_seconds": self.timeout,
            "attempts": outcome.attempts,
            "failed_attempts": attempts_log if valid else attempts_log[:-1],
            "flags": outcome.flags,
            "id_map": outcome.id_map,
            **{k: v for k, v in resp.meta.items() if v is not None},
        }
        row = {
            "run_id": outcome.run_id,
            "task": task.name,
            "task_version": task.version,
            "prompt_sha256": outcome.prompt_sha256,
            "model": outcome.model,
            "provider": outcome.provider,
            "params": params,
            "input_digest": digest,
            "input": json.loads(inp.model_dump_json()),
            "raw_response": resp.raw[:65536],
            "parsed": outcome.parsed,
            "valid": valid,
            "error": outcome.error,
            "latency_ms": total_latency,
            "intelligence_id": intelligence_id,
        }
        try:
            outcome.recorded = bool(self.recorder.record(row))
        except Exception as exc:  # recording must never break the caller
            logger.warning("extractor: failed to record run %s: %s", outcome.run_id, exc)
            outcome.recorded = False
        if outcome.usable:
            self._cache_put(key, outcome)
        return outcome

    # ── internals ─────────────────────────────────────────────────────────────

    def _call(
        self, task: ExtractorTask, messages: list[dict[str, str]], inp: ExtractionInput, meta: dict[str, Any]
    ) -> BackendResponse:
        req = BackendRequest(
            task_name=task.name,
            messages=messages,
            json_schema=task.json_schema(),
            schema_name=task.name,
            extraction_input=inp,
            timeout=self.timeout,
            metadata=meta,
        )
        t0 = time.monotonic()
        fut = _CALL_POOL.submit(self.backend.complete, req)
        try:
            return fut.result(timeout=self.timeout + 0.5)
        except FutureTimeout:
            return BackendResponse("", "", self.backend.model, int((time.monotonic() - t0) * 1000), error="timeout")
        except Exception as exc:
            return BackendResponse(
                "",
                "",
                self.backend.model,
                int((time.monotonic() - t0) * 1000),
                error=f"backend error: {type(exc).__name__}",
            )

    @staticmethod
    def _validate(
        task: ExtractorTask, inp: ExtractionInput, content: str
    ) -> tuple[dict[str, Any] | None, list[str], list[str]]:
        try:
            data = _parse_json(content)
        except (json.JSONDecodeError, TypeError) as exc:
            return None, [], [f"reply is not valid JSON: {exc.msg if hasattr(exc, 'msg') else exc}"]
        if not isinstance(data, dict):
            return None, [], ["reply must be a JSON object"]
        try:
            out: Any = task.output_model.model_validate(data)
        except ValidationError as exc:
            msgs = [f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()[:8]]
            return None, [], [f"schema violation: {m}" for m in msgs]
        errors = list(task.semantic_check(out))
        cit_errors, flags = validate_citations(
            list(out.evidence_ids),
            list(out.suspected_injection_ids),
            inp.items,
            require_evidence=task.requires_evidence(out),
        )
        errors.extend(cit_errors)
        return json.loads(out.model_dump_json()), flags, errors

    def _cache_get(self, key: tuple[str, str, str, str]) -> ExtractionOutcome | None:
        if self._cache_ttl <= 0:
            return None
        with self._cache_lock:
            hit = self._cache.get(key)
            if not hit:
                return None
            ts, outcome = hit
            if time.monotonic() - ts > self._cache_ttl:
                self._cache.pop(key, None)
                return None
        return ExtractionOutcome(**{**outcome.__dict__, "cached": True})

    def _cache_put(self, key: tuple[str, str, str, str], outcome: ExtractionOutcome) -> None:
        if self._cache_ttl <= 0:
            return
        with self._cache_lock:
            if len(self._cache) > 2048:
                self._cache.clear()
            self._cache[key] = (time.monotonic(), outcome)
