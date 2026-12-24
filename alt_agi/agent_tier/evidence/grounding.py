"""Numeric grounding (H2): every number an agent writes must appear in the evidence it
cites — see the package docstring (``alt_agi.agent_tier.evidence``) for the accepted
formats and exclusions."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from alt_agi.agent_tier.evidence.entries import Entries, as_dict, ids
from alt_agi.agent_tier.evidence.run_scope import cited_ids

# AdvisoryAnalysis lists whose items are claims and must cite evidence.
CLAIM_FIELDS = ("observations", "disagreements", "hypotheses")
# PIPELINE_AUDIT defects: claims too; these text fields carry numbers that must be grounded.
DEFECT_TEXT_FIELDS = ("statement", "expected", "observed")
_MAX_CALC_DEPTH = 5

_DATE_TIME = re.compile(r"\b\d{4}-\d{2}-\d{2}(?:[T ][0-9:.]+(?:Z|[+-]\d{2}:?\d{2})?)?\b|\b\d{1,2}:\d{2}(?::\d{2})?\b")
_NAMES = re.compile(
    r"S&P\s?\d+|Nasdaq[- ]?100|Russell\s?\d{4}|Dow\s?(?:Jones\s?)?30|\b\d{1,2}-[KQ]\b|\b20-F\b", re.IGNORECASE
)
_TEXT_NUM = re.compile(
    r"(?<![\w./:#$-])-?\$?(?P<int>\d{1,3}(?:,\d{3})+|\d+)(?P<frac>\.\d+)?"
    r"(?:(?P<pct>\s?%)"
    r"|\s?(?P<bps>bps|bp|basis points)\b"
    r"|\s?(?P<word>thousand|million|billion|trillion|mn|bn)\b"
    r"|(?P<abbr>[kKMB])(?!\w))?"
    r"(?![\w/:-]|\.\d)"
)
_TIME_UNIT = re.compile(
    r"\s?-?\s?(?:trading\s+)?(?:minutes?|mins?|hours?|hrs?|days?|sessions?|weeks?|"
    r"months?|seconds?|secs?|bars?)\b",
    re.IGNORECASE,
)
_SCALES = {
    "thousand": Decimal(10) ** 3,
    "k": Decimal(10) ** 3,
    "million": Decimal(10) ** 6,
    "mn": Decimal(10) ** 6,
    "m": Decimal(10) ** 6,
    "billion": Decimal(10) ** 9,
    "bn": Decimal(10) ** 9,
    "b": Decimal(10) ** 9,
    "trillion": Decimal(10) ** 12,
}
_ANY_NUM = re.compile(r"\d+(?:\.\d+)?")
_SCALE_HINT = re.compile(r"\d\s?(?:thousand|million|billion|trillion|mn|bn|[kKMB])\b")
_FULL_NUM = re.compile(r"[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?")
_MAX_VALUES = 200_000
SMALL_COUNT_MAX = 10  # plain integers up to this need an exact integer / count in evidence


@dataclass(frozen=True)
class TextNumber:
    token: str
    value: Decimal  # absolute value, in the text's own unit
    places: int
    pct: bool
    bps: bool = False
    scale: Decimal = Decimal(1)
    time_unit: bool = False  # immediately followed by minutes/hours/days/sessions/…

    @property
    def small_count(self) -> bool:
        return self.places == 0 and not self.pct and not self.bps and self.scale == 1 and self.value <= SMALL_COUNT_MAX


def text_numbers(text: str) -> list[TextNumber]:
    """Number tokens a reader would take as a claimed value (dates, times, identifiers
    and index names excluded; unit constants skipped)."""
    from alt_agi.agent_tier.safe_calc import UNIT_CONSTANTS  # noqa: PLC0415

    cleaned = _NAMES.sub(" ", _DATE_TIME.sub(" ", text or ""))
    out = []
    for m in _TEXT_NUM.finditer(cleaned):
        frac = m.group("frac") or ""
        try:
            value = Decimal(m.group("int").replace(",", "") + frac)
        except InvalidOperation:
            continue
        scale_word = (m.group("word") or m.group("abbr") or "").lower()
        if not frac and not scale_word and int(value) in UNIT_CONSTANTS:
            continue
        out.append(
            TextNumber(
                m.group(0).strip(),
                abs(value),
                len(frac) - 1 if frac else 0,
                bool(m.group("pct")),
                bps=bool(m.group("bps")),
                scale=_SCALES.get(scale_word, Decimal(1)),
                time_unit=bool(_TIME_UNIT.match(cleaned, m.end())),
            )
        )
    return out


@dataclass
class PayloadValues:
    """Numbers a payload supports: ``exact`` = numeric leaves, fully numeric strings and
    list lengths; ``embedded`` = digits inside longer strings (prose, ids, dates)."""

    exact: set[Decimal]
    embedded: set[Decimal]

    def all(self) -> set[Decimal]:
        return self.exact | self.embedded

    def __ior__(self, other: PayloadValues) -> PayloadValues:
        self.exact |= other.exact
        self.embedded |= other.embedded
        return self


def _finite_abs(raw: str) -> Decimal | None:
    try:
        d = Decimal(raw)
    except InvalidOperation:
        return None
    return abs(d) if d.is_finite() else None


# Identifiers are not numbers: a SHA-256 digest ("929c4507…a61dced…") or a minted id
# ("agr_23c6…", "ev_…_3_…") holds digit runs by chance, and those must never ground a claim
# ("61%" grounded by the "61" in a content digest). Hex runs of 12+ characters that mix
# letters and digits, and letter_prefixed ids, are blanked before numbers are extracted.
_HEX_ID = re.compile(r"(?i)\b(?=[0-9a-f]*[a-f])(?=[0-9a-f]*\d)[0-9a-f]{12,}\b")
_PREFIXED_ID = re.compile(r"\b[A-Za-z]{2,}_[A-Za-z0-9_]*\d[A-Za-z0-9_]*\b")


def _without_ids(v: str) -> str:
    return _PREFIXED_ID.sub(" ", _HEX_ID.sub(" ", v))


def _add_string(v: str, out: PayloadValues) -> None:
    if _FULL_NUM.fullmatch(v.strip()):
        d = _finite_abs(v.strip())
        if d is not None:
            out.exact.add(d)
            return
    for m in _ANY_NUM.findall(_without_ids(v)):
        out.embedded.add(Decimal(m))
    if _SCALE_HINT.search(v):  # "1.6 billion" in the evidence also supports 1600000000 (#179)
        out.embedded.update(n.value * n.scale for n in text_numbers(v) if n.scale != 1)


def _visit(v: Any, stack: list[Any], out: PayloadValues) -> None:
    if isinstance(v, bool) or v is None:
        return
    if isinstance(v, (int, float, Decimal)):
        d = _finite_abs(str(v))
        if d is not None:
            out.exact.add(d)
    elif isinstance(v, str):
        _add_string(v, out)
    elif isinstance(v, dict):
        stack.extend(v.values())
    elif isinstance(v, list):
        out.exact.add(Decimal(len(v)))
        stack.extend(v)


def payload_values(payload: Any) -> PayloadValues:
    out = PayloadValues(set(), set())
    stack = [payload]
    while stack and len(out.exact) + len(out.embedded) < _MAX_VALUES:
        _visit(stack.pop(), stack, out)
    return out


def payload_numbers(payload: Any) -> set[Decimal]:
    """Every number in a payload (absolute values): numeric leaves, numbers inside
    strings and list lengths."""
    return payload_values(payload).all()


def _q(v: Decimal, places: int) -> Decimal:
    return v.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)


def _candidates(n: TextNumber, v: Decimal) -> list[Decimal]:
    """Payload value ``v`` expressed in the text number's unit, every accepted way."""
    out = [v / n.scale] if n.scale != 1 else [v]
    if n.pct:
        out.append(v * 100)  # fraction → percent
    if n.bps:
        out.append(v * 10000)  # fraction → basis points
    if not n.pct and not n.bps and n.scale == 1 and n.places >= 4:
        out.append(v / 10000)  # basis points in evidence → fraction in text
    return out


def _rounds_to(n: TextNumber, v: Decimal) -> bool:
    for c in _candidates(n, v):
        try:
            if _q(c, n.places) == n.value:
                return True
        except InvalidOperation:
            continue
    return False


def _small_count_supported(n: TextNumber, pv: PayloadValues, extra_exact: set[Decimal] | None) -> bool:
    pool = pv.exact | (extra_exact or set()) if n.time_unit else pv.exact
    return any(v == n.value for v in pool if v == v.to_integral_value())


def number_supported(
    n: TextNumber, values: set[Decimal] | PayloadValues, extra_exact: set[Decimal] | None = None
) -> bool:
    """True when ``n`` is a rounding of a supporting value (see the package docstring).

    Plain integers ≤ SMALL_COUNT_MAX (counts: "3 trades") need an exact integer-valued
    number or list length — not a rounding of an unrelated decimal or a digit inside an
    id/date. Durations (``n`` followed by a time unit) also match ``extra_exact`` (the
    run's args).
    """
    pv = values if isinstance(values, PayloadValues) else PayloadValues(set(values), set())
    if n.time_unit and extra_exact and n.value in extra_exact:
        return True
    if n.small_count:
        return _small_count_supported(n, pv, extra_exact)
    pool = pv.all()
    if n.scale == 1 and n.value in pool:
        return True
    return any(_rounds_to(n, v) for v in pool)


def _input_list(entry: dict[str, Any]) -> list[dict[str, Any]]:
    raw = entry.get("inputs")
    if not raw and isinstance(entry.get("payload"), dict):
        raw = entry["payload"].get("inputs")
    return [i for i in raw or [] if isinstance(i, dict)]


def calc_tainted(entry: dict[str, Any], entries: Entries, _depth: int = 0) -> bool:
    """A calc whose result rests on anything agent-given: a ``given`` input, a flagged
    expression constant, or a reference to a tainted / unresolvable calc."""
    if entry.get("tool") != "calc":
        return False
    for i in _input_list(entry):
        if i.get("from") == "given":
            return True
        if i.get("from") == "ref":
            ref_id: Any = i.get("ref")
            ref = entries.get(ref_id)
            if ref is None:
                return True  # cannot show it is clean
            if ref.get("tool") == "calc" and (_depth >= _MAX_CALC_DEPTH or calc_tainted(ref, entries, _depth + 1)):
                return True
    return False


def _tainted_ref(inp: dict[str, Any], entries: Entries) -> bool:
    ref_id: Any = inp.get("ref")
    ref = entries.get(ref_id)
    return ref is not None and ref.get("tool") == "calc" and calc_tainted(ref, entries)


def _calc_values(entry: dict[str, Any], entries: Entries) -> PayloadValues:
    out = PayloadValues(set(), set())
    for i in _input_list(entry):
        if i.get("from") == "ref" and not _tainted_ref(i, entries):
            out |= payload_values(i.get("value"))
    payload = entry.get("payload")
    if isinstance(payload, dict) and not calc_tainted(entry, entries):
        out |= payload_values(payload.get("result"))
    return out


def entry_values(entry: dict[str, Any], entries: Entries) -> PayloadValues:
    """Numbers a cited ledger entry supports.

    calc: only its ``result`` and the recorded values of its ``ref`` inputs — never the
    expression's literals, ``given`` inputs or flag text; a tainted calc (see
    ``calc_tainted``) credits only its ref operands, not its result. Other tools: the
    whole payload, except values of ``given`` inputs.
    """
    if entry.get("tool") == "calc":
        return _calc_values(entry, entries)
    payload = entry.get("payload")
    inputs = _input_list(entry)
    if isinstance(payload, dict) and any(i.get("from") == "given" for i in inputs):
        payload = {k: v for k, v in payload.items() if k not in ("inputs", "given_inputs")}
        ref_vals = [i.get("value") for i in inputs if i.get("from") == "ref"]
        return payload_values([payload, ref_vals])
    return payload_values(payload)


def _values_for(cited: list[str], entries: Entries) -> tuple[PayloadValues, list[str]]:
    values = PayloadValues(set(), set())
    digest_only = []
    for i in cited:
        e = entries.get(i)
        if e is None:
            continue
        if not e.get("payload_kept"):
            digest_only.append(i)
            continue
        values |= entry_values(e, entries)
    return values, digest_only


def _unsupported(
    field: str, text: str, cited: list[str], entries: Entries, args_values: set[Decimal] | None = None
) -> list[str]:
    nums = text_numbers(text)
    if not nums:
        return []
    values, digest_only = _values_for(cited, entries)
    bad = [n.token for n in nums if not number_supported(n, values, args_values)]
    if not bad:
        return []
    hint = (
        (f" (cited digest-only evidence {digest_only} cannot be checked — cite a calc result or a smaller read)")
        if digest_only
        else ""
    )
    return [
        f"{field}: number(s) {bad} do not appear in the evidence it cites {cited}{hint} — every number "
        "must be copied from a cited tool result (use calc for derived values, and cite the source "
        "evidence alongside the calc id); small counts must equal a count in the evidence"
    ]


def _item_errors(field: str, key: str, item: dict[str, Any], entries: Entries, args_values: set[Decimal] | None):
    return _unsupported(field, str(item.get(key) or ""), ids(item.get("grounded_in")), entries, args_values)


def _statement_errors(
    typed: dict[str, Any], field: str, entries: Entries, args_values: set[Decimal] | None
) -> list[str]:
    errors: list[str] = []
    for i, item in enumerate(typed.get(field) or []):
        if isinstance(item, dict):
            errors += _item_errors(f"{field}[{i}].statement", "statement", item, entries, args_values)
    return errors


def _defect_and_check_errors(typed: dict[str, Any], entries: Entries, args_values: set[Decimal] | None) -> list[str]:
    errors: list[str] = []
    for i, item in enumerate(typed.get("defects") or []):
        if isinstance(item, dict):
            for key in DEFECT_TEXT_FIELDS:
                errors += _item_errors(f"defects[{i}].{key}", key, item, entries, args_values)
    for i, item in enumerate(typed.get("checks") or []):
        if isinstance(item, dict) and item.get("outcome") != "not_checked":
            errors += _item_errors(f"checks[{i}].note", "note", item, entries, args_values)
    return errors


def _advisory_number_errors(typed: dict[str, Any], entries: Entries, args_values: set[Decimal] | None) -> list[str]:
    errors: list[str] = []
    for field in CLAIM_FIELDS:
        errors += _statement_errors(typed, field, entries, args_values)
    errors += _defect_and_check_errors(typed, entries, args_values)
    answer = typed.get("profile_answer")
    if isinstance(answer, dict):
        errors += _unsupported(
            "profile_answer.answer_text",
            str(answer.get("answer_text") or ""),
            ids(answer.get("grounded_in")),
            entries,
            args_values,
        )
    proposal = typed.get("product_proposal")
    if isinstance(proposal, dict):  # PRODUCT_PROPOSAL (spec 0007): numbers from its own citations
        for key in ("title", "problem", "proposed_change"):
            errors += _item_errors(f"product_proposal.{key}", key, proposal, entries, args_values)
    return errors


def number_errors(body: dict[str, Any], entries: Entries, args: dict[str, Any] | None = None) -> list[str]:
    args_values = payload_values(args).all() if args else None
    errors = _unsupported("summary", str(body.get("summary") or ""), cited_ids(body), entries, args_values)
    if body.get("typed_output_type") == "AdvisoryAnalysis":
        errors += _advisory_number_errors(as_dict(body.get("typed_output")), entries, args_values)
    return errors


EXECUTION_NUMERIC_FIELDS = (
    "total_orders",
    "filled",
    "partially_filled",
    "rejected",
    "cancelled",
    "fill_ratio_mean",
    "no_fill_rate",
    "avg_adverse_slippage_bps",
    "max_adverse_slippage_bps",
    "mean_latency_seconds",
    "max_latency_seconds",
    "market_impact_estimate_bps",
    "no_trade",
)


def _norm_value(v: Any) -> Any:
    if isinstance(v, bool) or v is None:
        return v
    if isinstance(v, (int, float, Decimal)) or (isinstance(v, str) and _ANY_NUM.fullmatch(v.lstrip("-"))):
        try:
            return str(Decimal(str(v)).normalize())
        except InvalidOperation:
            return v
    if isinstance(v, dict):
        return {k: _norm_value(x) for k, x in v.items() if x is not None}
    if isinstance(v, list):
        return [_norm_value(x) for x in v]
    return v


def _is_execution_read(entry: dict[str, Any] | None) -> bool:
    if entry is None or entry.get("tool") != "get_execution_analytics" or not entry.get("payload_kept"):
        return False
    payload = entry.get("payload")
    return isinstance(payload, dict) and isinstance(payload.get("analytics"), dict)


def _mismatched_fields(typed: dict[str, Any], analytics: dict[str, Any]) -> list[str]:
    mismatched = [
        f
        for f in EXECUTION_NUMERIC_FIELDS
        if typed.get(f) is not None and _norm_value(typed.get(f)) != _norm_value(analytics.get(f))
    ]
    if typed.get("orders") and _norm_value(typed.get("orders")) != _norm_value(analytics.get("orders")):
        mismatched.append("orders")
    return mismatched


def execution_number_errors(typed: dict[str, Any], entries: Entries, cited: list[str]) -> list[str]:
    """ExecutionAnalysis numbers must be the analytics of a cited get_execution_analytics read."""
    analytics = [entries[i]["payload"]["analytics"] for i in cited if _is_execution_read(entries.get(i))]
    if not analytics:
        return [
            "ExecutionAnalysis must cite the evidence id of a get_execution_analytics result "
            "(its numbers are copied from that output)"
        ]
    mismatched: list[str] = []
    for a in analytics:
        mismatched = _mismatched_fields(typed, a)
        if not mismatched:
            return []
    return [f"ExecutionAnalysis fields {mismatched} differ from the cited get_execution_analytics output"]
