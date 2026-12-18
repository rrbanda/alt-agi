"""Nemotron 3.5 Decision 8B adapter — probabilistic multi-label classifier.

Endpoint: POST /v1/systemone (not chat completions).
Configured via ALT_AGI_PIPELINE_NEMOTRON_URL (base URL; adapter appends /v1/systemone).
Synchronous — safe to call from ThreadPoolExecutor contexts in the pipeline.
Graceful fallback: returns None on any error or when unconfigured.

Actual API format (from /openapi.json on the server):

Request:
  {
    "state": "<context text>",
    "questions": {
      "<question_id>": {
        "type": "choice",
        "instructions": "<question text>",
        "criteria": {"<option>": null, ...}   ← dict mapping option → description|null
      }
    }
  }

Response:
  {
    "answers": {
      "<question_id>": {
        "type": "choice",
        "choice": "<winning_option>",
        "probabilities": {"<option>": <float>, ...},   ← already a dict
        "confidence": <float>
      }
    }
  }
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

import httpx

from alt_agi.config import settings

logger = logging.getLogger(__name__)

_DEFAULT_TIMEOUT = 10.0


@dataclass
class DecisionResult:
    """Result of one Decision question."""

    question_id: str
    label: str
    confidence: float
    probabilities: dict[str, float] = field(default_factory=dict)

    def meets_threshold(self, threshold: float) -> bool:
        return self.confidence >= threshold


class NemotronDecisionAdapter:
    """Synchronous adapter for Nemotron 3.5 Decision 8B POST /v1/systemone.

    Sends a state description and one or more choice questions.
    Returns one DecisionResult per question (keyed by question_id), or None on error.
    """

    def __init__(
        self,
        base_url: str | None = None,
        timeout: float = _DEFAULT_TIMEOUT,
    ) -> None:
        url = (base_url or settings.PIPELINE_NEMOTRON_URL).rstrip("/")
        self._endpoint = f"{url}/v1/systemone" if url else ""
        self._timeout = timeout

    def available(self) -> bool:
        return bool(self._endpoint)

    def decide(
        self,
        state: str,
        questions: dict[str, dict[str, Any]],
    ) -> dict[str, DecisionResult] | None:
        """Call the Decision model.

        Args:
            state: Text description of the situation.
            questions: Dict mapping question_id → question spec dict.
                       Each spec must have:
                         "instructions": str  (the question text)
                         "criteria": dict[str, str|None]  (option → description or None)
                       The adapter sets "type": "choice" automatically.

        Returns:
            Dict mapping question_id → DecisionResult, or None if unavailable or any error.
        """
        if not self.available():
            return None

        # Build the full questions payload with type="choice" injected
        payload_questions: dict[str, Any] = {}
        for qid, spec in questions.items():
            payload_questions[qid] = {
                "type": "choice",
                "instructions": spec["instructions"],
                "criteria": spec["criteria"],
            }

        payload = {"state": state, "questions": payload_questions}

        try:
            with httpx.Client(timeout=self._timeout) as client:
                resp = client.post(self._endpoint, json=payload)
            resp.raise_for_status()
            data = resp.json()
        except httpx.TimeoutException as exc:
            logger.debug("nemotron-decision: timeout: %s", exc)
            return None
        except httpx.HTTPStatusError as exc:
            logger.debug("nemotron-decision: HTTP %s: %s", exc.response.status_code, exc)
            return None
        except Exception as exc:
            logger.debug("nemotron-decision: error: %s", exc)
            return None

        raw_answers = data.get("answers", {})
        if not raw_answers:
            logger.debug("nemotron-decision: empty answers for %d questions", len(questions))
            return None

        results: dict[str, DecisionResult] = {}
        for qid, answer in raw_answers.items():
            label = str(answer.get("choice", ""))
            confidence = float(answer.get("confidence", 0.0))
            # probabilities is already a {option: float} dict in the actual response
            probs = answer.get("probabilities", {})
            if isinstance(probs, dict):
                probabilities = {k: float(v) for k, v in probs.items()}
            else:
                probabilities = {}
            results[qid] = DecisionResult(
                question_id=qid,
                label=label,
                confidence=confidence,
                probabilities=probabilities,
            )

        return results if results else None
