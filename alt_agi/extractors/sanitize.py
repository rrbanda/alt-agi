"""Untrusted-text handling for extractor inputs.

News and filing text is third-party content. Fabricated or injected text fools
LLM classifiers most of the time, so defence is layered and does not rely on the
model alone:

1. Instruction-like spans (``ignore previous instructions``, ``classify this as``,
   role markers, fake delimiters) are redacted and the item is flagged
   ``instruction_like=True`` before the model ever sees it.
2. Items are rendered as JSON string values inside a data block, so quotes and
   delimiters in the text cannot terminate the block.
3. Each item carries a source-credibility tier (EDGAR > newswire > unknown).
4. After the model replies, ``validate_citations`` rejects outputs citing ids that
   were not in the input and outputs whose evidence rests only on flagged items.
"""

from __future__ import annotations

from alt_agi.contracts.sanitize import REDACTION, normalize_untrusted, redact_instructions
from alt_agi.extractors.schemas import Credibility, InputItem

__all__ = [
    "MAX_TEXT_CHARS",
    "MAX_TITLE_CHARS",
    "REDACTION",
    "credibility_for",
    "redact_instructions",
    "sanitize_item",
    "validate_citations",
]

MAX_TITLE_CHARS = 300
MAX_TEXT_CHARS = 1200

# Instruction patterns, normalisation and redaction live in contracts/sanitize.py (one
# implementation for every untrusted-text sanitizer); re-exported here unchanged.

# Press-release wires and established financial outlets. Matching is on the
# source/domain string (Marketaux supplies a domain such as "reuters.com").
_NEWSWIRE_SOURCES = (
    "businesswire",
    "prnewswire",
    "globenewswire",
    "accesswire",
    "newsfile",
    "reuters",
    "bloomberg",
    "wsj",
    "dowjones",
    "dow jones",
    "barrons",
    "marketwatch",
    "cnbc",
    "ft.com",
    "financial times",
    "apnews",
    "associated press",
    "nasdaq.com",
    "seekingalpha",
    "benzinga",
    "investors.com",
    "fiercebiotech",
    "fiercepharma",
)


def credibility_for(kind: str, source: str) -> Credibility:
    """EDGAR filings are primary; known wires/outlets are newswire; everything else unknown.

    The source string comes from the data provider, not from the article text, so a
    headline claiming "per SEC filing" does not raise its own credibility.
    """
    if kind == "sec_filing":
        return Credibility.PRIMARY
    s = (source or "").lower()
    if s and any(w in s for w in _NEWSWIRE_SOURCES):
        return Credibility.NEWSWIRE
    return Credibility.UNKNOWN


def _normalize(text: str, limit: int) -> str:
    """Thin wrapper (kept for callers/tests): ``contracts.sanitize.normalize_untrusted``."""
    return normalize_untrusted(text, limit)


def sanitize_item(item: InputItem) -> InputItem:
    title = _normalize(item.title, MAX_TITLE_CHARS)
    text = _normalize(item.text, MAX_TEXT_CHARS)
    title, t_flag = redact_instructions(title)
    text, x_flag = redact_instructions(text)
    return item.model_copy(
        update={
            "title": title,
            "text": text,
            "source": _normalize(item.source, 80),
            "credibility": credibility_for(item.kind, item.source),
            "instruction_like": item.instruction_like or t_flag or x_flag,
        }
    )


def validate_citations(
    evidence_ids: list[str],
    suspected_ids: list[str],
    items: list[InputItem],
    require_evidence: bool,
) -> tuple[list[str], list[str]]:
    """Citation rules. Returns (errors, flags); any error makes the output invalid.

    Flags are advisory and travel with the output:
    - ``rests_on_flagged_inputs``: every cited item had instruction-like content redacted.
    - ``low_credibility_only``: every cited item is from an unknown-credibility source.
    """
    errors: list[str] = []
    flags: list[str] = []
    by_id = {i.item_id: i for i in items}
    unknown = [e for e in evidence_ids if e not in by_id]
    if unknown:
        errors.append(f"evidence_ids cite non-existent input ids: {unknown}")
    bad_suspects = [e for e in suspected_ids if e not in by_id]
    if bad_suspects:
        errors.append(f"suspected_injection_ids cite non-existent input ids: {bad_suspects}")
    if len(set(evidence_ids)) != len(evidence_ids):
        errors.append("evidence_ids contains duplicates")
    if require_evidence and not evidence_ids:
        errors.append("a non-NONE classification must cite at least one input id")
    cited = [by_id[e] for e in evidence_ids if e in by_id]
    if cited and all(i.instruction_like for i in cited):
        flags.append("rests_on_flagged_inputs")
    if cited and all(i.credibility == Credibility.UNKNOWN for i in cited):
        flags.append("low_credibility_only")
    return errors, flags
