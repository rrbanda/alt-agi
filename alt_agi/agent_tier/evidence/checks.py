"""Write checks: every agent-principal write (intelligence, experiment, experiment result)
is re-checked against the run's evidence ledger (``check_write``), and run verification
re-checks every record a run produced (``run_grounding_problems``)."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from alt_agi.contracts.advisory import AUDIT_KINDS
from alt_agi.agent_tier.evidence.entries import (
    RECORD_READ_TOOLS,
    Entries,
    as_dict,
    evidence_closure,
    ids,
    ledger,
    own_entries,
)
from alt_agi.agent_tier.evidence.grounding import CLAIM_FIELDS, execution_number_errors, number_errors, payload_values
from alt_agi.agent_tier.evidence.office import office_kind_errors
from alt_agi.agent_tier.evidence.run_scope import RunScope, load_run_scope, scope_errors
from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.repos.agent_records import AgentRecordQueries

ClaimRefs = list[tuple[str, list[str]]]


# ── citation checks ──────────────────────────────────────────────────────────


def _id_errors(field: str, cited: list[str], entries: Entries, run_id: str) -> list[str]:
    errors = []
    for eid in cited:
        entry = entries.get(eid)
        if entry is None:
            errors.append(
                f"{field}: unknown evidence id {eid!r} — cite only ids returned by alt-agi read tools during this run"
            )
        elif entry["run_id"] != run_id:
            errors.append(f"{field}: evidence id {eid!r} was recorded by another agent run")
    return errors


def _matches_ledger(ev: dict[str, Any], entry: dict[str, Any]) -> bool:
    return (
        ev.get("source") == entry["source"]
        and ev.get("source_reference") == entry["source_reference"]
        and ev.get("content_digest") == f"sha256:{entry['payload_sha256']}"
    )


def _rendered_errors(evidence: list, entries: Entries, run_id: str) -> list[str]:
    """Each evidence entry must be exactly the server rendering of a ledger entry."""
    errors: list[str] = []
    for i, ev in enumerate(evidence):
        if not isinstance(ev, dict):
            errors.append(f"evidence[{i}] is not an object")
            continue
        eid: Any = ev.get("evidence_id")
        entry = entries.get(eid)
        if entry is None or entry["run_id"] != run_id:
            continue  # reported by _id_errors
        if not _matches_ledger(ev, entry):
            errors.append(
                f"evidence[{i}] ({eid}) does not match the ledger entry: evidence is "
                "rendered by the server from the run's evidence ledger, not written by the agent"
            )
    return errors


async def _reviewed_errors(record_ids: list[str]) -> list[str]:
    if not record_ids:
        return []
    found = await ledger().existing_record_ids(record_ids)
    missing = [i for i in record_ids if i not in found]
    return [f"reviewed_record_ids: {missing} exist in neither intelligence nor snapshots"] if missing else []


# ── claim grounding (every claim cites this run's evidence) ──────────────────


def _empty_claim(field: str, i: int, _item: Any) -> str | None:
    return f"{field}[{i}] has empty grounded_in — every claim must cite evidence ids from this run's ledger"


def _empty_defect(_field: str, i: int, _item: Any) -> str | None:
    return f"defects[{i}] has empty grounded_in — every defect must cite evidence ids from this run's ledger"


def _empty_check(_field: str, i: int, item: Any) -> str | None:
    if (item or {}).get("outcome") == "not_checked":
        return None
    return (
        f"checks[{i}] (outcome {(item or {}).get('outcome')!r}) has empty grounded_in — "
        "a performed check must cite the evidence it was decided on"
    )


def _empty_explanation(_field: str, i: int, _item: Any) -> str | None:
    return (
        f"trade_explanations[{i}] has empty grounded_in — every explanation must cite "
        "evidence ids from this run's ledger (the TRADE_OUTCOME read for entered trades)"
    )


_GROUNDED_LISTS: tuple[tuple[str, Callable[[str, int, Any], str | None]], ...] = (
    *((f, _empty_claim) for f in CLAIM_FIELDS),
    ("defects", _empty_defect),
    ("checks", _empty_check),
    ("trade_explanations", _empty_explanation),
)


def _list_grounding(typed: dict[str, Any], errors: list[str], refs: ClaimRefs) -> None:
    for field, empty_message in _GROUNDED_LISTS:
        for i, item in enumerate(typed.get(field) or []):
            grounded = ids((item or {}).get("grounded_in"))
            message = None if grounded else empty_message(field, i, item)
            if message is not None:
                errors.append(message)
            refs.append((f"{field}[{i}].grounded_in", grounded))


def _profile_grounding(typed: dict[str, Any], errors: list[str], refs: ClaimRefs) -> None:
    if typed.get("analysis_kind") != "PROFILE_ANSWER":
        return
    grounded = ids(as_dict(typed.get("profile_answer")).get("grounded_in"))
    if not grounded:
        errors.append("profile_answer.grounded_in is empty — the answer must cite evidence ids from this run's ledger")
    refs.append(("profile_answer.grounded_in", grounded))


def _proposal_grounding(typed: dict[str, Any], errors: list[str], refs: ClaimRefs) -> None:
    if typed.get("analysis_kind") != "PRODUCT_PROPOSAL":
        return
    grounded = ids(as_dict(typed.get("product_proposal")).get("grounded_in"))
    if not grounded:
        errors.append(
            "product_proposal.grounded_in is empty — the proposal must cite this run's get_product_signals read"
        )
    refs.append(("product_proposal.grounded_in", grounded))


def _copilot_grounding(typed: dict[str, Any], errors: list[str], refs: ClaimRefs) -> None:
    if typed.get("analysis_kind") != "COPILOT_ANSWER":
        return
    grounded = ids(as_dict(typed.get("copilot_answer")).get("grounded_in"))
    if not grounded:
        errors.append(
            "copilot_answer.grounded_in is empty — the answer must cite evidence ids "
            "from this run's ledger (at least the get_experiment_catalog read)"
        )
    refs.append(("copilot_answer.grounded_in", grounded))


async def _claim_grounding(tot: Any, typed: dict[str, Any]) -> tuple[list[str], ClaimRefs]:
    """Empty-grounding errors and the (field, cited ids) of every claim of the record."""
    errors: list[str] = []
    refs: ClaimRefs = []
    if tot == "AdvisoryAnalysis":
        _list_grounding(typed, errors, refs)
        _copilot_grounding(typed, errors, refs)
        _profile_grounding(typed, errors, refs)
        _proposal_grounding(typed, errors, refs)
        errors += await _reviewed_errors(ids(typed.get("reviewed_record_ids")))
    elif tot == "ExecutionAnalysis":
        refs.append(("typed_output.evidence_ids", ids(typed.get("evidence_ids"))))
    return errors, refs


def _citation_errors(evidence: list, ev_ids: list[Any], refs: ClaimRefs, entries: Entries, run_id: str) -> list[str]:
    str_ids = [i for i in ev_ids if isinstance(i, str)]
    errors: list[str] = []
    if not ev_ids:
        errors.append("agent records must cite at least one evidence id from this run's ledger")
    errors += _id_errors("evidence", str_ids, entries, run_id)
    errors += _rendered_errors(evidence, entries, run_id)
    for field, cited in refs:
        errors += _id_errors(field, cited, entries, run_id)
        stray = [i for i in cited if i in entries and i not in ev_ids]
        if stray:
            errors.append(f"{field}: {stray} are not in the record's evidence[]")
    return errors


# ── content checks ───────────────────────────────────────────────────────────


def audit_errors(typed: dict[str, Any], entries: Entries, run_id: str) -> list[str]:
    """PIPELINE_AUDIT honesty: a performed check (pass|defect) or a defect may judge a
    record only if this run read that record in full (get_intelligence / get_snapshot)
    and the item cites that read in ``grounded_in``. A zero-defect audit therefore
    proves which records it actually looked at."""
    errors: list[str] = []
    for field in ("checks", "defects"):
        for i, item in enumerate(typed.get(field) or []):
            if not isinstance(item, dict) or (field == "checks" and item.get("outcome") == "not_checked"):
                continue
            reads = _record_reads(item, entries, run_id)
            unread = [r for r in ids(item.get("record_ids")) if r not in reads]
            if unread:
                errors.append(
                    f"{field}[{i}]: records {unread} must be read in this run "
                    f"(get_intelligence / get_snapshot) and that read cited in grounded_in"
                )
    return errors


def _record_reads(item: dict[str, Any], entries: Entries, run_id: str) -> set[Any]:
    """Source references of the full-record reads of ``run_id`` the item cites."""
    return {
        entries[g].get("source_reference")
        for g in ids(item.get("grounded_in"))
        if g in entries and entries[g].get("run_id") == run_id and entries[g].get("tool") in RECORD_READ_TOOLS
    }


def _typed_errors(tot: Any, typed: dict[str, Any], own: Entries, cited: list[str], run_id: str) -> list[str]:
    if tot == "ExecutionAnalysis":
        return execution_number_errors(typed, own, cited)
    if tot == "AdvisoryAnalysis" and typed.get("analysis_kind") in {k.value for k in AUDIT_KINDS}:
        return audit_errors(typed, own, run_id)
    return []


def _scope_value(scope: RunScope | None, attr: str, ctx: dict[str, Any]) -> Any:
    return getattr(scope, attr) if scope is not None else ctx.get(attr)


async def _advisory_errors(
    body: dict[str, Any], typed: dict[str, Any], own: Entries, scope: RunScope | None, run_id: str
) -> list[str]:
    from alt_agi.agent_tier.advice_phrasing import advice_errors  # noqa: PLC0415
    from alt_agi.agent_tier.trade_explanations import explanation_errors  # noqa: PLC0415

    ctx = as_dict(body.get("context"))
    errors = explanation_errors(
        body,
        own,
        session_date=_scope_value(scope, "session_date", ctx),
        environment=_scope_value(scope, "environment", ctx),
        strategy_id=_scope_value(scope, "strategy_id", ctx),
        args_values=payload_values(scope.args).all() if scope is not None and scope.args else None,
    )
    known = " ".join(json.dumps(e.get("payload"), ensure_ascii=False, default=str) for e in own.values())
    errors += advice_errors(typed, body.get("summary"), known)
    errors += await office_kind_errors(body, own, run_id, _scope_value(scope, "session_date", ctx))
    if typed.get("analysis_kind") == "COPILOT_ANSWER":
        from alt_agi.agent_tier.copilot import copilot_answer_errors  # noqa: PLC0415

        errors += await copilot_answer_errors(
            typed, intelligence_id=body.get("intelligence_id"), run_id=run_id, scope=scope, entries=own
        )
    return errors


async def check_intelligence(body: dict[str, Any], run_id: str) -> list[str]:
    evidence = body.get("evidence") or []
    ev_ids = [e.get("evidence_id") for e in evidence if isinstance(e, dict)]
    str_ids = [i for i in ev_ids if isinstance(i, str)]
    typed = as_dict(body.get("typed_output"))
    tot = body.get("typed_output_type")
    errors, refs = await _claim_grounding(tot, typed)
    # The closure also loads the entries calc inputs reference (taint checks).
    entries = await evidence_closure(str_ids + [i for _, cited in refs for i in cited])
    errors += _citation_errors(evidence, ev_ids, refs, entries, run_id)
    own = own_entries(entries, run_id)
    errors += _typed_errors(tot, typed, own, str_ids, run_id)
    scope = await load_run_scope(run_id)
    errors += number_errors(body, own, scope.args if scope is not None else None)
    if scope is not None:
        errors += scope_errors(body, scope, own)
    if tot == "AdvisoryAnalysis":
        errors += await _advisory_errors(body, typed, own, scope, run_id)
    return errors


# ── experiments ──────────────────────────────────────────────────────────────


def _thesis_errors(challenge: dict[str, Any], support: list[str]) -> tuple[list[str], list[str]]:
    """Errors of a thesis challenge and the ids its counter-case cites."""
    errors = [
        f"thesis_challenge.{field} is empty"
        for field in ("devils_advocate", "pre_mortem", "prior_evidence")
        if not str(challenge.get(field) or "").strip()
    ]
    cited = ids(challenge.get("challenge_evidence"))
    if not cited:
        errors.append("thesis_challenge.challenge_evidence must cite evidence ids")
    outside = [i for i in cited if i not in support]
    if outside:
        errors.append(
            f"thesis_challenge.challenge_evidence {outside} are not in supporting_evidence — "
            "the counter-case must be built from the same evidence as the hypothesis"
        )
    return errors, cited


def _challenge_errors(body: dict[str, Any], support: list[str], refs: ClaimRefs) -> list[str]:
    # Thesis challenge: a devil's-advocate case from the SAME evidence, a pre-mortem,
    # the prior/published evidence, and pre-registered invalidation conditions.
    errors: list[str] = []
    challenge = body.get("thesis_challenge") if isinstance(body.get("thesis_challenge"), dict) else None
    if not [c for c in body.get("invalidation_conditions") or [] if isinstance(c, str) and c.strip()]:
        errors.append("invalidation_conditions must state at least one observable refutation condition")
    if challenge is None:
        errors.append(
            "thesis_challenge (devils_advocate, challenge_evidence, pre_mortem, "
            "prior_evidence) is required before a hypothesis becomes an experiment"
        )
        return errors
    thesis, cited = _thesis_errors(challenge, support)
    refs.append(("thesis_challenge.challenge_evidence", cited))
    return errors + thesis


async def check_experiment(body: dict[str, Any], run_id: str) -> list[str]:
    errors: list[str] = []
    support = ids(body.get("supporting_evidence"))
    if not support:
        errors.append("supporting_evidence must cite at least one evidence id from this run's ledger")
    refs: ClaimRefs = [("supporting_evidence", support)]
    errors += _challenge_errors(body, support, refs)
    evidence = body.get("evidence") or []
    ev_ids: list[str] = [
        e["evidence_id"] for e in evidence if isinstance(e, dict) and isinstance(e.get("evidence_id"), str)
    ]
    entries = await ledger().get_many([i for _, cited in refs for i in cited] + ev_ids)
    for field, cited in refs:
        errors += _id_errors(field, cited, entries, run_id)
    errors += _id_errors("evidence", ev_ids, entries, run_id)
    errors += _rendered_errors(evidence, entries, run_id)
    return errors


async def check_experiment_result(body: dict[str, Any], run_id: str) -> list[str]:
    errors: list[str] = []
    ev_ids = ids(body.get("evidence_ids"))
    if not ev_ids:
        errors.append(
            "evidence_ids must cite at least one evidence id (the evaluation output read "
            "via alt-agi tools) from this run's ledger"
        )
    ref_ids: list[str] = [
        i["ref"]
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


# ── run verification ─────────────────────────────────────────────────────────


def _j(v: Any) -> Any:
    return json.loads(v) if isinstance(v, str) else v


async def run_grounding_problems(run_id: str) -> list[str]:
    """Re-check every record a run produced against its ledger (run verification)."""
    intel, exps, results = await AgentRecordQueries(get_duck()).grounding_records(run_id)
    problems: list[str] = []
    for iid, evidence, typed, tot, skill, summary, session_date, strategy_id, environment in intel:
        body = {
            "intelligence_id": iid,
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
