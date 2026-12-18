"""Untrusted-text sanitizers — one module for every place third-party or agent text is
rendered somewhere it could be mistaken for structure or instructions.

Pure functions (stdlib only), so every layer may use them:

* ``normalize_untrusted`` — NFKC fold, drop control / zero-width / format characters,
  collapse whitespace, truncate. Extractor inputs (news / filing text) before a model
  sees them.
* ``redact_instructions`` — replace instruction-like spans (``ignore previous
  instructions``, role markers, fake delimiters, output-schema tokens) with
  ``REDACTION`` and report whether anything matched.
* ``fence_safe_text`` — operator text pasted into an agent run's args code fence:
  control characters → space, backticks → ``'``, ``<``/``>`` → single guillemets (U+2039 / U+203A) so the text can
  neither close the fence nor imitate ``<alt_agi_skill>`` tags.
* ``neutralise_markdown`` — agent text rendered into a (possibly public) GitHub issue:
  ``@`` gets a zero-width space so mentions cannot ping, ``<!--`` is escaped so no HTML
  comment (or hidden marker) can be opened.

Each function reproduces the exact output of the implementation it replaced
(``extractors.sanitize._normalize`` / ``redact_instructions``,
``services.copilot_requests.sanitize_request_text``, ``agent_tier.escalation.neutralise``);
those names remain as thin wrappers. tests/unit/test_sanitize_characterization.py pins it.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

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
INSTRUCTION_RE = re.compile("|".join(f"(?:{p})" for p in _INSTRUCTION_PATTERNS), re.IGNORECASE)
REDACTION = "[REDACTED-INSTRUCTION]"

# ASCII control characters except \t and \n (fence_safe_text)
_ASCII_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def normalize_untrusted(text: str, limit: int) -> str:
    """NFKC-fold (full-width / compatibility characters used to dodge filters), drop
    control and zero-width / format characters (Unicode category C, except ``\\n``/``\\t``),
    collapse whitespace, strip and truncate to ``limit`` characters."""
    text = unicodedata.normalize("NFKC", text or "")
    text = "".join(ch for ch in text if unicodedata.category(ch)[0] != "C" or ch in "\n\t")
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


def redact_instructions(text: str) -> tuple[str, bool]:
    """Return (text with instruction-like spans redacted, whether anything matched)."""
    redacted, n = INSTRUCTION_RE.subn(REDACTION, text)
    return redacted, n > 0


def fence_safe_text(text: str) -> str:
    """Text safe inside a markdown code fence / next to XML-like tags; meaning unchanged."""
    out = _ASCII_CONTROL.sub(" ", text or "")
    out = out.replace("`", "'").replace("<", "‹").replace(">", "›")
    return out.strip()


def neutralise_markdown(text: Any) -> str:
    """Inert in rendered GitHub markdown: no @-mention pings, no ``<!--`` comments."""
    return str(text if text is not None else "").replace("@", "@\u200b").replace("<!--", "&lt;!--")


__all__ = [
    "INSTRUCTION_RE",
    "REDACTION",
    "fence_safe_text",
    "neutralise_markdown",
    "normalize_untrusted",
    "redact_instructions",
]
