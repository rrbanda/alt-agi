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
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from alt_agi.storage.duckdb_database import get_duck
from alt_agi.storage.evidence_ledger import EvidenceLedgerRepo

# AdvisoryAnalysis lists whose items are claims and must cite evidence.
CLAIM_FIELDS = ("observations", "disagreements", "hypotheses")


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
    return [str(i.get("name")) for i in entry.get("inputs") or []
            if isinstance(i, dict) and i.get("from") == "given"]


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
            errors.append(f"{field}: unknown evidence id {eid!r} — cite only ids returned by "
                          "alt-agi read tools during this run")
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
        if (ev.get("source") != entry["source"]
                or ev.get("source_reference") != entry["source_reference"]
                or ev.get("content_digest") != f"sha256:{entry['payload_sha256']}"):
            errors.append(f"evidence[{i}] ({eid}) does not match the ledger entry: evidence is "
                          "rendered by the server from the run's evidence ledger, not written by the agent")
    return errors


async def _reviewed_errors(ids: list[str]) -> list[str]:
    if not ids:
        return []
    found = await ledger().existing_record_ids(ids)
    missing = [i for i in ids if i not in found]
    return [f"reviewed_record_ids: {missing} exist in neither intelligence nor snapshots"] if missing else []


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
                    errors.append(f"{field}[{i}] has empty grounded_in — every claim must cite "
                                  "evidence ids from this run's ledger")
                claim_refs.append((f"{field}[{i}].grounded_in", grounded))
        errors += await _reviewed_errors(_ids(typed.get("reviewed_record_ids")))
    elif tot == "ExecutionAnalysis":
        claim_refs.append(("typed_output.evidence_ids", _ids(typed.get("evidence_ids"))))

    all_ids = [i for i in ev_ids if isinstance(i, str)] + [i for _, ids in claim_refs for i in ids]
    entries = await ledger().get_many(all_ids)
    if not ev_ids:
        errors.append("agent records must cite at least one evidence id from this run's ledger")
    errors += _id_errors("evidence", [i for i in ev_ids if isinstance(i, str)], entries, run_id)
    errors += _rendered_errors(evidence, entries, run_id)
    for field, ids in claim_refs:
        errors += _id_errors(field, ids, entries, run_id)
        stray = [i for i in ids if i in entries and i not in ev_ids]
        if stray:
            errors.append(f"{field}: {stray} are not in the record's evidence[]")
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
        errors.append("thesis_challenge (devils_advocate, challenge_evidence, pre_mortem, "
                      "prior_evidence) is required before a hypothesis becomes an experiment")
    else:
        for field in ("devils_advocate", "pre_mortem", "prior_evidence"):
            if not str(challenge.get(field) or "").strip():
                errors.append(f"thesis_challenge.{field} is empty")
        cited = _ids(challenge.get("challenge_evidence"))
        if not cited:
            errors.append("thesis_challenge.challenge_evidence must cite evidence ids")
        outside = [i for i in cited if i not in support]
        if outside:
            errors.append(f"thesis_challenge.challenge_evidence {outside} are not in supporting_evidence — "
                          "the counter-case must be built from the same evidence as the hypothesis")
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
        errors.append("evidence_ids must cite at least one evidence id (the evaluation output read "
                      "via alt-agi tools) from this run's ledger")
    ref_ids = [i.get("ref") for i in body.get("inputs") or []
               if isinstance(i, dict) and i.get("from") == "ref" and isinstance(i.get("ref"), str)]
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
            "SELECT intelligence_id, evidence, typed_output, typed_output_type FROM intelligence "
            "WHERE producer_run_id=?", [run_id]).fetchall()
        exps = conn.execute(
            "SELECT experiment_id, spec FROM experiments "
            "WHERE json_extract_string(spec, '$.producer_run_id')=?", [run_id]).fetchall()
        results = conn.execute(
            "SELECT result_id, result FROM experiment_results "
            "WHERE json_extract_string(result, '$.producer_run_id')=?", [run_id]).fetchall()
        return intel, exps, results

    import json  # noqa: PLC0415

    def _j(v):
        return json.loads(v) if isinstance(v, str) else v

    intel, exps, results = await db.run_async(_load)
    problems: list[str] = []
    for iid, evidence, typed, tot in intel:
        body = {"evidence": _j(evidence) or [], "typed_output": _j(typed), "typed_output_type": tot}
        problems += [f"{iid}: {e}" for e in await check_intelligence(body, run_id)]
    for eid, spec in exps:
        problems += [f"experiment:{eid}: {e}" for e in await check_experiment(_j(spec) or {}, run_id)]
    for rid, res in results:
        problems += [f"experiment_result:{rid}: {e}"
                     for e in await check_experiment_result(_j(res) or {}, run_id)]
    return problems
