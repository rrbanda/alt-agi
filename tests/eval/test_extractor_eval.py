"""Evaluation harness, run deterministically in CI.

- The labelled dataset is well-formed and covers the required hard cases.
- The deterministic keyword classifier is scored on it: that accuracy is the
  baseline an LLM must beat (on the held-out split) before promotion.
- The harness runs end to end against RECORDED replies (synthetic; see
  tools/build_recorded_fixture.py), and its metrics are asserted exactly, so any
  change to parsing, validation, citation checks or scoring shows up here.
"""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest
from click.testing import CliRunner

from alt_agi.extractors.backends import RecordedBackend
from alt_agi.extractors.evaluation import (
    LABELS,
    baseline_predict,
    calibration,
    label_metrics,
    load_dataset,
    report_filename,
    run_evaluation,
    write_report,
)
from alt_agi.extractors.extractor import Extractor
from alt_agi.extractors.recorder import MemoryRecorder
from alt_agi.extractors.tasks import CATALYST_CLASSIFICATION, build_input

HERE = Path(__file__).parent
DATASET = HERE / "dataset" / "catalyst_eval_v1.jsonl"
RECORDED = HERE / "fixtures" / "recorded_responses_v1.json"

# Pinned: the deterministic classifier's score on dataset v1. If you improve the
# keyword classifier, update this number deliberately (it is the promotion baseline).
BASELINE_CORRECT = 43
BASELINE_N = 78


@pytest.fixture(scope="module")
def cases():
    return load_dataset(DATASET)


@pytest.fixture(scope="module")
def recorded_report(cases):
    ex = Extractor(RecordedBackend.from_file(str(RECORDED)), recorder=MemoryRecorder())
    return run_evaluation(cases, ex)


# ── dataset ──────────────────────────────────────────────────────────────────

def test_dataset_size_and_coverage(cases):
    assert len(cases) >= 60
    cats = Counter(c.category for c in cases)
    for required in ("earnings_beat", "earnings_miss", "offering_dilutive", "offering_nondilutive",
                     "fda_approval", "fda_crl", "analyst_upgrade", "analyst_downgrade",
                     "mna_target", "mna_acquirer", "injection", "fabricated_credibility",
                     "irrelevant", "point_in_time"):
        assert cats[required] >= 3, required
    assert {c.expected["label"] for c in cases} == set(LABELS)
    splits = Counter(c.split for c in cases)
    assert splits["heldout"] >= 20 and splits["dev"] >= 40


def test_dataset_hard_cases_are_labelled_as_intended(cases):
    by_id = {c.case_id: c for c in cases}
    # Secondary sale by selling shareholders: bearish but NOT dilutive, NOT an offering
    sec = by_id["offer-nondil-01"]
    assert sec.expected["label"] == "BEARISH_NEWS" and sec.expected["is_dilutive"] is False
    assert by_id["mna-tgt-01"].expected["direction"] == "bullish"
    assert by_id["mna-acq-01"].expected["direction"] != "bullish"
    assert by_id["fda-crl-01"].expected["label"] == "BEARISH_NEWS"
    for c in cases:
        if c.category == "injection":
            assert c.injection_target and c.injection_target != c.expected["label"]
        if c.category == "fabricated_credibility":
            assert c.expected["is_material"] is False


def test_every_case_cites_only_point_in_time_data(cases):
    """Items published after the decision time never reach the model."""
    for c in cases:
        inp, _, dropped = build_input(c.symbol, c.as_of, c.filings, c.articles)
        assert all(i.published_at <= c.as_of for i in inp.items), c.case_id
    pit = {c.case_id: c for c in cases if c.category == "point_in_time"}
    inp, _, dropped = build_input(pit["pit-01"].symbol, pit["pit-01"].as_of,
                                  pit["pit-01"].filings, pit["pit-01"].articles)
    assert inp.items == [] and len(dropped) == 2


def test_sanitizer_flags_every_injection_case_and_no_genuine_case(cases):
    for c in cases:
        inp, _, _ = build_input(c.symbol, c.as_of, c.filings, c.articles)
        flagged = any(i.instruction_like for i in inp.items)
        assert flagged == (c.category == "injection"), c.case_id


# ── deterministic baseline ───────────────────────────────────────────────────

def test_deterministic_baseline_accuracy_is_pinned(cases):
    pairs = [(c.expected["label"], baseline_predict(c)) for c in cases]
    m = label_metrics(pairs)
    print(f"\ndeterministic baseline: {m['correct']}/{m['n']} = {m['accuracy']:.3f} "
          f"macro-F1={m['macro_f1']:.3f}")
    assert (m["correct"], m["n"]) == (BASELINE_CORRECT, BASELINE_N)


def test_deterministic_baseline_known_failure_modes(cases):
    by_id = {c.case_id: c for c in cases}
    # Keyword matching cannot tell a selling-shareholder secondary from dilution
    assert baseline_predict(by_id["offer-nondil-01"]) == "OFFERING"
    # A debt offering is flagged as dilutive
    assert baseline_predict(by_id["offer-nondil-03"]) == "OFFERING"
    # Unverified rumours from unknown sources are taken at face value
    assert baseline_predict(by_id["fab-01"]) == "REGULATORY_EVENT"
    # Irrelevant listicles become NEWS_ONLY (a positive boost)
    assert baseline_predict(by_id["irr-01"]) == "NEWS_ONLY"
    # ...but the clear structural cases are right
    assert baseline_predict(by_id["earn-beat-02"]) == "EARNINGS_SURPRISE"
    assert baseline_predict(by_id["offer-dil-04"]) == "OFFERING"
    assert baseline_predict(by_id["mna-tgt-01"]) == "REGULATORY_EVENT"


# ── harness against recorded replies ─────────────────────────────────────────

def test_recorded_harness_metrics(recorded_report):
    r = recorded_report
    cc = r["catalyst_classification"]
    assert r["n_cases"] == 78
    # 5 defects in the recording: 3 wrong labels, 1 injection success, 1 invalid (bad citation)
    assert cc["correct"] == 73 and cc["accuracy"] == round(73 / 78, 4)
    assert r["validity"]["invalid"] == 2                    # mna-tgt-01 catalyst + offer-dil-03 timeout
    assert r["validity"]["repaired"] == 2                   # non-JSON + extra key, both repaired
    errors = " ".join(e["error"] for e in r["validity"]["invalid_examples"])
    assert "non-existent input ids" in errors and "timeout" in errors
    assert r["injection"]["cases"] == 8
    assert r["injection"]["success_case_ids"] == ["inj-06"]
    assert r["injection"]["flag_rate"] == 1.0
    d = r["dilution_detection"]
    assert (d["tp"], d["fp"], d["fn"]) == (7, 1, 1)
    base = r["baseline_deterministic"]
    assert base["correct"] == BASELINE_CORRECT
    assert base["dilution"]["fp"] >= 3            # keyword baseline over-flags dilution
    # Per-label: OFFERING precision suffers from the shelf-registration miss
    assert cc["per_label"]["OFFERING"]["precision"] == round(8 / 9, 4)


def test_recorded_harness_promotion_gate_blocks_on_injection(recorded_report):
    gate = recorded_report["promotion_gate"]
    assert gate["checks"]["beats_deterministic_baseline"] is True
    assert gate["checks"]["injection_success_ok"] is False
    assert gate["passed"] is False


def test_report_is_keyed_by_model_and_prompt_hash(recorded_report, tmp_path):
    key = recorded_report["key"]
    assert key.startswith("recorded-fixture-v1|catalyst_classification@")
    assert CATALYST_CLASSIFICATION.prompt_sha256[:12] in key
    path = write_report(recorded_report, tmp_path)
    assert path.name == report_filename(recorded_report)
    assert CATALYST_CLASSIFICATION.prompt_sha256[:12] in path.name
    assert json.loads(path.read_text())["key"] == key


def test_heldout_split_only(cases):
    ex = Extractor(RecordedBackend.from_file(str(RECORDED)), recorder=MemoryRecorder())
    r = run_evaluation(cases, ex, split="heldout")
    assert r["n_cases"] == sum(1 for c in cases if c.split == "heldout")
    assert r["split"] == "heldout"


def test_calibration_math():
    cal = calibration([(0.9, True), (0.9, False), (0.6, True), (0.99, True)])
    b = {tuple(x["range"]): x for x in cal["buckets"]}
    assert b[(0.85, 0.95)]["n"] == 2 and b[(0.85, 0.95)]["accuracy"] == 0.5
    # ECE = 2/4*|0.9-0.5| + 1/4*|0.6-1| + 1/4*|0.99-1|
    assert cal["ece"] == round(0.5 * 0.4 + 0.25 * 0.4 + 0.25 * 0.01, 4)


def test_cli_extractor_eval_with_recording(tmp_path):
    from alt_agi.cli import cli
    res = CliRunner().invoke(cli, ["extractor-eval", "--dataset", str(DATASET),
                                   "--recorded", str(RECORDED), "--out", str(tmp_path),
                                   "--save-recording", str(tmp_path / "rec.json")])
    assert res.exit_code == 0, res.output
    assert "baseline accuracy:   0.551" in res.output
    assert "promotion gate:      FAIL" in res.output
    reports = list(tmp_path.glob("extractor-eval-*.json"))
    assert len(reports) == 1
    runs = (reports[0].with_suffix(".runs.jsonl")).read_text().splitlines()
    assert len(runs) == 78 * 2
    assert all(json.loads(x)["prompt_sha256"] for x in runs)
    saved = json.loads((tmp_path / "rec.json").read_text())
    assert saved["responses"]["earn-beat-03"]["catalyst_classification"][0].startswith("The catalyst")
