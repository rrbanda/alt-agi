"""Evidence grounding for agent runs.

The agent never writes its own evidence. While an alt-agi agent run is active, every
MCP read tool call is recorded in the run's evidence ledger (storage/evidence_ledger.py)
under a server-minted id that is returned to the agent with the tool result. Publish
tools cite those ids only, and:

* the stored record's ``evidence[]`` is rendered by the server from the ledger
  (source, reference, observed_at, payload digest) — ``render_evidence``;
* the REST layer re-checks every agent-principal write against the ledger
  (``check_write``): unknown ids, ids minted in another run, claims with empty
  grounding, evidence entries that do not match the ledger and reviewed record ids
  that exist in neither ``intelligence`` nor ``snapshots`` are rejected (422);
* run verification re-checks every record the run produced (``run_grounding_problems``).

Run scope (H2/M3, ``scope_errors``): every agent record must match the run that produced
it — skill_name = the run's skill, an analysis_kind / typed output the skill is
expected to produce (agent_tier/skill_outputs.py), context.session_date = the run's
session date, strategy_id = the run's strategy, and environment = the run's account
environment, or ``public`` only for public-review skills whose cited evidence is all
public (``entry_is_public``).

Numbers (H2, ``number_errors``): every number written in an AdvisoryAnalysis summary
must appear in the payload of evidence the record cites, and every number in an
observation / disagreement / hypothesis statement must appear in the evidence that
claim cites (``grounded_in``). A text number matches a payload value when the value
rounded to the text's precision equals it. Accepted formats: thousands separators,
signs, ``$``, ``%`` (with or without a space; also a fraction × 100), ``bps`` / ``basis
points`` (also a fraction × 10000; a ≥4-place text fraction also matches bps / 10000),
scale words ``k/K/thousand``, ``M/mn/million``, ``B/bn/billion``, ``trillion`` (text
precision applies in the scaled unit: "1.2 million" ↔ 1,234,567). Plain integers ≤ 10
(counts: "3 trades") need an exact integer-valued number or list length in the cited
payload — not a rounding of a decimal nor a digit inside an id/date string. A number
followed by a time unit (minutes, hours, days, sessions, bars, …) is also accepted when
it equals a number in the run's args (configured windows such as "first 15 minutes").
Cited calc entries credit only their ``result`` and the recorded values of their
``ref`` inputs — never expression literals or ``given`` inputs — and a calc with any
given input / flagged constant (or over such a calc) credits no result at all
(``calc_tainted``). For other tools, values of ``given`` inputs are not credited.
Not checked: ISO dates, clock times, identifiers (ALT-ORB-01, 8-K, ev_ ids), index
names (S&P 500, Nasdaq-100, Russell 2000), the unit constants 0/1/2/100/252/365/10000,
hypothesis ``test_plan``, ``open_questions`` and ``limitations``. ExecutionAnalysis
numbers must equal the ``analytics`` of a cited ``get_execution_analytics`` evidence entry.
SESSION_DEBRIEF ``trade_explanations`` ("explain my day") are checked against the cited
TRADE_OUTCOME read — see agent_tier/trade_explanations.py. A COPILOT_ANSWER's proposals,
fragments and numbers are checked by agent_tier/copilot.py.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.evidence_ledger import EvidenceLedgerRepo

# AdvisoryAnalysis lists whose items are claims and must cite evidence.
CLAIM_FIELDS = ("observations", "disagreements", "hypotheses")
# PIPELINE_AUDIT defects: claims too; these text fields carry numbers that must be grounded.
DEFECT_TEXT_FIELDS = ("statement", "expected", "observed")
# Reads that show one record in full (an audit must have read every record it judges).
RECORD_READ_TOOLS = ("get_intelligence", "get_snapshot")


def ledger() -> EvidenceLedgerRepo:
    return EvidenceLedgerRepo(get_duck())


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _as_dt(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str) and value:
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    return None


def given_inputs(entry: dict[str, Any]) -> list[str]:
    return [str(i.get("name")) for i in entry.get("inputs") or [] if isinstance(i, dict) and i.get("from") == "given"]


def render_evidence(entry: dict[str, Any], as_of: datetime) -> dict[str, Any]:
    """An EvidenceEntry built from a ledger entry — never from agent text."""
    known = _as_dt(entry.get("known_at")) or as_of
    data_ts = _as_dt(entry.get("as_of")) or known
    observed = min(data_ts, as_of)
    available = min(max(known, observed), as_of)
    parts = [f"{entry['tool']} payload sha256:{entry['payload_sha256'][:16]}"]
    if entry.get("derived_from"):
        parts.append("derived from " + ", ".join(entry["derived_from"]))
    given = given_inputs(entry)
    if given:
        parts.append("AGENT-GIVEN inputs (not derived): " + ", ".join(given))
    return {
        "evidence_id": entry["evidence_id"],
        "source": entry["source"],
        "source_reference": entry["source_reference"],
        "observed_at": _iso(observed),
        "available_at": _iso(available),
        "description": "; ".join(parts)[:1000],
        "content_digest": f"sha256:{entry['payload_sha256']}",
    }


def _ids(value: Any) -> list[str]:
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def _id_errors(field: str, ids: list[str], entries: dict[str, dict], run_id: str) -> list[str]:
    errors = []
    for eid in ids:
        entry = entries.get(eid)
        if entry is None:
            errors.append(
                f"{field}: unknown evidence id {eid!r} — cite only ids returned by alt-agi read tools during this run"
            )
        elif entry["run_id"] != run_id:
            errors.append(f"{field}: evidence id {eid!r} was recorded by another agent run")
    return errors


def _rendered_errors(evidence: list, entries: dict[str, dict], run_id: str) -> list[str]:
    """Each evidence entry must be exactly the server rendering of a ledger entry."""
    errors: list[str] = []
    for i, ev in enumerate(evidence):
        if not isinstance(ev, dict):
            errors.append(f"evidence[{i}] is not an object")
            continue
        eid = ev.get("evidence_id")
        entry = entries.get(eid)
        if entry is None or entry["run_id"] != run_id:
            continue  # reported by _id_errors
        if (
            ev.get("source") != entry["source"]
            or ev.get("source_reference") != entry["source_reference"]
            or ev.get("content_digest") != f"sha256:{entry['payload_sha256']}"
        ):
            errors.append(
                f"evidence[{i}] ({eid}) does not match the ledger entry: evidence is "
                "rendered by the server from the run's evidence ledger, not written by the agent"
            )
    return errors


async def _reviewed_errors(ids: list[str]) -> list[str]:
    if not ids:
        return []
    found = await ledger().existing_record_ids(ids)
    missing = [i for i in ids if i not in found]
    return [f"reviewed_record_ids: {missing} exist in neither intelligence nor snapshots"] if missing else []


# ── run scope ─────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class RunScope:
    run_id: str
    skill: str
    session_date: str | None
    strategy_id: str
    environment: str  # account environment (paper | live)
    args: dict[str, Any] = field(default_factory=dict, compare=False, hash=False)


def default_strategy() -> str:
    from alt_agi.config import settings  # noqa: PLC0415

    return settings.AGENT_SCHEDULE_STRATEGY_ID or "ALT-ORB-01"


def default_environment() -> str:
    from alt_agi.config import settings  # noqa: PLC0415

    return settings.AGENT_SCHEDULE_ENVIRONMENT or "paper"


def scope_from_row(row: dict[str, Any]) -> RunScope:
    args = row.get("args") if isinstance(row.get("args"), dict) else {}
    return RunScope(
        run_id=row["run_id"],
        skill=row.get("skill") or "",
        session_date=row.get("session_date") or args.get("session_date") or None,
        strategy_id=str(args.get("strategy_id") or default_strategy()),
        environment=str(args.get("environment") or default_environment()),
        args=dict(args),
    )


async def load_run_scope(run_id: str) -> RunScope | None:
    from alt_agi.storage.agent_runs import AgentRunRepo  # noqa: PLC0415

    row = await AgentRunRepo(get_duck()).get(run_id)
    return scope_from_row(row) if row else None


_PUBLIC_TOOLS = frozenset({"get_market_data"})


def entry_is_public(entry: dict[str, Any], entries: dict[str, dict[str, Any]], _depth: int = 0) -> bool:
    """True when a ledger entry holds only public data (PUBLIC_OBSERVATION records,
    public market data, or a calc over public entries). Unknown → not public."""
    tool = entry.get("tool")
    payload = entry.get("payload")
    if tool in _PUBLIC_TOOLS:
        return True
    if not entry.get("payload_kept") or not isinstance(payload, dict):
        return False
    if tool in ("get_intelligence", "get_snapshot"):
        ctx = payload.get("context") if isinstance(payload.get("context"), dict) else {}
        return (ctx.get("source_type") or payload.get("source_type")) == "PUBLIC_OBSERVATION"
    if tool == "list_intelligence":
        items = payload.get("items") if isinstance(payload.get("items"), list) else []
        for item in items:
            ctx = item.get("context") if isinstance(item, dict) and isinstance(item.get("context"), dict) else {}
            if (ctx.get("source_type") or (item or {}).get("source_type")) != "PUBLIC_OBSERVATION":
                return False
        return True
    if tool == "calc" and _depth < 5:
        refs = [i.get("ref") for i in entry.get("inputs") or [] if isinstance(i, dict) and i.get("from") == "ref"]
        return all(r in entries and entry_is_public(entries[r], entries, _depth + 1) for r in refs)
    return False


async def evidence_closure(ids: list[str]) -> dict[str, dict[str, Any]]:
    """Ledger entries for ``ids`` plus the entries their calc inputs reference."""
    entries = await ledger().get_many(list(dict.fromkeys(ids)))
    for _ in range(5):
        missing = [
            i.get("ref")
            for e in entries.values()
            for i in e.get("inputs") or []
            if isinstance(i, dict) and i.get("from") == "ref" and i.get("ref") not in entries
        ]
        missing = [m for m in missing if isinstance(m, str)]
        if not missing:
            break
        entries.update(await ledger().get_many(missing))
    return entries


def all_public(ids: list[str], entries: dict[str, dict[str, Any]]) -> bool:
    return bool(ids) and all(i in entries and entry_is_public(entries[i], entries) for i in ids)


def claim_is_public(
    grounded: list[str], record_ids: list[str], entries: dict[str, dict[str, Any]], run_id: str
) -> bool:
    """A single claim's own data scope (e.g. one PIPELINE_AUDIT defect): public iff every
    evidence entry it cites (``grounded_in``, minted in ``run_id``) is public data and every
    record it names (``record_ids``) was read in full by one of those public cited reads.
    Unknown / foreign / non-public anything → not public (fail closed)."""
    own = {k: v for k, v in entries.items() if v.get("run_id") == run_id}
    grounded = list(dict.fromkeys(grounded or []))
    if not all_public(grounded, own):
        return False
    public_reads = {own[g].get("source_reference") for g in grounded if own[g].get("tool") in RECORD_READ_TOOLS}
    return all(r in public_reads for r in record_ids or [])


def _claim_record_ids(item: dict[str, Any]) -> list[str]:
    d = item.get("details") if isinstance(item.get("details"), dict) else {}
    return _ids(d.get("record_ids"))


# ── leak guard for public findings (text naming non-public data) ─────────────
# A claim's citations can all be public while its free text names something the run saw
# in non-public evidence (a paper record id, a symbol held in the paper account). Those
# tokens are what a public issue must never carry.
DEFECT_FREE_TEXT_FIELDS = ("statement", "expected", "observed", "check", "fix_area")
_TOKEN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9_.:/-]*[A-Za-z0-9])?")
_SYMBOL = re.compile(r"^[A-Z]{2,5}$")
_ENUM = re.compile(r"^[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+$")
_NUMERIC = re.compile(r"^[0-9.:+/TZ%-]+$")
# Generic upper-case words / index ETFs that identify nothing account-specific.
_SYMBOL_STOP = frozenset(
    {
        "ET",
        "UTC",
        "USD",
        "BUY",
        "SELL",
        "LONG",
        "SHORT",
        "OPEN",
        "HIGH",
        "LOW",
        "NONE",
        "TRUE",
        "FALSE",
        "NULL",
        "PAPER",
        "LIVE",
        "OK",
        "NA",
        "BMO",
        "AMC",
        "ORB",
        "ATR",
        "RSI",
        "EMA",
        "SMA",
        "VWAP",
        "RVOL",
        "FOMC",
        "CPI",
        "PPI",
        "GDP",
        "PCE",
        "SEC",
        "ETF",
        "IPO",
        "EPS",
        "API",
        "MCP",
        "SPY",
        "QQQ",
        "IWM",
        "VIX",
        "DIA",
        "NYSE",
        "AND",
        "OR",
        "NOT",
        "THE",
        "FOR",
        "IS",
        "ID",
        "IDS",
        "GAP",
        "BAR",
        "BARS",
    }
)


def _distinctive(token: str) -> str | None:
    """Normalised form of a token that can identify data (an id or a ticker), else None."""
    if _NUMERIC.match(token) or _ENUM.match(token):
        return None
    if _SYMBOL.match(token):
        return None if token in _SYMBOL_STOP else token  # tickers: case-sensitive
    if len(token) >= 6 and any(c.isdigit() for c in token) and any(c.isalpha() for c in token):
        return token.lower()  # ids: digits + letters
    return None


def text_tokens(text: Any) -> set[str]:
    return {d for t in _TOKEN.findall(str(text or "")) if (d := _distinctive(t)) is not None}


def _value_strings(value: Any, out: list[str], _depth: int = 0) -> None:
    """String values (never dict keys) of a JSON payload."""
    if _depth > 12:
        return
    if isinstance(value, str):
        out.append(value)
    elif isinstance(value, dict):
        for v in value.values():
            _value_strings(v, out, _depth + 1)
    elif isinstance(value, list):
        for v in value:
            _value_strings(v, out, _depth + 1)


def _entry_tokens(entry: dict[str, Any]) -> set[str]:
    strings: list[str] = [str(entry.get("source_reference") or "")]
    _value_strings(entry.get("args"), strings)
    _value_strings(entry.get("payload"), strings)
    out: set[str] = set()
    for s_ in strings:
        out |= text_tokens(s_)
    return out


@dataclass
class RunExposure:
    """What non-public data an agent run has seen (its whole evidence ledger)."""

    read_non_public: bool
    forbidden_tokens: set[str]
    unverifiable: bool  # a non-public entry whose payload was not kept (fail closed)


async def run_exposure(run_id: str) -> RunExposure:
    rows = await ledger().list_for_run(run_id, include_payload=True)
    entries = {r["evidence_id"]: r for r in rows}
    public, private = [], []
    for r in rows:
        (public if entry_is_public(r, entries) else private).append(r)
    pub_tokens: set[str] = set()
    for r in public:
        pub_tokens |= _entry_tokens(r)
    forbidden: set[str] = set()
    for r in private:
        forbidden |= _entry_tokens(r)
    return RunExposure(bool(private), forbidden - pub_tokens, any(not r.get("payload_kept") for r in private))


def claim_texts(item: dict[str, Any]) -> list[str]:
    d = item.get("details") if isinstance(item.get("details"), dict) else {}
    return [str(item.get("statement") or "")] + [str(d.get(f) or "") for f in DEFECT_FREE_TEXT_FIELDS[1:]]


def claim_text_leaks(item: dict[str, Any], exposure: RunExposure) -> set[str]:
    """Tokens of the claim's free text that appear only in the run's non-public evidence."""
    out: set[str] = set()
    for t in claim_texts(item):
        out |= text_tokens(t) & exposure.forbidden_tokens
    return out


async def claim_environments(
    items: list[dict[str, Any]], *, run_id: str, skill: str | None, record_environment: str | None
) -> list[str | None]:
    """Per-finding environment for the findings extracted from one advisory record.

    The record's own environment is conservative (public only if ALL its evidence is
    public). A finding of a public-review skill is narrower: it is ``public`` when the
    evidence and records IT cites are all public (``claim_is_public``), so a public-only
    defect in a mixed audit (regime + paper ranking) is still escalation-eligible.

    Leak guard: a public finding from a run that read non-public evidence is downgraded
    to the run's environment when any of its free-text fields (statement, expected,
    observed, check, fix_area) names an id or ticker found only in that non-public
    evidence (``claim_text_leaks``), or when that evidence's payload was not kept (cannot
    be checked). Everything else keeps the record's environment."""
    from alt_agi.agent_tier.skill_outputs import spec_for  # noqa: PLC0415

    spec = spec_for(skill)
    if spec is None or spec.scope != "public" or not items:
        return [record_environment] * len(items)
    if record_environment == "public":
        envs: list[str | None] = ["public"] * len(items)
    else:
        closure = await evidence_closure([g for it in items for g in _ids(it.get("grounded_in"))])
        envs = [
            "public"
            if claim_is_public(_ids(it.get("grounded_in")), _claim_record_ids(it), closure, run_id)
            else record_environment
            for it in items
        ]
    if "public" not in envs:
        return envs
    exposure = await run_exposure(run_id)
    if not exposure.read_non_public:
        return envs
    scope = await load_run_scope(run_id)
    fallback = (
        (record_environment if record_environment != "public" else None)
        or (scope.environment if scope is not None else None)
        or default_environment()
    )
    return [
        fallback if env == "public" and (exposure.unverifiable or claim_text_leaks(it, exposure)) else env
        for env, it in zip(envs, items)
    ]


def scope_errors(body: dict[str, Any], scope: RunScope, entries: dict[str, dict[str, Any]]) -> list[str]:
    """The record must belong to the run that produced it (server-stamped by the MCP tools)."""
    from alt_agi.agent_tier.skill_outputs import is_expected_output, spec_for  # noqa: PLC0415

    errors: list[str] = []
    ctx = body.get("context") if isinstance(body.get("context"), dict) else {}
    typed = body.get("typed_output") if isinstance(body.get("typed_output"), dict) else {}
    tot = body.get("typed_output_type")
    spec = spec_for(scope.skill)
    if body.get("skill_name") != scope.skill:
        errors.append(f"skill_name {body.get('skill_name')!r} does not match the run's skill {scope.skill!r}")
    if spec is not None and not is_expected_output(scope.skill, tot, typed):
        allowed = [f"AdvisoryAnalysis/{k}" for k in spec.kinds] + list(spec.typed)
        got = f"{tot}/{typed.get('analysis_kind')}" if tot == "AdvisoryAnalysis" else tot
        errors.append(f"skill {scope.skill!r} may publish only {allowed}; got {got!r}")
    if scope.session_date:
        if ctx.get("session_date") != scope.session_date:
            errors.append(
                f"context.session_date {ctx.get('session_date')!r} does not match the run's "
                f"session_date {scope.session_date!r}"
            )
        if typed.get("session_date") not in (None, scope.session_date):
            errors.append(
                f"typed_output.session_date {typed.get('session_date')!r} does not match the run's "
                f"session_date {scope.session_date!r}"
            )
    if ctx.get("strategy_id") != scope.strategy_id:
        errors.append(f"strategy_id {ctx.get('strategy_id')!r} does not match the run's strategy {scope.strategy_id!r}")
    env = ctx.get("environment")
    cited = [e.get("evidence_id") for e in body.get("evidence") or [] if isinstance(e, dict)]
    cited = [c for c in cited if isinstance(c, str)]
    if env == "public":
        if spec is None or spec.scope != "public":
            errors.append(
                f"skill {scope.skill!r} analyses the {scope.environment!r} account; it cannot publish public records"
            )
        elif not all_public(cited, entries):
            errors.append(
                "environment 'public' requires every cited evidence entry to be public data "
                f"(PUBLIC_OBSERVATION records / market data); use the run's environment "
                f"{scope.environment!r}"
            )
    elif env != scope.environment:
        errors.append(f"environment {env!r} does not match the run's environment {scope.environment!r}")
    return errors


# ── numeric grounding ─────────────────────────────────────────────────────────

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

    def __ior__(self, other: "PayloadValues") -> "PayloadValues":
        self.exact |= other.exact
        self.embedded |= other.embedded
        return self


def payload_values(payload: Any) -> PayloadValues:
    exact: set[Decimal] = set()
    embedded: set[Decimal] = set()
    stack = [payload]
    while stack and len(exact) + len(embedded) < _MAX_VALUES:
        v = stack.pop()
        if isinstance(v, bool) or v is None:
            continue
        if isinstance(v, (int, float, Decimal)):
            try:
                d = Decimal(str(v))
                if d.is_finite():
                    exact.add(abs(d))
            except InvalidOperation:
                pass
        elif isinstance(v, str):
            if _FULL_NUM.fullmatch(v.strip()):
                try:
                    d = Decimal(v.strip())
                    if d.is_finite():
                        exact.add(abs(d))
                        continue
                except InvalidOperation:
                    pass
            for m in _ANY_NUM.findall(v):
                embedded.add(Decimal(m))
        elif isinstance(v, dict):
            stack.extend(v.values())
        elif isinstance(v, list):
            exact.add(Decimal(len(v)))
            stack.extend(v)
    return PayloadValues(exact, embedded)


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


def number_supported(
    n: TextNumber, values: set[Decimal] | PayloadValues, extra_exact: set[Decimal] | None = None
) -> bool:
    """True when ``n`` is a rounding of a supporting value (see the module docstring).

    Plain integers ≤ SMALL_COUNT_MAX (counts: "3 trades") need an exact integer-valued
    number or list length — not a rounding of an unrelated decimal or a digit inside an
    id/date. Durations (``n`` followed by a time unit) also match ``extra_exact`` (the
    run's args).
    """
    pv = values if isinstance(values, PayloadValues) else PayloadValues(set(values), set())
    if n.time_unit and extra_exact and n.value in extra_exact:
        return True
    if n.small_count:
        return (
            any(v == n.value for v in pv.exact | (extra_exact or set()) if v == v.to_integral_value())
            if n.time_unit
            else any(v == n.value for v in pv.exact if v == v.to_integral_value())
        )
    pool = pv.all()
    if n.scale == 1 and n.value in pool:
        return True
    for v in pool:
        for c in _candidates(n, v):
            try:
                if _q(c, n.places) == n.value:
                    return True
            except InvalidOperation:
                continue
    return False


def _input_list(entry: dict[str, Any]) -> list[dict[str, Any]]:
    raw = entry.get("inputs")
    if not raw and isinstance(entry.get("payload"), dict):
        raw = entry["payload"].get("inputs")
    return [i for i in raw or [] if isinstance(i, dict)]


def calc_tainted(entry: dict[str, Any], entries: dict[str, dict[str, Any]], _depth: int = 0) -> bool:
    """A calc whose result rests on anything agent-given: a ``given`` input, a flagged
    expression constant, or a reference to a tainted / unresolvable calc."""
    if entry.get("tool") != "calc":
        return False
    for i in _input_list(entry):
        if i.get("from") == "given":
            return True
        if i.get("from") == "ref":
            ref = entries.get(i.get("ref"))
            if ref is None:
                return True  # cannot show it is clean
            if ref.get("tool") == "calc" and (_depth >= 5 or calc_tainted(ref, entries, _depth + 1)):
                return True
    return False


def entry_values(entry: dict[str, Any], entries: dict[str, dict[str, Any]]) -> PayloadValues:
    """Numbers a cited ledger entry supports.

    calc: only its ``result`` and the recorded values of its ``ref`` inputs — never the
    expression's literals, ``given`` inputs or flag text; a tainted calc (see
    ``calc_tainted``) credits only its ref operands, not its result. Other tools: the
    whole payload, except values of ``given`` inputs.
    """
    payload = entry.get("payload")
    if entry.get("tool") == "calc":
        out = PayloadValues(set(), set())
        for i in _input_list(entry):
            if i.get("from") == "ref":
                ref = entries.get(i.get("ref"))
                if ref is not None and ref.get("tool") == "calc" and calc_tainted(ref, entries):
                    continue
                out |= payload_values(i.get("value"))
        if isinstance(payload, dict) and not calc_tainted(entry, entries):
            out |= payload_values(payload.get("result"))
        return out
    if isinstance(payload, dict) and any(i.get("from") == "given" for i in _input_list(entry)):
        payload = {k: v for k, v in payload.items() if k not in ("inputs", "given_inputs")}
        ref_vals = [i.get("value") for i in _input_list(entry) if i.get("from") == "ref"]
        return payload_values([payload, ref_vals])
    return payload_values(payload)


def _values_for(ids: list[str], entries: dict[str, dict[str, Any]]) -> tuple[PayloadValues, list[str]]:
    values = PayloadValues(set(), set())
    digest_only = []
    for i in ids:
        e = entries.get(i)
        if e is None:
            continue
        if not e.get("payload_kept"):
            digest_only.append(i)
            continue
        values |= entry_values(e, entries)
    return values, digest_only


def _unsupported(
    field: str, text: str, ids: list[str], entries: dict[str, dict[str, Any]], args_values: set[Decimal] | None = None
) -> list[str]:
    nums = text_numbers(text)
    if not nums:
        return []
    values, digest_only = _values_for(ids, entries)
    bad = [n.token for n in nums if not number_supported(n, values, args_values)]
    if not bad:
        return []
    hint = (
        (f" (cited digest-only evidence {digest_only} cannot be checked — cite a calc result or a smaller read)")
        if digest_only
        else ""
    )
    return [
        f"{field}: number(s) {bad} do not appear in the evidence it cites {ids}{hint} — every number "
        "must be copied from a cited tool result (use calc for derived values, and cite the source "
        "evidence alongside the calc id); small counts must equal a count in the evidence"
    ]


def number_errors(
    body: dict[str, Any], entries: dict[str, dict[str, Any]], args: dict[str, Any] | None = None
) -> list[str]:
    typed = body.get("typed_output") if isinstance(body.get("typed_output"), dict) else {}
    cited = [e.get("evidence_id") for e in body.get("evidence") or [] if isinstance(e, dict)]
    cited = [c for c in cited if isinstance(c, str)]
    args_values = payload_values(args).all() if args else None
    errors = _unsupported("summary", str(body.get("summary") or ""), cited, entries, args_values)
    if body.get("typed_output_type") == "AdvisoryAnalysis":
        for field in CLAIM_FIELDS:
            for i, item in enumerate(typed.get(field) or []):
                if isinstance(item, dict):
                    errors += _unsupported(
                        f"{field}[{i}].statement",
                        str(item.get("statement") or ""),
                        _ids(item.get("grounded_in")),
                        entries,
                        args_values,
                    )
        for i, item in enumerate(typed.get("defects") or []):
            if isinstance(item, dict):
                for key in DEFECT_TEXT_FIELDS:
                    errors += _unsupported(
                        f"defects[{i}].{key}",
                        str(item.get(key) or ""),
                        _ids(item.get("grounded_in")),
                        entries,
                        args_values,
                    )
        for i, item in enumerate(typed.get("checks") or []):
            if isinstance(item, dict) and item.get("outcome") != "not_checked":
                errors += _unsupported(
                    f"checks[{i}].note",
                    str(item.get("note") or ""),
                    _ids(item.get("grounded_in")),
                    entries,
                    args_values,
                )
    return errors


def audit_errors(typed: dict[str, Any], entries: dict[str, dict[str, Any]], run_id: str) -> list[str]:
    """PIPELINE_AUDIT honesty: a performed check (pass|defect) or a defect may judge a
    record only if this run read that record in full (get_intelligence / get_snapshot)
    and the item cites that read in ``grounded_in``. A zero-defect audit therefore
    proves which records it actually looked at."""
    errors: list[str] = []
    for field in ("checks", "defects"):
        for i, item in enumerate(typed.get(field) or []):
            if not isinstance(item, dict) or (field == "checks" and item.get("outcome") == "not_checked"):
                continue
            reads = {
                entries[g].get("source_reference")
                for g in _ids(item.get("grounded_in"))
                if g in entries and entries[g].get("run_id") == run_id and entries[g].get("tool") in RECORD_READ_TOOLS
            }
            unread = [r for r in _ids(item.get("record_ids")) if r not in reads]
            if unread:
                errors.append(
                    f"{field}[{i}]: records {unread} must be read in this run "
                    f"(get_intelligence / get_snapshot) and that read cited in grounded_in"
                )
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


def execution_number_errors(typed: dict[str, Any], entries: dict[str, dict[str, Any]], cited: list[str]) -> list[str]:
    """ExecutionAnalysis numbers must be the analytics of a cited get_execution_analytics read."""
    analytics = [
        entries[i]["payload"].get("analytics")
        for i in cited
        if i in entries
        and entries[i].get("tool") == "get_execution_analytics"
        and entries[i].get("payload_kept")
        and isinstance(entries[i].get("payload"), dict)
        and isinstance(entries[i]["payload"].get("analytics"), dict)
    ]
    if not analytics:
        return [
            "ExecutionAnalysis must cite the evidence id of a get_execution_analytics result "
            "(its numbers are copied from that output)"
        ]
    for a in analytics:
        mismatched = [
            f
            for f in EXECUTION_NUMERIC_FIELDS
            if typed.get(f) is not None and _norm_value(typed.get(f)) != _norm_value(a.get(f))
        ]
        if typed.get("orders") and _norm_value(typed.get("orders")) != _norm_value(a.get("orders")):
            mismatched.append("orders")
        if not mismatched:
            return []
    return [f"ExecutionAnalysis fields {mismatched} differ from the cited get_execution_analytics output"]


async def check_intelligence(body: dict[str, Any], run_id: str) -> list[str]:
    evidence = body.get("evidence") or []
    ev_ids = [e.get("evidence_id") for e in evidence if isinstance(e, dict)]
    typed = body.get("typed_output") if isinstance(body.get("typed_output"), dict) else {}
    tot = body.get("typed_output_type")
    errors: list[str] = []
    claim_refs: list[tuple[str, list[str]]] = []
    if tot == "AdvisoryAnalysis":
        for field in CLAIM_FIELDS:
            for i, item in enumerate(typed.get(field) or []):
                grounded = _ids((item or {}).get("grounded_in"))
                if not grounded:
                    errors.append(
                        f"{field}[{i}] has empty grounded_in — every claim must cite "
                        "evidence ids from this run's ledger"
                    )
                claim_refs.append((f"{field}[{i}].grounded_in", grounded))
        for i, item in enumerate(typed.get("defects") or []):
            grounded = _ids((item or {}).get("grounded_in"))
            if not grounded:
                errors.append(
                    f"defects[{i}] has empty grounded_in — every defect must cite evidence ids from this run's ledger"
                )
            claim_refs.append((f"defects[{i}].grounded_in", grounded))
        for i, item in enumerate(typed.get("checks") or []):
            grounded = _ids((item or {}).get("grounded_in"))
            if not grounded and (item or {}).get("outcome") != "not_checked":
                errors.append(
                    f"checks[{i}] (outcome {(item or {}).get('outcome')!r}) has empty grounded_in — "
                    "a performed check must cite the evidence it was decided on"
                )
            claim_refs.append((f"checks[{i}].grounded_in", grounded))
        for i, item in enumerate(typed.get("trade_explanations") or []):
            grounded = _ids((item or {}).get("grounded_in"))
            if not grounded:
                errors.append(
                    f"trade_explanations[{i}] has empty grounded_in — every explanation must cite "
                    "evidence ids from this run's ledger (the TRADE_OUTCOME read for entered trades)"
                )
            claim_refs.append((f"trade_explanations[{i}].grounded_in", grounded))
        if typed.get("analysis_kind") == "COPILOT_ANSWER":
            answer = typed.get("copilot_answer") if isinstance(typed.get("copilot_answer"), dict) else {}
            grounded = _ids(answer.get("grounded_in"))
            if not grounded:
                errors.append(
                    "copilot_answer.grounded_in is empty — the answer must cite evidence ids "
                    "from this run's ledger (at least the get_experiment_catalog read)"
                )
            claim_refs.append(("copilot_answer.grounded_in", grounded))
        errors += await _reviewed_errors(_ids(typed.get("reviewed_record_ids")))
    elif tot == "ExecutionAnalysis":
        claim_refs.append(("typed_output.evidence_ids", _ids(typed.get("evidence_ids"))))

    all_ids = [i for i in ev_ids if isinstance(i, str)] + [i for _, ids in claim_refs for i in ids]
    # The closure also loads the entries calc inputs reference (taint checks).
    entries = await evidence_closure(all_ids)
    if not ev_ids:
        errors.append("agent records must cite at least one evidence id from this run's ledger")
    errors += _id_errors("evidence", [i for i in ev_ids if isinstance(i, str)], entries, run_id)
    errors += _rendered_errors(evidence, entries, run_id)
    for field, ids in claim_refs:
        errors += _id_errors(field, ids, entries, run_id)
        stray = [i for i in ids if i in entries and i not in ev_ids]
        if stray:
            errors.append(f"{field}: {stray} are not in the record's evidence[]")
    own = {k: v for k, v in entries.items() if v.get("run_id") == run_id}
    if tot == "ExecutionAnalysis":
        errors += execution_number_errors(typed, own, [i for i in ev_ids if isinstance(i, str)])
    if tot == "AdvisoryAnalysis" and typed.get("analysis_kind") == "PIPELINE_AUDIT":
        errors += audit_errors(typed, own, run_id)
    scope = await load_run_scope(run_id)
    errors += number_errors(body, own, scope.args if scope is not None else None)
    if scope is not None:
        errors += scope_errors(body, scope, own)
    if tot == "AdvisoryAnalysis":
        from alt_agi.agent_tier.trade_explanations import explanation_errors  # noqa: PLC0415

        ctx = body.get("context") if isinstance(body.get("context"), dict) else {}
        errors += explanation_errors(
            body,
            own,
            session_date=scope.session_date if scope is not None else ctx.get("session_date"),
            environment=scope.environment if scope is not None else ctx.get("environment"),
            strategy_id=scope.strategy_id if scope is not None else ctx.get("strategy_id"),
            args_values=payload_values(scope.args).all() if scope is not None and scope.args else None,
        )
        if typed.get("analysis_kind") == "COPILOT_ANSWER":
            from alt_agi.agent_tier.copilot import copilot_answer_errors  # noqa: PLC0415

            errors += await copilot_answer_errors(
                typed, intelligence_id=body.get("intelligence_id"), run_id=run_id, scope=scope, entries=own
            )
    return errors


async def check_experiment(body: dict[str, Any], run_id: str) -> list[str]:
    errors: list[str] = []
    support = _ids(body.get("supporting_evidence"))
    if not support:
        errors.append("supporting_evidence must cite at least one evidence id from this run's ledger")
    refs = [("supporting_evidence", support)]
    # Thesis challenge: a devil's-advocate case from the SAME evidence, a pre-mortem,
    # the prior/published evidence, and pre-registered invalidation conditions.
    challenge = body.get("thesis_challenge") if isinstance(body.get("thesis_challenge"), dict) else None
    if not [c for c in body.get("invalidation_conditions") or [] if isinstance(c, str) and c.strip()]:
        errors.append("invalidation_conditions must state at least one observable refutation condition")
    if challenge is None:
        errors.append(
            "thesis_challenge (devils_advocate, challenge_evidence, pre_mortem, "
            "prior_evidence) is required before a hypothesis becomes an experiment"
        )
    else:
        for field in ("devils_advocate", "pre_mortem", "prior_evidence"):
            if not str(challenge.get(field) or "").strip():
                errors.append(f"thesis_challenge.{field} is empty")
        cited = _ids(challenge.get("challenge_evidence"))
        if not cited:
            errors.append("thesis_challenge.challenge_evidence must cite evidence ids")
        outside = [i for i in cited if i not in support]
        if outside:
            errors.append(
                f"thesis_challenge.challenge_evidence {outside} are not in supporting_evidence — "
                "the counter-case must be built from the same evidence as the hypothesis"
            )
        refs.append(("thesis_challenge.challenge_evidence", cited))
    evidence = body.get("evidence") or []
    ev_ids = [e.get("evidence_id") for e in evidence if isinstance(e, dict) and isinstance(e.get("evidence_id"), str)]
    entries = await ledger().get_many([i for _, ids in refs for i in ids] + ev_ids)
    for field, ids in refs:
        errors += _id_errors(field, ids, entries, run_id)
    errors += _id_errors("evidence", ev_ids, entries, run_id)
    errors += _rendered_errors(evidence, entries, run_id)
    return errors


async def check_experiment_result(body: dict[str, Any], run_id: str) -> list[str]:
    errors: list[str] = []
    ev_ids = _ids(body.get("evidence_ids"))
    if not ev_ids:
        errors.append(
            "evidence_ids must cite at least one evidence id (the evaluation output read "
            "via alt-agi tools) from this run's ledger"
        )
    ref_ids = [
        i.get("ref")
        for i in body.get("inputs") or []
        if isinstance(i, dict) and i.get("from") == "ref" and isinstance(i.get("ref"), str)
    ]
    entries = await ledger().get_many(ev_ids + ref_ids)
    errors += _id_errors("evidence_ids", ev_ids, entries, run_id)
    errors += _id_errors("inputs", ref_ids, entries, run_id)
    return errors


async def check_write(kind: str, body: dict[str, Any], run_id: str) -> list[str]:
    if kind == "intelligence":
        return await check_intelligence(body, run_id)
    if kind == "experiment":
        return await check_experiment(body, run_id)
    if kind == "experiment_result":
        return await check_experiment_result(body, run_id)
    raise ValueError(f"unknown write kind {kind!r}")


async def run_grounding_problems(run_id: str) -> list[str]:
    """Re-check every record a run produced against its ledger (run verification)."""
    db = get_duck()

    def _load():
        conn = db._db
        intel = conn.execute(
            "SELECT intelligence_id, evidence, typed_output, typed_output_type, skill_name, summary, "
            "session_date, strategy_id, environment FROM intelligence "
            "WHERE producer_run_id=?",
            [run_id],
        ).fetchall()
        exps = conn.execute(
            "SELECT experiment_id, spec FROM experiments WHERE json_extract_string(spec, '$.producer_run_id')=?",
            [run_id],
        ).fetchall()
        results = conn.execute(
            "SELECT result_id, result FROM experiment_results WHERE json_extract_string(result, '$.producer_run_id')=?",
            [run_id],
        ).fetchall()
        return intel, exps, results

    import json  # noqa: PLC0415

    def _j(v):
        return json.loads(v) if isinstance(v, str) else v

    intel, exps, results = await db.run_async(_load)
    problems: list[str] = []
    for iid, evidence, typed, tot, skill, summary, session_date, strategy_id, environment in intel:
        body = {
            "evidence": _j(evidence) or [],
            "typed_output": _j(typed),
            "typed_output_type": tot,
            "skill_name": skill,
            "summary": summary,
            "context": {"session_date": session_date, "strategy_id": strategy_id, "environment": environment},
        }
        problems += [f"{iid}: {e}" for e in await check_intelligence(body, run_id)]
    for eid, spec in exps:
        problems += [f"experiment:{eid}: {e}" for e in await check_experiment(_j(spec) or {}, run_id)]
    for rid, res in results:
        problems += [f"experiment_result:{rid}: {e}" for e in await check_experiment_result(_j(res) or {}, run_id)]
    return problems
