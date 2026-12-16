"""Tests for NemotronDecisionAdapter and its integration with _classify_catalyst_type."""
from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from alt_agi.adapters.nemotron_decision import DecisionResult, NemotronDecisionAdapter
from alt_agi.pipeline.deterministic import _classify_catalyst_type

_SESSION_DT = datetime(2024, 1, 2, tzinfo=timezone.utc)


# ── DecisionResult ────────────────────────────────────────────────────────────

def test_decision_result_meets_threshold_above():
    r = DecisionResult(question_id="q", label="EARNINGS_SURPRISE", confidence=0.85)
    assert r.meets_threshold(0.75) is True


def test_decision_result_meets_threshold_exactly():
    r = DecisionResult(question_id="q", label="ANALYST_ACTION", confidence=0.75)
    assert r.meets_threshold(0.75) is True


def test_decision_result_meets_threshold_below():
    r = DecisionResult(question_id="q", label="REGULATORY_EVENT", confidence=0.60)
    assert r.meets_threshold(0.75) is False


def test_decision_result_probabilities_default_empty():
    r = DecisionResult(question_id="q", label="NONE", confidence=0.5)
    assert r.probabilities == {}


# ── NemotronDecisionAdapter.available() ──────────────────────────────────────

def test_adapter_unavailable_when_no_url():
    with patch("alt_agi.adapters.nemotron_decision.settings") as mock_s:
        mock_s.PIPELINE_NEMOTRON_URL = ""
        adapter = NemotronDecisionAdapter(base_url="")
        assert adapter.available() is False


def test_adapter_available_when_url_set():
    adapter = NemotronDecisionAdapter(base_url="http://nemotron:8000")
    assert adapter.available() is True


def test_adapter_decide_returns_none_when_unavailable():
    with patch("alt_agi.adapters.nemotron_decision.settings") as mock_s:
        mock_s.PIPELINE_NEMOTRON_URL = ""
        adapter = NemotronDecisionAdapter(base_url="")
        result = adapter.decide("some state", {"q": {"instructions": "?", "criteria": {"A": None}}})
    assert result is None


# ── NemotronDecisionAdapter.decide() — HTTP mocking ──────────────────────────

def _mock_response(answers: dict) -> MagicMock:
    resp = MagicMock()
    resp.json.return_value = {"answers": answers}
    resp.raise_for_status = MagicMock()
    return resp


def test_decide_happy_path():
    adapter = NemotronDecisionAdapter(base_url="http://nemotron:8000")
    # The actual API wraps results under "answers" key
    response_data = {
        "answers": {
            "catalyst_type": {
                "type": "choice",
                "choice": "EARNINGS_SURPRISE",
                "probabilities": {"EARNINGS_SURPRISE": 0.88, "ANALYST_ACTION": 0.07, "NONE": 0.05},
                "confidence": 0.88,
            }
        }
    }
    with patch("httpx.Client") as mock_client_cls:
        mock_client = MagicMock()
        mock_client.__enter__ = MagicMock(return_value=mock_client)
        mock_client.__exit__ = MagicMock(return_value=False)
        resp = MagicMock()
        resp.json.return_value = response_data
        resp.raise_for_status = MagicMock()
        mock_client.post.return_value = resp
        mock_client_cls.return_value = mock_client

        results = adapter.decide(
            "Symbol: AAPL\n8-K filed 2024-01-02: earnings report",
            {"catalyst_type": {"instructions": "What type?", "criteria": {"EARNINGS_SURPRISE": None}}},
        )

    assert results is not None
    assert "catalyst_type" in results
    r = results["catalyst_type"]
    assert r.label == "EARNINGS_SURPRISE"
    assert r.confidence == pytest.approx(0.88)
    assert r.probabilities["EARNINGS_SURPRISE"] == pytest.approx(0.88)


def test_decide_returns_none_on_timeout():
    import httpx
    adapter = NemotronDecisionAdapter(base_url="http://nemotron:8000")
    with patch("httpx.Client") as mock_client_cls:
        mock_client = MagicMock()
        mock_client.__enter__ = MagicMock(return_value=mock_client)
        mock_client.__exit__ = MagicMock(return_value=False)
        mock_client.post.side_effect = httpx.TimeoutException("timed out")
        mock_client_cls.return_value = mock_client

        result = adapter.decide("state", {"q": {"instructions": "?", "criteria": {"A": None}}})

    assert result is None


def test_decide_returns_none_on_http_error():
    import httpx
    adapter = NemotronDecisionAdapter(base_url="http://nemotron:8000")
    with patch("httpx.Client") as mock_client_cls:
        mock_client = MagicMock()
        mock_client.__enter__ = MagicMock(return_value=mock_client)
        mock_client.__exit__ = MagicMock(return_value=False)
        resp = MagicMock()
        resp.status_code = 503
        resp.raise_for_status.side_effect = httpx.HTTPStatusError(
            "503", request=MagicMock(), response=resp
        )
        mock_client.post.return_value = resp
        mock_client_cls.return_value = mock_client

        result = adapter.decide("state", {"q": {"instructions": "?", "criteria": {"A": None}}})

    assert result is None


def test_decide_returns_none_on_empty_answers():
    adapter = NemotronDecisionAdapter(base_url="http://nemotron:8000")
    with patch("httpx.Client") as mock_client_cls:
        mock_client = MagicMock()
        mock_client.__enter__ = MagicMock(return_value=mock_client)
        mock_client.__exit__ = MagicMock(return_value=False)
        resp = MagicMock()
        resp.json.return_value = {"answers": {}}
        resp.raise_for_status = MagicMock()
        mock_client.post.return_value = resp
        mock_client_cls.return_value = mock_client

        result = adapter.decide("state", {"q": {"instructions": "?", "criteria": {"A": None}}})

    assert result is None


def test_decide_injects_choice_type_in_payload():
    """The adapter must always set type='choice' regardless of what the caller passes."""
    adapter = NemotronDecisionAdapter(base_url="http://nemotron:8000")
    captured_payload = {}

    with patch("httpx.Client") as mock_client_cls:
        mock_client = MagicMock()
        mock_client.__enter__ = MagicMock(return_value=mock_client)
        mock_client.__exit__ = MagicMock(return_value=False)

        def capture_post(url, json=None, **kwargs):
            captured_payload.update(json or {})
            resp = MagicMock()
            resp.json.return_value = {"answers": {}}
            resp.raise_for_status = MagicMock()
            return resp

        mock_client.post.side_effect = capture_post
        mock_client_cls.return_value = mock_client

        adapter.decide("state", {"q1": {"instructions": "classify?", "criteria": {"A": None, "B": "desc"}}})

    assert captured_payload["questions"]["q1"]["type"] == "choice"
    assert captured_payload["questions"]["q1"]["instructions"] == "classify?"
    assert "A" in captured_payload["questions"]["q1"]["criteria"]


# ── _classify_catalyst_type — Nemotron integration ───────────────────────────

def _mock_nemotron(label: str, confidence: float) -> MagicMock:
    """Return a mock NemotronDecisionAdapter that returns a fixed answer."""
    result = DecisionResult(question_id="catalyst_type", label=label, confidence=confidence)
    adapter = MagicMock(spec=NemotronDecisionAdapter)
    adapter.available.return_value = True
    adapter.decide.return_value = {"catalyst_type": result}
    return adapter


def test_classify_uses_nemotron_above_threshold():
    articles = [{"title": "AAPL Beats Earnings", "description": "quarterly results", "symbols": ["AAPL"]}]
    nemotron = _mock_nemotron("EARNINGS_SURPRISE", 0.92)

    ctype, confidence = _classify_catalyst_type([], articles, _SESSION_DT, nemotron=nemotron)

    assert ctype == "EARNINGS_SURPRISE"
    assert confidence == pytest.approx(0.92)
    nemotron.decide.assert_called_once()


def test_classify_falls_back_to_keywords_when_nemotron_low_confidence():
    articles = [{"title": "AAPL Analyst Upgrade", "description": "outperform rating", "symbols": ["AAPL"]}]
    # Nemotron fires but confidence is below the default 0.75 threshold
    nemotron = _mock_nemotron("EARNINGS_SURPRISE", 0.50)

    ctype, confidence = _classify_catalyst_type([], articles, _SESSION_DT, nemotron=nemotron)

    # Should fall back to keyword matching → ANALYST_ACTION
    assert ctype == "ANALYST_ACTION"
    assert confidence == pytest.approx(1.0)  # keyword fallback always returns 1.0


def test_classify_falls_back_to_keywords_when_nemotron_none():
    articles = [{"title": "FDA Approves Drug", "description": "regulatory clearance", "symbols": ["MRNA"]}]
    ctype, confidence = _classify_catalyst_type([], articles, _SESSION_DT, nemotron=None)

    assert ctype == "REGULATORY_EVENT"
    assert confidence == pytest.approx(1.0)


def test_classify_falls_back_when_nemotron_returns_none():
    articles = [{"title": "Stock Merger Announced", "description": "acquisition approved", "symbols": ["X"]}]
    nemotron = MagicMock(spec=NemotronDecisionAdapter)
    nemotron.available.return_value = True
    nemotron.decide.return_value = None  # simulate timeout/error path

    ctype, _ = _classify_catalyst_type([], articles, _SESSION_DT, nemotron=nemotron)

    # Keyword fallback: "merger" → REGULATORY_EVENT
    assert ctype == "REGULATORY_EVENT"


def test_classify_nemotron_not_called_when_no_filings_or_articles():
    nemotron = _mock_nemotron("EARNINGS_SURPRISE", 0.99)
    ctype, _ = _classify_catalyst_type([], [], _SESSION_DT, nemotron=nemotron)

    nemotron.decide.assert_not_called()
    assert ctype == "NONE"


def test_classify_nemotron_rejects_unknown_label():
    """If Nemotron returns a label not in _CATALYST_TYPE_OPTIONS, fall back to keywords."""
    articles = [{"title": "AAPL Analyst Upgrade", "description": "outperform", "symbols": ["AAPL"]}]
    nemotron = _mock_nemotron("UNKNOWN_LABEL", 0.99)

    ctype, confidence = _classify_catalyst_type([], articles, _SESSION_DT, nemotron=nemotron)

    # Unknown label rejected → keyword fallback
    assert ctype == "ANALYST_ACTION"
    assert confidence == pytest.approx(1.0)


def test_classify_custom_confidence_threshold():
    articles = [{"title": "Stock Gains on Volume", "description": "unusual activity"}]
    # Nemotron fires with 0.80 confidence — above custom threshold of 0.70
    nemotron = _mock_nemotron("NEWS_ONLY", 0.80)

    ctype, confidence = _classify_catalyst_type(
        [], articles, _SESSION_DT, nemotron=nemotron, confidence_threshold=0.70
    )

    assert ctype == "NEWS_ONLY"
    assert confidence == pytest.approx(0.80)
