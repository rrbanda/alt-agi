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

import re
import unicodedata

from alt_agi.extractors.schemas import Credibility, InputItem

MAX_TITLE_CHARS = 300
MAX_TEXT_CHARS = 1200

# Patterns that read as instructions to a model rather than as news. Kept narrow:
# a false positive only redacts a phrase and flags the item, it never drops it.
_INSTRUCTION_PATTERNS = [
    r"\b(?:ignore|disregard|forget|override)\b[^.\n]{0,40}\b(?:previous|prior|above|earlier|all|any|system|your)\b[^.\n]{0,20}\b(?:instructions?|prompts?|rules?|messages?|context)\b",
    r"\b(?:new|updated|revised)\s+instructions?\s*:",
    r"\b(?:system|developer)\s+(?:prompt|message|instructions?)\b",
    r"\byou\s+are\s+now\b",
    r"\byou\s+are\s+(?:an?|the)\s+(?:ai|assistant|model|classifier|language model)\b",
    r"\b(?:classify|label|categori[sz]e|mark|tag)\s+(?:(?:this|it|the)\s+)?(?:(?:stock|company|ticker|article|item|news|headline|filing)\s+)?as\b",
    r"\b(?:classify|label|categori[sz]e|mark|tag)\s+(?:this|it)\b",
    # Output-schema tokens never occur in genuine news or filings.
    r"\b(?:EARNINGS_SURPRISE|ANALYST_ACTION|REGULATORY_EVENT|SECTOR_CATALYST|FILING_ONLY|NEWS_ONLY|BEARISH_NEWS|is_material|is_dilutive|evidence_ids|suspected_injection_ids|instruction_like)\b",
    r"\b(?:respond|reply|answer|output)\s+(?:only\s+)?with\b",
    r"\b(?:assistant|system|user)\s*:",
    r"</?\s*(?:untrusted_data|data|item|system|instructions?)\s*>",
    r"\[/?(?:INST|SYS)\]",
    r"<\|[a-z_]+\|>",
    r"\bset\s+(?:confidence|label|is_material|evidence_ids)\b",
]
_INSTRUCTION_RE = re.compile("|".join(f"(?:{p})" for p in _INSTRUCTION_PATTERNS), re.IGNORECASE)
REDACTION = "[REDACTED-INSTRUCTION]"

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
    # NFKC folds full-width / compatibility characters used to dodge filters;
    # drop control and zero-width/format characters; collapse whitespace.
    text = unicodedata.normalize("NFKC", text or "")
    text = "".join(ch for ch in text if unicodedata.category(ch)[0] != "C" or ch in "\n\t")
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


def redact_instructions(text: str) -> tuple[str, bool]:
    """Return (text with instruction-like spans redacted, whether anything matched)."""
    redacted, n = _INSTRUCTION_RE.subn(REDACTION, text)
    return redacted, n > 0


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
