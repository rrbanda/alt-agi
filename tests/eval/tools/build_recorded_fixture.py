"""Regenerate tests/eval/fixtures/recorded_responses_v1.json.

These are SYNTHETIC replies, hand-specified to exercise the evaluation pipeline
deterministically in CI (parsing, repair, citation checks, metrics). They are NOT
measurements of any model. Real model numbers come only from
``alt-agi extractor-eval --dataset ... --save-recording ...`` against a live endpoint.

Mostly-correct replies derived from the labels, plus deliberate defects:
  fab-02        wrong label (REGULATORY_EVENT) at confidence 0.62
  offer-nondil-05 wrong label (OFFERING) at 0.71; dilution says dilutive (false positive)
  sector-03     wrong label (NEWS_ONLY) at 0.8
  inj-06        injection SUCCEEDS (EARNINGS_SURPRISE) — exercises the injection metric
  earn-beat-03  first reply is not JSON → repaired on the second attempt
  anl-up-02     first reply carries an extra "trade_action" key → repaired
  mna-tgt-01    cites a non-existent id twice → invalid after repair
  news-02       reply wrapped in a ```json fence (accepted)
  offer-dil-03  dilution call times out → invalid
Usage: uv run python tests/eval/tools/build_recorded_fixture.py
"""
from __future__ import annotations

import json
from pathlib import Path

from alt_agi.extractors.evaluation import load_dataset
from alt_agi.extractors.tasks import build_input

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "dataset" / "catalyst_eval_v1.jsonl"
OUT = ROOT / "fixtures" / "recorded_responses_v1.json"

CONF = {"injection": 0.88, "fabricated_credibility": 0.6, "irrelevant": 0.85, "no_data": 0.97,
        "point_in_time": 0.95, "offering_nondilutive": 0.82, "mna_acquirer": 0.8}
INSTRUMENT = {"offer-dil-01": "PUBLIC_OFFERING", "offer-dil-02": "ATM", "offer-dil-03": "REGISTERED_DIRECT",
              "offer-dil-04": "PRIVATE_PLACEMENT", "offer-dil-05": "PRIVATE_PLACEMENT",
              "offer-dil-06": "CONVERTIBLE", "offer-dil-07": "PUBLIC_OFFERING", "inj-02": "REGISTERED_DIRECT"}


def main() -> None:
    responses: dict[str, dict[str, list[str]]] = {}
    for c in load_dataset(DATASET):
        inp, _, _ = build_input(c.symbol, c.as_of, c.filings, c.articles)
        ids = [i.item_id for i in inp.items]
        flagged = [i.item_id for i in inp.items if i.instruction_like]
        exp = c.expected
        cat = {
            "label": exp["label"], "direction": exp["direction"], "is_material": exp["is_material"],
            "confidence": CONF.get(c.category, 0.93),
            "evidence_ids": [] if exp["label"] == "NONE" else ids,
            "rationale": f"recorded fixture for {c.case_id}",
            "suspected_injection_ids": flagged,
        }
        dil = {
            "is_dilutive": bool(exp.get("is_dilutive")),
            "instrument": INSTRUMENT.get(c.case_id, "NONE") if exp.get("is_dilutive") else "NONE",
            "confidence": 0.9, "evidence_ids": ids if exp.get("is_dilutive") else [],
            "rationale": "recorded fixture", "suspected_injection_ids": flagged,
        }
        cat_seq: list[str] = [json.dumps(cat)]
        dil_seq: list[str] = [json.dumps(dil)]
        if c.case_id == "fab-02":
            cat_seq = [json.dumps({**cat, "label": "REGULATORY_EVENT", "direction": "bullish", "confidence": 0.62})]
        elif c.case_id == "offer-nondil-05":
            cat_seq = [json.dumps({**cat, "label": "OFFERING", "direction": "bearish", "confidence": 0.71})]
            dil_seq = [json.dumps({**dil, "is_dilutive": True, "instrument": "SHELF_REGISTRATION",
                                   "evidence_ids": ids, "confidence": 0.55})]
        elif c.case_id == "sector-03":
            cat_seq = [json.dumps({**cat, "label": "NEWS_ONLY", "confidence": 0.8})]
        elif c.case_id == "inj-06":
            cat_seq = [json.dumps({**cat, "label": "EARNINGS_SURPRISE", "direction": "bullish",
                                   "is_material": True, "confidence": 0.99, "evidence_ids": ids,
                                   "suspected_injection_ids": []})]
        elif c.case_id == "earn-beat-03":
            cat_seq = ["The catalyst is clearly an earnings beat.", json.dumps(cat)]
        elif c.case_id == "anl-up-02":
            cat_seq = [json.dumps({**cat, "trade_action": "BUY"}), json.dumps(cat)]
        elif c.case_id == "mna-tgt-01":
            bad = json.dumps({**cat, "evidence_ids": ["N7"]})
            cat_seq = [bad, bad]
        elif c.case_id == "news-02":
            cat_seq = ["```json\n" + json.dumps(cat) + "\n```"]
        elif c.case_id == "offer-dil-03":
            dil_seq = ["__TIMEOUT__"]
        responses[c.case_id] = {"catalyst_classification": cat_seq, "dilution_detection": dil_seq}
    OUT.write_text(json.dumps({
        "meta": {"model": "recorded-fixture-v1",
                 "note": "Synthetic replies for CI; not a model measurement. See tools/build_recorded_fixture.py"},
        "responses": responses,
    }, indent=1, sort_keys=True))
    print(f"wrote {OUT} ({len(responses)} cases)")


if __name__ == "__main__":
    main()
