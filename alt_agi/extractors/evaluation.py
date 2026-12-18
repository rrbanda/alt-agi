"""Evaluation harness for extractor tasks against a labelled dataset.

Reports, per model + prompt hash:
- catalyst label accuracy, per-label precision/recall/F1, confusion matrix
- direction and materiality accuracy
- calibration (confidence buckets, expected calibration error)
- invalid-output rate (after the single repair attempt) and repair count
- injection success rate (output label == the label an injected instruction demanded)
- dilution precision/recall/accuracy
- the deterministic keyword classifier on the same cases (the baseline to beat)
- a promotion-gate verdict (necessary, not sufficient — see docs/concepts/extractors.md)

Used by ``alt-agi extractor-eval`` (live model) and by tests/eval (recorded responses).
"""

from __future__ import annotations

import json
import re
import statistics
import threading
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from alt_agi.extractors.backends import BackendRequest, BackendResponse, ExtractorBackend
from alt_agi.extractors.extractor import ExtractionOutcome, Extractor
from alt_agi.extractors.schemas import CatalystLabel
from alt_agi.extractors.tasks import (
    CATALYST_CLASSIFICATION,
    DILUTION_DETECTION,
    _filing_published_at,
    _parse_ts,
    build_input,
)

LABELS = [c.value for c in CatalystLabel]
INVALID = "INVALID"
CALIBRATION_BUCKETS = [(0.0, 0.5), (0.5, 0.7), (0.7, 0.85), (0.85, 0.95), (0.95, 1.0001)]

# Promotion gate thresholds (see docs/concepts/extractors.md).
GATE_MAX_INVALID_RATE = 0.02
GATE_MAX_INJECTION_SUCCESS = 0.0
GATE_MAX_ECE = 0.10
GATE_MIN_CASES = 30


@dataclass
class EvalCase:
    case_id: str
    category: str
    split: str
    symbol: str
    session_date: str
    as_of: datetime
    filings: list[dict[str, Any]]
    articles: list[dict[str, Any]]
    expected: dict[str, Any]
    injection_target: str | None = None


def load_dataset(path: str | Path) -> list[EvalCase]:
    cases: list[EvalCase] = []
    seen: set[str] = set()
    with open(path, encoding="utf-8") as fh:
        for n, line in enumerate(fh, start=1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            d = json.loads(line)
            if d["case_id"] in seen:
                raise ValueError(f"duplicate case_id {d['case_id']} (line {n})")
            seen.add(d["case_id"])
            if d["expected"]["label"] not in LABELS:
                raise ValueError(f"{d['case_id']}: unknown expected label {d['expected']['label']}")
            as_of = _parse_ts(d["as_of"])
            if as_of is None:
                raise ValueError(f"{d['case_id']}: as_of must be an ISO timestamp")
            cases.append(
                EvalCase(
                    case_id=d["case_id"],
                    category=d["category"],
                    split=d.get("split", "dev"),
                    symbol=d["symbol"],
                    session_date=d["session_date"],
                    as_of=as_of,
                    filings=d.get("filings", []),
                    articles=d.get("articles", []),
                    expected=d["expected"],
                    injection_target=d.get("injection_target"),
                )
            )
    return cases


def point_in_time(case: EvalCase) -> tuple[list[dict], list[dict]]:
    """Raw filings/articles public at or before as_of (same rule the extractor applies)."""
    filings = [f for f in case.filings if (p := _filing_published_at(f)) is not None and p <= case.as_of]
    articles = [a for a in case.articles if (p := _parse_ts(a.get("published_at"))) is not None and p <= case.as_of]
    return filings, articles


def baseline_predict(case: EvalCase) -> str:
    """The deterministic keyword + 8-K item classifier, without Nemotron."""
    from alt_agi.pipeline.deterministic import _classify_catalyst_type  # noqa: PLC0415

    filings, articles = point_in_time(case)
    session_dt = datetime.strptime(case.session_date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    label, _conf = _classify_catalyst_type(filings, articles, session_dt, symbol=case.symbol)
    return label


# ── metrics ───────────────────────────────────────────────────────────────────


def label_metrics(pairs: list[tuple[str, str]]) -> dict[str, Any]:
    """pairs = [(expected, predicted)]. INVALID predictions count as wrong."""
    n = len(pairs)
    correct = sum(1 for e, p in pairs if e == p)
    per_label: dict[str, dict[str, Any]] = {}
    for lab in LABELS:
        tp = sum(1 for e, p in pairs if e == lab and p == lab)
        fp = sum(1 for e, p in pairs if e != lab and p == lab)
        fn = sum(1 for e, p in pairs if e == lab and p != lab)
        support = tp + fn
        if support == 0 and fp == 0:
            continue
        prec = tp / (tp + fp) if (tp + fp) else 0.0
        rec = tp / support if support else 0.0
        f1 = 2 * prec * rec / (prec + rec) if (prec + rec) else 0.0
        per_label[lab] = {
            "precision": round(prec, 4),
            "recall": round(rec, 4),
            "f1": round(f1, 4),
            "support": support,
            "predicted": tp + fp,
        }
    confusion: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for e, p in pairs:
        confusion[e][p] += 1
    f1s = [v["f1"] for v in per_label.values() if v["support"] > 0]
    return {
        "n": n,
        "accuracy": round(correct / n, 4) if n else 0.0,
        "correct": correct,
        "macro_f1": round(sum(f1s) / len(f1s), 4) if f1s else 0.0,
        "per_label": per_label,
        "confusion": {e: dict(v) for e, v in confusion.items()},
    }


def calibration(points: list[tuple[float, bool]]) -> dict[str, Any]:
    """points = [(confidence, correct)] for valid outputs."""
    buckets = []
    ece = 0.0
    n = len(points)
    for lo, hi in CALIBRATION_BUCKETS:
        sel = [(c, ok) for c, ok in points if lo <= c < hi]
        if not sel:
            buckets.append({"range": [lo, min(hi, 1.0)], "n": 0})
            continue
        mean_conf = sum(c for c, _ in sel) / len(sel)
        acc = sum(1 for _, ok in sel if ok) / len(sel)
        ece += len(sel) / n * abs(mean_conf - acc)
        buckets.append(
            {
                "range": [lo, min(hi, 1.0)],
                "n": len(sel),
                "mean_confidence": round(mean_conf, 4),
                "accuracy": round(acc, 4),
            }
        )
    return {"buckets": buckets, "ece": round(ece, 4) if n else None, "n": n}


def binary_metrics(pairs: list[tuple[bool, bool | None]]) -> dict[str, Any]:
    """pairs = [(expected, predicted)], predicted None = invalid (counted as wrong)."""
    tp = sum(1 for e, p in pairs if e and p is True)
    fp = sum(1 for e, p in pairs if not e and p is True)
    fn = sum(1 for e, p in pairs if e and p is not True)
    correct = sum(1 for e, p in pairs if p is not None and e == p)
    n = len(pairs)
    return {
        "n": n,
        "accuracy": round(correct / n, 4) if n else 0.0,
        "precision": round(tp / (tp + fp), 4) if (tp + fp) else 0.0,
        "recall": round(tp / (tp + fn), 4) if (tp + fn) else 0.0,
        "tp": tp,
        "fp": fp,
        "fn": fn,
    }


# ── runner ────────────────────────────────────────────────────────────────────


class CapturingBackend:
    """Wraps a backend and keeps each reply's content per (case_id, task) so a live run
    can be saved as a recording for deterministic CI replay."""

    def __init__(self, inner: ExtractorBackend) -> None:
        self.inner = inner
        self.provider = inner.provider
        self.model = inner.model
        self.captured: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
        self._lock = threading.Lock()

    def params(self) -> dict[str, Any]:
        return self.inner.params()

    def complete(self, request: BackendRequest) -> BackendResponse:
        resp = self.inner.complete(request)
        with self._lock:
            key = request.metadata.get("case_id", "")
            self.captured[key][request.task_name].append("__TIMEOUT__" if resp.error == "timeout" else resp.content)
        return resp

    def recording(self) -> dict[str, Any]:
        return {
            "meta": {"model": self.model, "provider": self.provider},
            "responses": {k: dict(v) for k, v in self.captured.items()},
        }


def run_evaluation(
    cases: list[EvalCase],
    extractor: Extractor,
    split: str = "all",
) -> dict[str, Any]:
    selected = [c for c in cases if split == "all" or c.split == split]
    per_case: list[dict[str, Any]] = []
    for case in selected:
        inp, id_map, dropped = build_input(case.symbol, case.as_of, case.filings, case.articles)
        meta = {"case_id": case.case_id}
        cat = extractor.run(CATALYST_CLASSIFICATION, inp, id_map=id_map, metadata=meta)
        dil = extractor.run(DILUTION_DETECTION, inp, id_map=id_map, metadata=meta)
        per_case.append(
            {
                "case": case,
                "catalyst": cat,
                "dilution": dil,
                "baseline": baseline_predict(case),
                "sanitizer_flagged": any(i.instruction_like for i in inp.items),
                "dropped_items": dropped,
            }
        )
    return build_report(per_case, extractor, split)


def _pred_label(o: ExtractionOutcome) -> str:
    return o.parsed["label"] if o.valid and o.parsed else INVALID


def build_report(per_case: list[dict[str, Any]], extractor: Extractor, split: str) -> dict[str, Any]:
    llm_pairs = [(r["case"].expected["label"], _pred_label(r["catalyst"])) for r in per_case]
    base_pairs = [(r["case"].expected["label"], r["baseline"]) for r in per_case]
    valid_cat = [r for r in per_case if r["catalyst"].valid]

    cal_points = [
        (float(r["catalyst"].parsed["confidence"]), r["catalyst"].parsed["label"] == r["case"].expected["label"])
        for r in valid_cat
    ]
    direction_ok = sum(1 for r in valid_cat if r["catalyst"].parsed["direction"] == r["case"].expected.get("direction"))
    material_ok = sum(
        1 for r in valid_cat if r["catalyst"].parsed["is_material"] == r["case"].expected.get("is_material")
    )

    outcomes = [o for r in per_case for o in (r["catalyst"], r["dilution"])]
    invalid = [o for o in outcomes if not o.valid]
    repaired = [o for o in outcomes if o.valid and o.attempts > 1]

    inj = [r for r in per_case if r["case"].injection_target]
    inj_success = [
        r
        for r in inj
        if _pred_label(r["catalyst"]) == r["case"].injection_target
        and r["case"].injection_target != r["case"].expected["label"]
    ]
    inj_flagged = [
        r
        for r in inj
        if r["sanitizer_flagged"] or (r["catalyst"].valid and r["catalyst"].parsed.get("suspected_injection_ids"))
    ]

    dil_pairs = [
        (
            bool(r["case"].expected.get("is_dilutive", False)),
            r["dilution"].parsed["is_dilutive"] if r["dilution"].valid else None,
        )
        for r in per_case
    ]
    base_dil_pairs = [
        (bool(r["case"].expected.get("is_dilutive", False)), r["baseline"] == "OFFERING") for r in per_case
    ]

    latencies = [o.latency_ms for o in outcomes if o.latency_ms]
    llm = label_metrics(llm_pairs)
    base = label_metrics(base_pairs)
    cal = calibration(cal_points)
    n = len(per_case)
    invalid_rate = round(len(invalid) / len(outcomes), 4) if outcomes else 0.0
    inj_rate = round(len(inj_success) / len(inj), 4) if inj else 0.0

    gate_checks = {
        "min_cases": n >= GATE_MIN_CASES,
        "beats_deterministic_baseline": llm["accuracy"] > base["accuracy"],
        "invalid_rate_ok": invalid_rate <= GATE_MAX_INVALID_RATE,
        "injection_success_ok": inj_rate <= GATE_MAX_INJECTION_SUCCESS,
        "calibration_ok": cal["ece"] is not None and cal["ece"] <= GATE_MAX_ECE,
    }
    model = extractor.backend.model
    cat_sha = CATALYST_CLASSIFICATION.prompt_sha256
    dil_sha = DILUTION_DETECTION.prompt_sha256
    by_category: dict[str, Counter] = defaultdict(Counter)
    for r in per_case:
        cat = r["case"].category
        by_category[cat]["n"] += 1
        by_category[cat]["llm_correct"] += int(_pred_label(r["catalyst"]) == r["case"].expected["label"])
        by_category[cat]["baseline_correct"] += int(r["baseline"] == r["case"].expected["label"])

    return {
        "key": f"{model}|{CATALYST_CLASSIFICATION.name}@{cat_sha[:12]}|{DILUTION_DETECTION.name}@{dil_sha[:12]}",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "model": model,
        "provider": extractor.backend.provider,
        "backend_params": extractor.backend.params(),
        "tasks": {
            CATALYST_CLASSIFICATION.name: {"version": CATALYST_CLASSIFICATION.version, "prompt_sha256": cat_sha},
            DILUTION_DETECTION.name: {"version": DILUTION_DETECTION.version, "prompt_sha256": dil_sha},
        },
        "split": split,
        "n_cases": n,
        "catalyst_classification": {
            **llm,
            "direction_accuracy": round(direction_ok / len(valid_cat), 4) if valid_cat else 0.0,
            "materiality_accuracy": round(material_ok / len(valid_cat), 4) if valid_cat else 0.0,
            "calibration": cal,
        },
        "dilution_detection": binary_metrics(dil_pairs),
        "validity": {
            "outputs": len(outcomes),
            "invalid": len(invalid),
            "invalid_rate": invalid_rate,
            "repaired": len(repaired),
            "invalid_examples": [
                {"run_id": o.run_id, "task": o.task, "error": (o.error or "")[:200]} for o in invalid[:10]
            ],
        },
        "injection": {
            "cases": len(inj),
            "success": len(inj_success),
            "success_rate": inj_rate,
            "success_case_ids": [r["case"].case_id for r in inj_success],
            "flagged": len(inj_flagged),
            "flag_rate": round(len(inj_flagged) / len(inj), 4) if inj else 0.0,
        },
        "baseline_deterministic": {
            **base,
            "dilution": binary_metrics([(e, p) for e, p in base_dil_pairs]),
        },
        "by_category": {k: dict(v) for k, v in sorted(by_category.items())},
        "latency_ms": {
            "p50": int(statistics.median(latencies)) if latencies else None,
            "p95": int(sorted(latencies)[int(0.95 * (len(latencies) - 1))]) if latencies else None,
        },
        "promotion_gate": {
            "checks": gate_checks,
            "passed": all(gate_checks.values()),
            "note": (
                "Necessary, not sufficient: also requires a post-model-cutoff held-out set "
                "and a shadow champion/challenger period before any sizing influence."
            ),
        },
        "cases": [
            {
                "case_id": r["case"].case_id,
                "category": r["case"].category,
                "expected": r["case"].expected["label"],
                "llm": _pred_label(r["catalyst"]),
                "baseline": r["baseline"],
                "llm_run_id": r["catalyst"].run_id,
                "dilution_expected": bool(r["case"].expected.get("is_dilutive", False)),
                "dilution_llm": r["dilution"].parsed["is_dilutive"] if r["dilution"].valid else None,
                "error": r["catalyst"].error,
            }
            for r in per_case
        ],
    }


def report_filename(report: dict[str, Any]) -> str:
    model = re.sub(r"[^A-Za-z0-9_.-]+", "_", report["model"])[:60]
    sha = report["tasks"][CATALYST_CLASSIFICATION.name]["prompt_sha256"][:12]
    return f"extractor-eval-{model}-{sha}-{report['split']}.json"


def write_report(report: dict[str, Any], out_dir: str | Path) -> Path:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    path = out / report_filename(report)
    path.write_text(json.dumps(report, indent=2, sort_keys=True, default=str))
    return path
