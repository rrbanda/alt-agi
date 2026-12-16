"""run_catalyst_research + extractor: shadow-only annotation, deterministic output unchanged."""
from __future__ import annotations

import copy
import json
import time
from datetime import datetime, timezone
from unittest.mock import patch

from alt_agi.extractors.backends import BackendResponse
from alt_agi.extractors.extractor import Extractor
from alt_agi.extractors.pipeline_hook import SHADOW_KEYS
from alt_agi.extractors.recorder import MemoryRecorder, NullRecorder
from alt_agi.pipeline.deterministic import DeterministicSkillRunner

SESSION = "2026-11-10"
NOW = datetime(2026, 11, 10, 14, 0, tzinfo=timezone.utc)
FILINGS = {
    "ACME": [{"form": "8-K", "filed_at": "2026-11-09", "accepted_at": "2026-11-09T21:05:00Z",
              "items": ["2.02", "9.01"], "accession_no": "0001-26-000001",
              "description": "Results of Operations"}],
    "BETA": [{"form": "8-K", "filed_at": "2026-11-09", "accepted_at": "2026-11-09T21:05:00Z",
              "items": ["3.02"], "accession_no": "0001-26-000002",
              "description": "Unregistered Sales of Equity Securities"}],
    "GAMMA": [],
}


class TaskBackend:
    """Replies per task; GAMMA (no inputs) must never be sent."""
    provider = "fake"
    model = "fake-llm-1"

    def __init__(self, delay=0.0, fail=False):
        self.delay = delay
        self.fail = fail
        self.symbols = []

    def params(self):
        return {"temperature": 0}

    def complete(self, req):
        self.symbols.append(req.extraction_input.symbol)
        if self.delay:
            time.sleep(self.delay)
        if self.fail:
            return BackendResponse("", "", self.model, 1, error="HTTP 500")
        ids = [i.item_id for i in req.extraction_input.items]
        if req.task_name == "catalyst_classification":
            body = {"label": "BEARISH_NEWS", "direction": "bearish", "is_material": True,
                    "confidence": 0.77, "evidence_ids": ids, "rationale": "x",
                    "suspected_injection_ids": []}
        else:
            body = {"is_dilutive": True, "instrument": "PRIVATE_PLACEMENT", "confidence": 0.81,
                    "evidence_ids": ids, "rationale": "x", "suspected_injection_ids": []}
        return BackendResponse(json.dumps(body), json.dumps(body), "fake-llm-1-2026", 3)


def _run(extractor, symbols=("ACME", "BETA", "GAMMA"), budget=20.0):
    runner = DeterministicSkillRunner(
        base_url="http://unused", token="t",
        strategy_context={"strategy_id": "ALT-ORB-01", "environment": "paper",
                          "source_type": "PUBLIC_OBSERVATION", "installation_id": "x",
                          "session_date": SESSION},
        session_date=SESSION, timeout=1.0, extractor=extractor,
    )

    def fake_get(path, params=None):
        if path == "/v1/intelligence":
            return {"items": []}
        if path == "/v1/market-data/sec-filings":
            return {"available": True, "filings": FILINGS.get(params["symbol"], [])}
        raise AssertionError(path)

    with patch.object(runner, "_get", side_effect=fake_get), \
         patch.object(runner, "_post", side_effect=lambda p, b: b) as post, \
         patch("alt_agi.pipeline.deterministic._now_utc", return_value=NOW), \
         patch("alt_agi.adapters.marketaux.MarketauxAdapter.news_for_symbols_sync",
               return_value={"available": False, "articles": []}), \
         patch("alt_agi.config.settings.EXTRACTOR_BUDGET_SECONDS", budget):
        runner.run_catalyst_research(list(symbols))
    return post.call_args[0][1]


def _strip_volatile(record):
    r = copy.deepcopy(record)
    for c in r["typed_output"]["catalysts"]:
        for k in SHADOW_KEYS:
            c.pop(k, None)
    r["limitations"] = [x for x in r["limitations"] if not x.startswith("LLM_")]
    r["metrics"] = {k: v for k, v in r["metrics"].items() if not k.startswith("llm_")}
    return r


def test_disabled_extractor_leaves_record_untouched():
    rec = _run(None)
    for c in rec["typed_output"]["catalysts"]:
        assert not (set(c) & SHADOW_KEYS)
    assert not any(x.startswith("LLM_") for x in rec["limitations"])
    assert not any(k.startswith("llm_") for k in rec["metrics"])


def test_extractor_adds_shadow_fields_only_and_never_changes_deterministic_fields():
    baseline = _run(None)
    rec_rows = MemoryRecorder()
    backend = TaskBackend()
    shadow = _run(Extractor(backend, recorder=rec_rows))
    # Deterministic content identical once shadow keys are removed
    assert _strip_volatile(shadow) == _strip_volatile(baseline)

    cats = {c["symbol"]: c for c in shadow["typed_output"]["catalysts"]}
    # ACME is deterministic EARNINGS_SURPRISE; the LLM disagrees — status/type/boost inputs unchanged
    assert cats["ACME"]["catalyst_type"] == "EARNINGS_SURPRISE" and cats["ACME"]["status"] == "CONFIRMED"
    assert cats["ACME"]["llm_label"] == "BEARISH_NEWS"
    assert cats["ACME"]["llm_confidence"] == 0.77
    assert cats["ACME"]["llm_evidence_refs"] == ["accession:0001-26-000001"]
    assert cats["BETA"]["llm_dilutive"] is True
    assert cats["BETA"]["llm_dilution_instrument"] == "PRIVATE_PLACEMENT"
    # Run ids link to provenance rows, which link back to the intelligence record
    run_ids = {r["run_id"]: r for r in rec_rows.rows}
    assert cats["ACME"]["extractor_run_id"] in run_ids
    assert cats["BETA"]["dilution_extractor_run_id"] in run_ids
    assert {r["intelligence_id"] for r in rec_rows.rows} == {shadow["intelligence_id"]}
    # GAMMA has no point-in-time inputs → never sent to the model, not annotated
    assert "GAMMA" not in backend.symbols and "llm_label" not in cats["GAMMA"]
    assert shadow["metrics"]["llm_shadow_annotated"] == 2
    assert any(x.startswith("LLM_SHADOW:") and "NOT used" in x for x in shadow["limitations"])
    assert shadow["model_id"] == baseline["model_id"]


def test_failing_extractor_fails_open_with_limitation():
    baseline = _run(None)
    shadow = _run(Extractor(TaskBackend(fail=True), recorder=MemoryRecorder()))
    assert _strip_volatile(shadow) == _strip_volatile(baseline)
    assert not any("llm_label" in c for c in shadow["typed_output"]["catalysts"])
    assert any(x.startswith("LLM_EXTRACTOR_DEGRADED") for x in shadow["limitations"])


def test_unrecorded_runs_are_not_attached():
    shadow = _run(Extractor(TaskBackend(), recorder=NullRecorder()))
    assert not any("llm_label" in c for c in shadow["typed_output"]["catalysts"])
    assert any("provenance not recorded" in x for x in shadow["limitations"])


def test_budget_bounds_wall_clock_and_notes_unfinished_runs():
    t0 = time.monotonic()
    shadow = _run(Extractor(TaskBackend(delay=2.0), recorder=MemoryRecorder(), timeout=5.0), budget=0.3)
    assert time.monotonic() - t0 < 1.5
    assert any(x.startswith("LLM_EXTRACTOR_BUDGET") for x in shadow["limitations"])
    assert not any("llm_label" in c for c in shadow["typed_output"]["catalysts"])


def test_extractor_exception_cannot_break_catalyst_research():
    class Boom:
        backend = TaskBackend()

        def run(self, *a, **k):
            raise RuntimeError("boom")
    shadow = _run(Boom())
    assert len(shadow["typed_output"]["catalysts"]) == 3
    assert any(x.startswith("LLM_EXTRACTOR_DEGRADED") for x in shadow["limitations"])
