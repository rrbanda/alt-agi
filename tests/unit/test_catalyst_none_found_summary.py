"""Issue #149 / #150: a NONE_FOUND catalyst item must not deny filings the run found.

The pipeline-audit found records whose per-symbol factual_summary read "No SEC filings in past
5 trading days" while the same record's evidence listed in-window filings for that symbol (they
were found, just not classified as catalysts).
"""

from __future__ import annotations

from datetime import UTC, datetime

from alt_agi.pipeline.skills.catalyst import CatalystRun, NewsLeg, assess_symbol

SESSION = "2026-12-22"


def _run() -> CatalystRun:
    return CatalystRun(
        session_date=SESSION,
        session_dt=datetime(2026, 12, 22, 14, 30, tzinfo=UTC),
        now=datetime(2026, 12, 22, 14, 35, tzinfo=UTC),
        news=NewsLeg(available=False, failed=False, by_symbol={}, limitations=[]),
    )


def _item(run: CatalystRun) -> dict:
    (item,) = run.catalysts
    return item


def test_none_found_with_in_window_filings_says_they_were_found_not_absent():
    run = _run()
    filings = [
        {"form": "10-Q", "filed_at": "2026-12-17", "accession_no": "0000950170-26-000111"},
        {"form": "10-Q", "filed_at": "2026-12-18", "accession_no": "0000950170-26-000222"},
    ]
    assess_symbol(run, "GIS", {"available": True, "filings": filings})

    item = _item(run)
    assert item["status"] == "NONE_FOUND"
    summary = item["factual_summary"]
    assert "No SEC filings" not in summary
    assert "2 SEC filing" in summary and "none classified as a catalyst" in summary
    # the item cites the filings it describes, and they are in the record's evidence
    cited = item["evidence_ids"]
    assert cited and set(cited) <= {e["evidence_id"] for e in run.evidence}


def test_none_found_without_filings_keeps_the_absence_statement():
    run = _run()
    assess_symbol(run, "XYZ", {"available": True, "filings": []})

    item = _item(run)
    assert item["status"] == "NONE_FOUND"
    assert item["factual_summary"].startswith("No SEC filings in past 5 trading days")
    assert item["evidence_ids"] == []
