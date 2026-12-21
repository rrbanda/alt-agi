"""Person-facing agent records never read as personal advice (pure; no I/O).

alt-agi describes a person's own rules and fetched facts. It never tells them what to buy, sell or
hold, never sizes a trade and never says an approach suits them (docs/product/ux-research.md). This
check refuses those phrasings in the text of PROFILE_REVIEW / PROFILE_ANSWER / CHAT_NOTE / OFFICE_BRIEF records. Text
inside quotation marks is exempt only when it appears in the run's own evidence (the person's rule,
thesis or reason as stored) — quoting is for their words, not a way around the check.
"""

from __future__ import annotations

import re
from typing import Any

# OFFICE_BRIEF narrates the owner's pot decisions and positions (spec 0007): the same check applies.
PERSON_KINDS = frozenset({"PROFILE_REVIEW", "PROFILE_ANSWER", "CHAT_NOTE", "OFFICE_BRIEF"})
# double quotes, curly quotes, or single quotes that open after whitespace (not an apostrophe)
_QUOTED = re.compile(r"\"[^\"]*\"|“[^”]*”|(?:(?<=\s)|^)'[^']{3,}'(?=[\s.,;:!?]|$)")
_TRADE_VERB = r"(?i:buy|sell|short|trim|add\s+to|exit|cover|take\s+profits?\s+on|get\s+out\s+of)"
_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("advice", re.compile(r"(?i:\b(?:you\s+should|you\s+ought\s+to|i(?:'d|\s+would)?\s+recommend|i\s+suggest|"
                          r"my\s+recommendation|we\s+recommend)\b)")),
    ("suitability", re.compile(r"(?i:\b(?:suits?\s+you|right\s+for\s+you|fits?\s+you|best\s+for\s+you|"
                               r"ideal\s+for\s+you)\b)")),
    ("instruction", re.compile(rf"(?:^|[.!?;:]\s+){_TRADE_VERB}\s+(?:(?i:more|some|your)\s+)?[A-Z][A-Z0-9.]{{0,5}}\b")),
    ("sizing", re.compile(rf"\b{_TRADE_VERB}\s+\d[\d,]*\s+(?i:shares|contracts)\b")),
    ("nudge", re.compile(r"(?i:\bconsider\s+(?:buying|selling|shorting|trimming|adding|exiting|reducing)\b)")),
)  # fmt: skip


def _statements(typed: dict[str, Any]) -> list[str]:
    items = [i for key in ("observations", "disagreements", "hypotheses") for i in typed.get(key) or []]
    return [str(i.get("statement") or "") for i in items if isinstance(i, dict)]


def _texts(typed: dict[str, Any], summary: str | None) -> list[str]:
    answer = typed.get("profile_answer")
    answer_text = str(answer.get("answer_text") or "") if isinstance(answer, dict) else ""
    out = [summary or "", str(typed.get("summary") or ""), answer_text, *_statements(typed)]
    out += [str(q) for q in typed.get("open_questions") or []]
    return [t for t in out if t]


def _norm(text: str) -> str:
    return " ".join(text.lower().split())


def _unquote_known(text: str, known: str) -> str:
    """Blank quoted spans that appear verbatim (case / spacing aside) in ``known``; keep the rest."""

    def blank(m: re.Match[str]) -> str:
        inner = _norm(m.group(0)[1:-1])
        return " " if inner and inner in known else m.group(0)[1:-1]

    return _QUOTED.sub(blank, text)


def advice_errors(typed: dict[str, Any], summary: str | None = None, known_text: str = "") -> list[str]:
    """One error per phrasing that reads as personal advice (empty: none, or not a person kind).
    ``known_text``: the run's own evidence as text (quoted spans found there are the person's words)."""
    if typed.get("analysis_kind") not in PERSON_KINDS:
        return []
    known = _norm(known_text)
    errors = []
    for text in _texts(typed, summary):
        bare = _unquote_known(text, known)
        for label, pattern in _PATTERNS:
            m = pattern.search(bare)
            if m:
                errors.append(
                    f"reads as personal advice ({label}: {m.group(0).strip()!r}) — describe the person's own rules "
                    "and the facts; never what to buy, sell or hold, a size, or that something suits them"
                )
    return errors
