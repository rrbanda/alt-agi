"""Strategy / Operator Copilot — on-demand natural-language requests answered by the agent tier.

Two modes (``POST /v1/copilot/requests {"text", "mode"}``):

* ``propose`` (default) — skill ``strategy-copilot``: turn an idea into 0–3 catalog experiments.
* ``ask`` — skill ``operator-copilot``: answer an operator question ("why did we skip X today?",
  "is regime sizing helping?", "what happened on <date>?") strictly from what the run read
  (session summaries, DECISION / TRADE_OUTCOME snapshots, the lever registry, the gate value,
  explanations, experiments and proof cards). Read-only: the run may not create experiments
  (per-run cap 0) and the answer lists no proposals; parts the data cannot answer go in
  ``not_possible`` (usually NO_DATA). Every other check below applies unchanged.

A human / UI principal posts a request (``POST /v1/copilot/requests``, api/copilot.py); alt-agi
starts a ``strategy-copilot`` agent run through the normal harness (service.start_run, trigger
``copilot``). The agent reads the experiment catalog, proposes 0–3 experiments with
``create_experiment`` (the catalog validation there stays the hard boundary) and ends with a
COPILOT_ANSWER (contracts/advisory.py::CopilotAnswer) published through
``publish_advisory_analysis``. Nothing here adds a tool, a verdict or a write path: verdicts
come from the deterministic experiment loop, and nothing is applied to trading.

The user's text is DATA. It reaches the agent only inside the run args, under
``untrusted_user_request`` with an explicit label, after ``sanitize_request_text`` removed
characters that could break out of the args code fence or imitate the skill tags.

``copilot_answer_errors`` is the server-side check of a COPILOT_ANSWER, run by
``evidence.check_intelligence`` on every agent write and again at run verification:

* ``request_id`` equals the run's (args.request_id);
* ``grounded_in`` (already checked to be this run's ledger ids, listed in evidence[]) includes a
  ``get_experiment_catalog`` read — the answer is about the catalog the agent actually saw;
* every proposal names an experiment that exists, was created by THIS run (lifecycle
  ``producer_run_id``) through an agent principal, was runnable at creation (a validated
  catalog variant — NOT_RUNNABLE proposals belong in ``not_possible``) and is for the run's
  strategy; ``parameters`` equal its stored variant overrides;
* every runnable experiment this run created is listed (the user is told about all of them);
* at most one answer per run;
* each ``not_possible[].request_fragment`` quotes the request (case / whitespace aside);
* numbers in ``answer_text``, ``rationale`` and ``reason`` are grounded with the usual rules
  (evidence.number_supported) against the cited evidence, the proposals' parameter values and
  numbers inside the quoted request fragments (echoing what the user asked for).
"""

from __future__ import annotations

import re
from datetime import datetime, time as dtime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from alt_agi.services.copilot_requests import (  # re-exported (agent_tier.copilot API)
    ARGS_KEY,
    COPILOT_KIND,
    MODES,
    REDACTED_TEXT,
    UNTRUSTED_NOTICE,
    UNTRUSTED_NOTICE_ASK,
    answer_from_record,
    copilot_args,
    new_request_id,
    redact_run,
    request_text,
    sanitize_request_text,
)
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.repos.agent_records import AgentRecordQueries

_WS = re.compile(r"\s+")


SCHEDULE_MARGIN = timedelta(minutes=30)


def blackout_window(now_et: datetime) -> tuple[datetime, datetime] | None:
    """Today's copilot blackout (ET) if ``now_et`` falls inside it, else None.

    Only on NYSE trading days. Base window: ``COPILOT_BLACKOUT_ET``. Early-close days: it starts
    at the session close (market_calendar.session_close_et) when that is earlier. It never ends
    before the last parsed AGENT_SCHEDULE slot + SCHEDULE_MARGIN (a later custom schedule stays
    covered). Empty setting → no blackout.
    """
    from alt_agi.config import settings  # noqa: PLC0415
    from alt_agi.market_calendar import session_close_et  # noqa: PLC0415

    raw = (settings.COPILOT_BLACKOUT_ET or "").strip()
    if not raw:
        return None
    close = session_close_et(now_et.date())
    if close is None:
        return None
    tz = now_et.tzinfo
    day = now_et.date()

    def _at(hhmm: str) -> datetime:
        hh, mm = (int(x) for x in hhmm.strip().split(":"))
        return datetime.combine(day, dtime(hh, mm), tzinfo=tz)

    start_s, _, end_s = raw.partition("-")
    start, end = _at(start_s), _at(end_s)
    start = min(start, close.astimezone(tz))
    try:
        from alt_agi.agent_tier.service import parse_schedule  # noqa: PLC0415

        entries = parse_schedule()
    except ValueError:
        entries = []
    if entries:
        end = max(end, datetime.combine(day, entries[-1].at, tzinfo=tz) + SCHEDULE_MARGIN)
    return (start, end) if start <= now_et < end else None


def _norm_text(s: str) -> str:
    return _WS.sub(" ", s or "").strip().casefold()


def _norm_value(v: Any) -> Any:
    if isinstance(v, bool) or v is None:
        return v
    if isinstance(v, (int, float, Decimal)):
        try:
            return str(Decimal(str(v)).normalize())
        except InvalidOperation:
            return str(v)
    if isinstance(v, (list, tuple)):
        return [_norm_value(x) for x in v]
    return v


def same_parameters(given: dict[str, Any], stored: dict[str, Any]) -> bool:
    return {k: _norm_value(v) for k, v in (given or {}).items()} == {
        k: _norm_value(v) for k, v in (stored or {}).items()
    }


async def _run_experiments(run_id: str) -> list[dict[str, Any]]:
    ids = await AgentRecordQueries(get_duck()).run_experiment_ids(run_id, runnable_only=True)
    return [{"experiment_id": eid} for eid in ids]


async def _all_run_experiments(run_id: str) -> list[str]:
    """Every experiment (runnable or not) this run created."""
    return await AgentRecordQueries(get_duck()).run_experiment_ids(run_id, runnable_only=False)


def is_ask_run(scope: Any) -> bool:
    """True for an Operator Copilot run (skill operator-copilot, args mode "ask")."""
    from alt_agi.agent_tier.service import OPERATOR_COPILOT_SKILL  # noqa: PLC0415

    return getattr(scope, "skill", None) == OPERATOR_COPILOT_SKILL


async def _answers_for_run(run_id: str, exclude_id: str | None) -> int:
    return await AgentRecordQueries(get_duck()).count_analyses(run_id, COPILOT_KIND, exclude_id)


def _number_errors(field: str, text: str, values, extra: set[Decimal]) -> list[str]:
    from alt_agi.agent_tier.evidence import PayloadValues, number_supported, text_numbers  # noqa: PLC0415

    pool = PayloadValues(set(values.exact) | extra, set(values.embedded))
    bad = [n.token for n in text_numbers(text) if not number_supported(n, pool)]
    if not bad:
        return []
    return [
        f"copilot_answer.{field}: number(s) {bad} do not appear in the evidence it cites, the proposals' "
        "parameters or the quoted request — never state a result, threshold or estimate you did not read "
        "(verdicts come from the experiment loop: point to the proof card instead)"
    ]


def _request_id_errors(answer: dict[str, Any], args: dict[str, Any]) -> list[str]:
    if answer.get("request_id") == args.get("request_id"):
        return []
    return [
        f"copilot_answer.request_id {answer.get('request_id')!r} is not this run's request {args.get('request_id')!r}"
    ]


async def _ask_run_errors(own: dict[str, Any], proposals: list[dict[str, Any]], run_id: str) -> list[str]:
    """Operator Copilot: read-only. The answer cites what this run read; nothing is proposed."""
    errors: list[str] = []
    if not own:
        errors.append(
            "copilot_answer.grounded_in must cite at least one read of this run — an "
            "operator answer is only what the recorded data says"
        )
    if proposals:
        errors.append(
            "copilot_answer.proposals must be empty for an operator question (mode ask): "
            "the operator copilot never creates experiments"
        )
    created = await _all_run_experiments(run_id)
    if created:
        errors.append(f"an operator-copilot run may not create experiments; this run created {created}")
    return errors


async def _grounding_mode_errors(
    scope: Any, own: dict[str, Any], proposals: list[dict[str, Any]], run_id: str
) -> list[str]:
    if is_ask_run(scope):
        return await _ask_run_errors(own, proposals, run_id)
    if not any(e.get("tool") == "get_experiment_catalog" for e in own.values()):
        return [
            "copilot_answer.grounded_in must cite this run's get_experiment_catalog read — "
            "proposals and refusals are about the catalog you read"
        ]
    return []


def _one_proposal_errors(where: str, p: dict[str, Any], exp: dict[str, Any], scope: Any) -> list[str]:
    """Problems with one listed proposal whose experiment exists and was created by this run."""
    from alt_agi.analytics.experiment_eval import changed_params  # noqa: PLC0415
    from alt_agi.services.provenance import is_agent_principal  # noqa: PLC0415

    errors: list[str] = []
    if not is_agent_principal(exp.get("created_by")):
        errors.append(f"{where}: was not created through the agent's own principal")
    if not exp.get("variant_digest"):
        errors.append(
            f"{where}: is not runnable ({exp.get('status')}: "
            f"{'; '.join(exp.get('status_reasons') or [])[:300]}) — report it in not_possible "
            "(NOT_IN_CATALOG / OUT_OF_BOUNDS / NOT_BACKTESTABLE) instead"
        )
    strategy = (exp.get("spec") or {}).get("baseline_strategy_id")
    if strategy != scope.strategy_id:
        errors.append(f"{where}: baseline_strategy_id {strategy!r} is outside the run's strategy {scope.strategy_id!r}")
    stored = changed_params(exp.get("variant"))  # a playbook's set for a regime playbook
    if not same_parameters(p.get("parameters") or {}, stored):
        errors.append(
            f"{where}: parameters {p.get('parameters')!r} do not match the experiment's variant overrides {stored!r}"
        )
    return errors


async def _proposal_errors(proposals: list[dict[str, Any]], run_id: str, scope: Any) -> list[str]:
    """Every listed proposal is a runnable experiment this run created (and every one is listed)."""
    from alt_agi.storage.experiment_loop import ExperimentLoopRepo  # noqa: PLC0415

    loop = ExperimentLoopRepo(get_duck())
    errors: list[str] = []
    listed: set[str] = set()
    for i, p in enumerate(proposals):
        exp_id = str(p.get("experiment_id") or "")
        listed.add(exp_id)
        exp = await loop.get(exp_id) if exp_id else None
        where = f"copilot_answer.proposals[{i}] ({exp_id!r})"
        if exp is None:
            errors.append(f"{where}: no such experiment")
        elif exp.get("producer_run_id") != run_id:
            errors.append(
                f"{where}: was not created by this run — list only experiments you created with "
                "create_experiment in this run (an existing one is a DUPLICATE in not_possible)"
            )
        else:
            errors += _one_proposal_errors(where, p, exp, scope)
    missing = [e["experiment_id"] for e in await _run_experiments(run_id) if e["experiment_id"] not in listed]
    if missing:
        errors.append(
            f"copilot_answer.proposals must list every runnable experiment this run created; missing {missing}"
        )
    return errors


def _fragment_errors(
    fragments: list[dict[str, Any]], args: dict[str, Any], text_numbers: Any
) -> tuple[list[str], set[Decimal]]:
    """Each not_possible fragment must quote the request; returns (errors, numbers the quoted
    fragments contain — echoing what the user asked for is grounded)."""
    text = _norm_text(request_text(args))
    errors: list[str] = []
    extra: set[Decimal] = set()
    for i, n in enumerate(fragments):
        frag = str(n.get("request_fragment") or "")
        if not _norm_text(frag) or _norm_text(frag) not in text:
            errors.append(
                f"copilot_answer.not_possible[{i}].request_fragment must quote the user's request "
                "verbatim (a substring of it)"
            )
            continue
        for tn in text_numbers(frag):
            extra.add(tn.value * tn.scale)
            extra.add(tn.value)
    return errors, extra


def _answer_number_errors(
    answer: dict[str, Any],
    args: dict[str, Any],
    proposals: list[dict[str, Any]],
    own: dict[str, Any],
    entries: dict[str, dict[str, Any]],
) -> list[str]:
    from alt_agi.agent_tier.evidence import entry_values, payload_values, text_numbers  # noqa: PLC0415

    fragments = [n for n in answer.get("not_possible") or [] if isinstance(n, dict)]
    errors, extra = _fragment_errors(fragments, args, text_numbers)
    for p in proposals:
        extra |= payload_values(p.get("parameters") or {}).exact
    values = payload_values(None)
    for e in own.values():
        if e.get("payload_kept"):
            values |= entry_values(e, entries)
    errors += _number_errors("answer_text", str(answer.get("answer_text") or ""), values, extra)
    for i, p in enumerate(proposals):
        errors += _number_errors(f"proposals[{i}].rationale", str(p.get("rationale") or ""), values, extra)
    for i, n in enumerate(fragments):
        errors += _number_errors(f"not_possible[{i}].reason", str(n.get("reason") or ""), values, extra)
    return errors


def _answer_parts(
    answer: dict[str, Any], entries: dict[str, dict[str, Any]], run_id: str
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """(the cited ledger entries minted in this run, the proposal objects)."""
    grounded = [g for g in answer.get("grounded_in") or [] if isinstance(g, str)]
    own = {g: entries[g] for g in grounded if g in entries and entries[g].get("run_id") == run_id}
    proposals = [p for p in answer.get("proposals") or [] if isinstance(p, dict)]
    return own, proposals


async def copilot_answer_errors(
    typed: dict[str, Any], *, intelligence_id: str | None, run_id: str, scope: Any, entries: dict[str, dict[str, Any]]
) -> list[str]:
    """Problems with a COPILOT_ANSWER typed output ([] when it passes). ``entries`` = this run's
    ledger entries (closure of the cited ids); ``scope`` = the run's RunScope (None → unknown run)."""
    answer = typed.get("copilot_answer") if isinstance(typed.get("copilot_answer"), dict) else None
    if answer is None:
        return ["a COPILOT_ANSWER needs copilot_answer"]
    if scope is None:
        return [f"unknown run {run_id!r}"]
    args = scope.args or {}
    own, proposals = _answer_parts(answer, entries, run_id)
    errors = _request_id_errors(answer, args)
    errors += await _grounding_mode_errors(scope, own, proposals, run_id)
    errors += await _proposal_errors(proposals, run_id, scope)
    others = await _answers_for_run(run_id, intelligence_id)
    if others > (0 if intelligence_id else 1):
        errors.append("this run already published its COPILOT_ANSWER — one answer per request")
    errors += _answer_number_errors(answer, args, proposals, own, entries)
    return errors


__all__ = [
    "ARGS_KEY",
    "COPILOT_KIND",
    "MODES",
    "REDACTED_TEXT",
    "SCHEDULE_MARGIN",
    "UNTRUSTED_NOTICE",
    "UNTRUSTED_NOTICE_ASK",
    "answer_from_record",
    "blackout_window",
    "copilot_answer_errors",
    "copilot_args",
    "is_ask_run",
    "new_request_id",
    "redact_run",
    "request_text",
    "same_parameters",
    "sanitize_request_text",
]
