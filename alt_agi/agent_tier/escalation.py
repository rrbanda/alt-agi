"""Automatic escalation of agent findings to GitHub issues — no human in the loop.

A finding is **eligible** when all of these hold (``AgentFindingsRepo.escalation_candidates``):

* kind ``defect`` (a PIPELINE_AUDIT defect) with a severity in
  ``ALT_AGI_AGENT_AUTO_ESCALATE_SEVERITIES`` (default ``blocker,high``; empty disables);
* it came from a VERIFIED run — so every number in it passed the server-side grounding
  checks twice (at write time and again at run verification);
* no issue was filed for it yet (findings are unique per dedupe key, so a restated
  defect is the same finding and is never escalated twice).

Because severity is the agent's choice and a reworded statement is a new finding, a
grounded-but-wrong audit could otherwise file issues in bulk. Two hard caps bound that,
server-side (``select_escalations``), whatever the filer asks for:

* at most ``ALT_AGI_AGENT_MAX_ESCALATIONS_PER_DAY`` (default 3) issues per ET calendar day,
  counting issues already recorded today; candidates are taken blocker-first, then oldest;
* at most one escalation per (record_id, check) per ET day — a second defect on the same
  record and check (e.g. a reworded restatement) waits, even if today's cap has room.

alt-agi holds no GitHub credentials. The host-side ``scripts/file_agent_issues.py``
(``gh`` CLI, already authenticated on the host) reads ``GET /v1/agent/findings/escalations``,
creates each issue with the title/body/labels rendered here, and posts the result back
(``POST /v1/agent/findings/{id}/issue-filed``) as an ``ISSUE_FILER_PRINCIPALS`` principal.
It later syncs the issue's state (``/issue-state``): closed as *completed* confirms the
defect, *not planned* / *duplicate* rejects it — the automatic signals the value verdict
is built on.

Public defects from a run that also read non-public (account) data render NO agent
free text at all: the title is the affected records' skill names + public record ids,
the body only server-rendered public evidence and a link to the (authenticated) finding.
Such defects are also downgraded to the run's environment (never escalated) when their
text names an id / ticker seen only in non-public evidence (evidence.claim_environments).

The body is rendered from server-side data: the evidence ledger (tool, source, reference,
data/known times, payload sha256) and the run ledger. The defect's statement, expected,
observed and fix area are the agent's words — quoted, labelled as such, with @-mentions
neutralised — and their numbers were checked against the cited evidence by the server.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, UTC
from typing import Any

from alt_agi.contracts.core import SourceType
from alt_agi.agent_tier.evidence import (
    RECORD_READ_TOOLS,
    entry_is_public,
    evidence_closure,
    ledger,
    run_exposure,
)
from alt_agi.market_calendar import ET
from alt_agi.storage.agent_findings import normalize_statement
from alt_agi.storage.agent_runs import AgentRunRepo
from alt_agi.storage.duckdb_database import get_duck


def _as_dict(value: Any) -> dict[str, Any]:
    """``value`` if it is a dict, else a new empty dict."""
    return value if isinstance(value, dict) else {}


MARKER_PREFIX = "alt-agi-finding:"
LABEL = "agent-finding"
_TITLE_MAX = 120


def marker(finding_id: str) -> str:
    """Hidden marker in the issue body — the filer searches for it before creating."""
    return f"<!-- {MARKER_PREFIX} {finding_id} -->"


def et_day_bounds(now: datetime | None = None) -> tuple[date, datetime, datetime]:
    """Today's ET calendar date and its [start, end) instants in UTC."""
    now = now or datetime.now(UTC)
    day = now.astimezone(ET).date()
    start = datetime.combine(day, time.min, tzinfo=ET)
    end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=ET)
    return day, start.astimezone(UTC), end.astimezone(UTC)


def record_check_keys(finding: dict[str, Any]) -> set[tuple[str, str]]:
    """(record_id, normalized check) pairs a defect finding is about."""
    d = _as_dict(finding.get("details"))
    check = normalize_statement(str(d.get("check") or ""))
    return {(r, check) for r in d.get("record_ids") or [] if isinstance(r, str)}


def select_escalations(
    candidates: list[dict[str, Any]], filed_today: list[dict[str, Any]], *, max_per_day: int, limit: int
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Apply the hard caps to ``candidates`` (already ordered severity-first, then age).

    Returns the findings that may be filed now and counters: ``filed_today``,
    ``remaining_today`` (before this list), ``held_by_daily_cap``, ``held_by_record_cap``.
    """
    used: set[tuple[str, str]] = set()
    for f in filed_today:
        used |= record_check_keys(f)
    remaining = max(0, max_per_day - len(filed_today))
    out: list[dict[str, Any]] = []
    held_daily = held_record = 0
    for f in candidates:
        keys = record_check_keys(f)
        if keys & used:
            held_record += 1
            continue
        if len(out) >= remaining:
            held_daily += 1
            continue
        if len(out) >= limit:
            break
        used |= keys
        out.append(f)
    return out, {
        "filed_today": len(filed_today),
        "remaining_today": remaining,
        "held_by_daily_cap": held_daily,
        "held_by_record_cap": held_record,
    }


def neutralise(text: Any) -> str:
    """Make agent text inert in a (possibly PUBLIC) GitHub issue: @-mentions can't ping
    (zero-width space after "@") and "<!--" can't open an HTML comment — so the text can
    never spoof or hide the ``alt-agi-finding`` marker. Applied to every agent-supplied
    string rendered into a title or body (_quote, _cell, title_for)."""
    return str(text if text is not None else "").replace("@", "@\u200b").replace("<!--", "&lt;!--")


def _quote(text: Any, limit: int = 1500) -> str:
    """Agent text as a markdown blockquote; @-mentions and HTML comments neutralised."""
    t = neutralise(str(text or "").strip()[:limit])
    return "\n".join(f"> {line}" if line else ">" for line in t.splitlines()) or "> (empty)"


def _cell(text: Any, limit: int = 120) -> str:
    """Inline / table-cell text: neutralised, no pipes, newlines or backticks (which could
    close a code span)."""
    t = str(text if text is not None else "").replace("\n", " ").replace("`", "'")[:limit]
    return neutralise(t).replace("|", "\\|")


def labels_for(severity: str | None) -> list[str]:
    return [LABEL, f"severity:{severity or 'unknown'}"]


def title_for(finding: dict[str, Any]) -> str:
    d = _as_dict(finding.get("details"))
    sev = d.get("severity") or "unknown"
    head = f"[agent-finding][{sev}] {d.get('check') or finding.get('skill') or 'defect'}: "
    title = head + " ".join(str(finding.get("statement") or "").split())
    title = neutralise(title)
    return title if len(title) <= _TITLE_MAX else title[: _TITLE_MAX - 1] + "…"


async def _record_is_public(intelligence_id: str) -> bool:
    db = get_duck()
    row = await db.run_async(
        lambda: db._db.execute(
            "SELECT source_type FROM intelligence WHERE intelligence_id=?", [intelligence_id]
        ).fetchone()
    )
    if not row:
        return False
    return row[0] == SourceType.PUBLIC_OBSERVATION.value


async def _record_category(record_ids: list[str]) -> str:
    """Server-side category of the affected (public) records: their skill names."""
    if not record_ids:
        return "deterministic records"
    db = get_duck()
    marks = ",".join("?" for _ in record_ids)
    rows = await db.run_async(
        lambda: db._db.execute(
            f"SELECT DISTINCT skill_name FROM intelligence WHERE intelligence_id IN ({marks}) "
            "AND source_type='PUBLIC_OBSERVATION' ORDER BY skill_name",
            record_ids,
        ).fetchall()
    )
    names = [r[0] for r in rows if r[0]]
    return ", ".join(names) if names else "deterministic records"


async def render_issue(finding: dict[str, Any]) -> dict[str, Any]:
    """Title, body, labels and marker for one finding (server-side evidence)."""
    d = _as_dict(finding.get("details"))
    fid = finding["finding_id"]
    run_id = finding.get("run_id") or ""
    grounded = [g for g in finding.get("grounded_in") or [] if isinstance(g, str)]
    run = await AgentRunRepo(get_duck()).get(run_id) if run_id else None
    record_ids = [r for r in d.get("record_ids") or [] if isinstance(r, str)]
    intelligence_id = finding.get("intelligence_id")
    withheld: set[str] = set()
    if finding.get("environment") == "public":
        # A public defect goes to a possibly PUBLIC tracker: render only public evidence
        # and records (defence in depth — its environment already required that).
        entries = await evidence_closure(grounded)
        public_ids = {g for g in grounded if g in entries and entry_is_public(entries[g], entries)}
        public_reads = {
            entries[g].get("source_reference") for g in public_ids if entries[g].get("tool") in RECORD_READ_TOOLS
        }
        withheld = {g for g in grounded if g not in public_ids} | {r for r in record_ids if r not in public_reads}
        if intelligence_id and not await _record_is_public(intelligence_id):
            intelligence_id = None
        # A run that read ANY non-public evidence had paper/live data in context: none of
        # the agent's free text (statement, expected, observed, check, fix_area) is rendered.
        redact = not run_id or (await run_exposure(run_id)).read_non_public
    else:
        entries = await ledger().get_many(grounded)
        redact = False
    shown_records = [r for r in record_ids if r not in withheld]

    if redact:
        category = await _record_category(shown_records)
        sev = d.get("severity") or "unknown"
        title = f"[agent-finding][{sev}] {finding.get('skill') or 'agent'} defect in {category}"
        if shown_records:
            title += ": " + ", ".join(shown_records)
        title = neutralise(title)
        title = title if len(title) <= _TITLE_MAX else title[: _TITLE_MAX - 1] + "…"
        lines = [
            marker(fid),
            f"**Severity:** `{sev}` · **Category:** {_cell(category, 200)}",
            f"**Session:** {finding.get('session_date') or 'n/a'} · **Environment:** public"
            f" · **Skill:** {_cell(finding.get('skill') or 'n/a')}",
            "",
            "### Defect",
            "The agent's statement, expected / observed values, check and fix area are **not shown here**: "
            "the audit run that produced this finding also read non-public (account) data. The defect cites "
            "only the public evidence below. Full text (authenticated): "
            f"`GET /v1/agent/findings/{fid}`.",
        ]
    else:
        title = title_for(finding)
        lines = [
            marker(fid),
            f"**Severity:** `{d.get('severity') or 'unknown'}` · **Check:** {_cell(d.get('check'), 300)}",
            f"**Session:** {finding.get('session_date') or 'n/a'} · **Strategy:** "
            f"{finding.get('strategy_id') or 'n/a'} · **Environment:** {finding.get('environment') or 'n/a'}"
            f" · **Skill:** {finding.get('skill') or 'n/a'}",
            "",
            "### Defect (agent statement — numbers verified against the cited evidence by alt-agi)",
            _quote(finding.get("statement")),
            "",
            "**Expected**",
            _quote(d.get("expected")),
            "",
            "**Observed**",
            _quote(d.get("observed")),
        ]
        if d.get("fix_area"):
            lines += ["", "**Suggested fix area (agent)**", _quote(d.get("fix_area"), 300)]
    lines += ["", "### Affected records"]
    lines += [f"- `{_cell(r, 200)}` — `GET /v1/intelligence/{_cell(r, 200)}`" for r in shown_records] or [
        "- (none listed)"
    ]
    if any(r in withheld for r in record_ids):
        lines.append("- (non-public records withheld)")
    lines += [
        "",
        "### Evidence (rendered from alt-agi's evidence ledger)",
        "| evidence id | tool | source | reference | data as of | known at | payload sha256 |",
        "|---|---|---|---|---|---|---|",
    ]
    for g in grounded:
        if g in withheld:
            lines.append("| (withheld) | — | — | non-public evidence withheld | — | — | — |")
            continue
        e = entries.get(g)
        if e is None:
            lines.append(f"| `{_cell(g)}` | — | — | evidence purged or unknown | — | — | — |")
            continue
        lines.append(
            f"| `{_cell(g)}` | {_cell(e.get('tool'))} | {_cell(e.get('source'))} | "
            f"{_cell(e.get('source_reference'))} | {_cell(e.get('as_of'))} | {_cell(e.get('known_at'))} | "
            f"`{_cell(e.get('payload_sha256'), 16)}` |"
        )
    lines += [
        "",
        "### Provenance",
        f"- Finding: `{fid}` — `GET /v1/agent/findings/{fid}` (occurrences: {finding.get('occurrences') or 1})",
        f"- Agent run: `{run_id}` — `GET /v1/agent/runs/{run_id}` (verified: {bool(run and run.get('verified'))})",
        f"- Advisory record: `{intelligence_id}`"
        if intelligence_id
        else "- Advisory record: (non-public record withheld)",
        "",
        "---",
        "Filed automatically by alt-agi auto-escalation (advisory; off the order path). "
        "Closing this issue as **completed** confirms the defect in alt-agi's value report; "
        "closing as **not planned** or **duplicate** rejects it.",
    ]
    return {
        "finding_id": fid,
        "severity": d.get("severity"),
        "title": title,
        "redacted": redact,
        "body": "\n".join(lines),
        "labels": labels_for(d.get("severity")),
        "marker": marker(fid),
        "environment": finding.get("environment"),
        "run_id": run_id,
        "record_ids": shown_records,
    }
