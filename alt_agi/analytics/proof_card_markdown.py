"""Experiment proof card → GitHub-flavoured markdown (pure, deterministic).

Rendered only from server-computed card fields; see ``render_markdown``.
"""

from __future__ import annotations

import json
import re
from typing import Any

from alt_agi.analytics.proof_card_readiness import BLOCKER_TEXT
from alt_agi.contracts.sanitize import neutralise_markdown as neutralise

_SAFE_ID = re.compile(r"[^A-Za-z0-9._:-]")
# Blocker codes whose detail is built only from server values (verdicts, numbers, catalog
# fidelity gap texts, engine pins). Others render the fixed BLOCKER_TEXT only.
_SAFE_DETAIL = frozenset(
    {
        "PRIMARY_NOT_IMPROVED",
        "PROVISIONAL",
        "FIDELITY_GAP",
        "NO_CORNERS",
        "CORNER_DISAGREEMENT",
        "INSUFFICIENT_TRADES",
        "ENGINE_PROVENANCE",
        "PENDING_PRIMARY",
        "MISSING_PRIMARY",
        "PENDING_REPLICATION",
        "REPLICATION_NOT_COMPARABLE",
        "STATUS_NOT_PROMOTABLE",
        "REQUIRED_CORNERS_UNDECLARED",
        "FORWARD_INFORMATIONAL",
        "FORWARD_NOT_RUN",
    }
)
_THRESHOLD_KEYS = ("min_trades", "min_oos_trades", "min_delta_r", "max_p", "max_dd_worsening", "sharpe_tolerance")


def cell(value: Any, limit: int = 200) -> str:
    """Table / inline text: neutralised (@-mentions, ``<!--``), no pipes, newlines or backticks."""
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        text = f"{value:.6g}"
    elif isinstance(value, (dict, list)):
        text = json.dumps(value, sort_keys=True, default=str)
    else:
        text = str(value)
    text = text.replace("\r", " ").replace("\n", " ").replace("`", "'")[:limit]
    return neutralise(text).replace("|", "\\|").replace("<", "&lt;")


def fenced(text: str) -> str:
    """A fence the text cannot close (longer than any backtick or tilde run inside it)."""
    longest = max([len(m) for m in re.findall(r"`+|~+", text)] + [0])
    fence = "~" * max(4, longest + 1)
    return f"{fence}text\n{text}\n{fence}"


def _num_cell(v: Any, signed: bool = False) -> str:
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:+.4f}" if signed else f"{v:.4g}"
    return str(v)


def _detail(item: dict[str, Any]) -> Any:
    return item["detail"] if item["code"] in _SAFE_DETAIL else BLOCKER_TEXT.get(item["code"])


# ── sections ──────────────────────────────────────────────────────────────────


def _header(card: dict[str, Any]) -> list[str]:
    ident, ready = card["identity"], card["readiness"]
    exp_id = str(ident["experiment_id"])
    digest = card["provenance"]["content_digest"]
    safe_id = _SAFE_ID.sub("_", exp_id)[:200]
    return [
        f"<!-- alt-agi-proof-card: {safe_id} {digest} -->",
        f"## Proof card — `{cell(exp_id)}`",
        "",
        f"**Card digest:** `{digest}` (schema {card['schema_version']}, card v{card['card_version']}) — "
        "deterministic, rendered by alt-agi from stored data; no LLM involvement. Verify: "
        f"`GET /v1/experiments/{cell(exp_id)}/proof` → `provenance.content_digest`.",
        "",
        "### Readiness",
        "",
        f"**Promotable: {'yes' if ready['promotable'] else 'no'}** · state `{ready['state']}` · "
        f"status `{ident['status']}`",
        "",
    ]


def _readiness(ready: dict[str, Any]) -> list[str]:
    out: list[str] = []
    if ready["blockers"]:
        out += ["| Blocker | Phase | Detail |", "|---|---|---|"]
        for b in ready["blockers"]:
            detail = b["detail"] if b["code"] in _SAFE_DETAIL else BLOCKER_TEXT.get(b["code"], b["code"])
            out.append(f"| `{b['code']}` | {cell(b['phase'])} | {cell(detail, 400)} |")
        out.append("")
    if ready["warnings"]:
        out.append("Warnings: " + "; ".join(f"`{w['code']}` ({cell(_detail(w), 200)})" for w in ready["warnings"]))
        out.append("")
    return out


def _identity(ident: dict[str, Any]) -> list[str]:
    exp_id = str(ident["experiment_id"])
    prop = ident["proposer"]
    return [
        "### Identity",
        "",
        "| Field | Value |",
        "|---|---|",
        f"| Experiment | `{cell(exp_id)}` |",
        f"| Status / phase | `{ident['status']}` / {cell(ident['phase'])} |",
        # a run id is shown only when it is a run in alt-agi's ledger (server-minted); any
        # other value was supplied by the proposer
        f"| Proposer | {cell(prop['created_by'])} · run "
        f"{cell(prop['producer_run_id']) if prop['run_found'] else 'not an alt-agi agent run'} · "
        f"agent-produced: {cell(prop['agent_produced'])} · skill {cell(prop['skill'])} |",
        f"| Created / decided / promoted | {cell(ident['created_at'])} / {cell(ident['decided_at'])} / "
        f"{cell(ident['promoted_at'])} |",
        "",
    ]


def _hypothesis(card: dict[str, Any], show_hypothesis: bool, withheld_reason: str) -> list[str]:
    out = ["### Hypothesis (unverified agent text)", ""]
    if not show_hypothesis:
        return [*out, f"_{withheld_reason}_", ""]
    return [
        *out,
        "> Unverified free text written by the proposer — the server did not check it. Only the "
        "verdicts, metrics and pins in this card are server-computed.",
        "",
        fenced(neutralise(card["hypothesis"]["text"])),
        "",
    ]


def _change(change: dict[str, Any]) -> list[str]:
    out = ["### The change", ""]
    if not change["runnable"]:
        return [*out, "_Not a runnable catalog variant — not rendered (see the authenticated card)._", ""]
    out += [
        f"Catalog `{cell(change['catalog_version'])}` · base preset `{cell(change['base_preset'])}` · "
        f"variant digest `{cell(change['variant_digest'])}`",
        "",
    ]
    if change.get("regime_condition"):
        out += [
            f"**Regime playbook:** these values apply only on `{cell(change['regime_condition'])}` "
            "sessions; both arms were measured on those sessions only.",
            "",
        ]
    out += ["| Parameter | Old (catalog current) | Proposed | fidelity_ok |", "|---|---|---|---|"]
    for p in change["parameters"]:
        old = cell(p["old_value"]) if p["old_value_known"] else "unknown (catalog not stored)"
        out.append(f"| `{cell(p['name'])}` | {old} | {cell(p['proposed_value'])} | {cell(p['fidelity_ok'])} |")
    out.append("")
    return out


def _evidence(ev: dict[str, Any]) -> list[str]:
    fid = ev["fidelity"]
    out = [
        "### Evidence quality",
        "",
        f"- Provisional: **{cell(ev['provisional'])}**"
        + (f" — {cell('; '.join(ev['provisional_reasons']), 600)}" if ev["provisional_reasons"] else ""),
        f"- Fidelity ({ev['fidelity_source']}): " + (f"`{fid['status']}`" if fid else "unknown"),
    ]
    for g in (fid or {}).get("gaps") or []:
        affects = g["affects"] if g["affects"] == "all" else ", ".join(g["affects"])
        out.append(f"  - `{cell(g['id'])}`: {cell(g['description'], 300)} (affects: {cell(affects)})")
    if ev["fidelity_blocking"]:
        out.append(f"- Fidelity blocks this change: {cell('; '.join(ev['fidelity_blocking']), 600)}")
    corners = ", ".join(ev["required_corners"]) if ev["required_corners"] else None
    out += [
        f"- Engine pins: engine_ref `{cell(ev['primary_engine_ref'])}` (clean: "
        f"{cell(ev['primary_engine_ref_clean'])}) · engine_digest `{cell(ev['primary_engine_digest'])}` · "
        f"baseline_digest `{cell(ev['baseline_digest'])}`",
        f"- Required corners: {cell(corners, 600)}",
        "",
    ]
    return out


def _thresholds(plan: dict[str, Any]) -> list[str]:
    th = plan["thresholds"]
    out = ["### Pre-registered thresholds", ""]
    if not th:
        return [*out, "_No evaluation plan (not runnable)._", ""]
    out += [
        "| min_trades | min_oos_trades | min_delta_r | max_p | max_dd_worsening | sharpe_tolerance |",
        "|---|---|---|---|---|---|",
        "| " + " | ".join(cell(th[k]) for k in _THRESHOLD_KEYS) + " |",
        "",
    ]
    for label, w in (("Primary window", plan["primary_window"]), ("Replication window", plan["replication_window"])):
        if w:
            out.append(
                f"- {label}: {w['start']} → {w['end']} ({w['trading_days']} trading days; "
                f"out-of-sample from {w['out_of_sample_start']})"
            )
    if not plan["replication_window"] and plan["replication_note"]:
        out.append(f"- Replication: {cell(plan['replication_note'], 300)}")
    out.append("")
    return out


def _corner_row(c: dict[str, Any]) -> str:
    m = c["metrics"]
    return (
        f"| `{cell(c['name'])}` | `{cell(c['verdict'])}` | {_num_cell(m['delta_expectancy_r_full'], True)} | "
        f"{_num_cell(m['delta_expectancy_r_out_of_sample'], True)} | "
        f"{_num_cell(m['baseline_trades'])}/{_num_cell(m['variant_trades'])} | "
        f"{_num_cell(m['baseline_oos_trades'])}/{_num_cell(m['variant_oos_trades'])} | "
        f"{_num_cell(m['paired_p_value'])} | {_num_cell(m['drawdown_worsening'], True)} | "
        f"{_num_cell(m['sharpe_delta'], True)} |"
    )


def _phase(ph: dict[str, Any]) -> list[str]:
    agree = {True: "yes", False: "**no**", None: "no corners posted"}[ph["corners_agree"]]
    win = ph["window"] or {}
    head = (
        f"#### {cell(ph['phase'])} — combined verdict `{cell(ph['verdict'])}` · corners agree: {agree}"
        + (f" ({cell(ph['corner_sensitivity'])})" if ph["corner_sensitivity"] else "")
        + f" · provisional: {cell(ph['provisional'])}"
    )
    out = [
        head,
        "",
        f"Result `{cell(ph['result_id'])}` · window {cell(win.get('start'))} → {cell(win.get('end'))} "
        f"({cell(win.get('trading_days'))} days) · engine_digest `{cell(ph['engine_digest'])}` · "
        f"label {cell(ph['label'])}",
    ]
    if ph["provisional_reasons"]:
        out.append(f"Provisional because: {cell('; '.join(ph['provisional_reasons']), 600)}")
    if ph["forward"]:
        f = ph["forward"]
        out.append(
            f"Forward: {cell(f.get('days'))}/{cell(f.get('min_days'))} days · actionable "
            f"{cell(f.get('actionable'))} · transition {cell(f.get('transition'))}"
        )
    out += [
        "",
        "| Corner | Verdict | Δexp R full | Δexp R OOS | Trades b/v | OOS trades b/v | p (paired) | "
        "DD worsening | Sharpe Δ |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    out += [_corner_row(c) for c in ph["corners"]]
    out.append("")
    return out


def _results(card: dict[str, Any]) -> list[str]:
    out = ["### Results", ""]
    if not card["phases"]:
        out += ["_No results stored yet._", ""]
    for ph in card["phases"]:
        out += _phase(ph)
    fwd = card["forward"]
    if fwd and fwd["results_total"] > fwd["results_shown"]:
        out += [
            f"_Forward: {fwd['results_shown']} of {fwd['results_total']} forward results shown in full; "
            "every window is in `forward.history` of the JSON card._",
            "",
        ]
    return out


def _promotion(promo: dict[str, Any], fwd: dict[str, Any] | None) -> list[str]:
    out = [
        "### Promotion",
        "",
        f"- Promotion PR: {cell(promo['pr_url'])} (`{promo['pr_state']}`)",
        f"- Reversal proposed: {cell(promo['reversal_proposed'])} · revert PR: {cell(promo['reversal_pr_url'])} "
        f"(`{promo['reversal_pr_state']}`)",
    ]
    out += [f"  - {cell(p['pr_url'])}: {cell(p['state'])} ({cell(p['synced_at'])})" for p in promo["reversal_prs"]]
    if fwd:
        out.append(
            f"- Forward: verdict {cell(fwd['verdict'])} over {cell(fwd['days'])} trading days · "
            f"old {cell(fwd['old_values'])} → new {cell(fwd['new_values'])}"
        )
    out.append("")
    return out


def _caveats(caveats: list[str]) -> list[str]:
    if not caveats:
        return []
    return ["### Caveats", ""] + [f"- {cell(c, 400)}" for c in caveats] + [""]


def render_markdown(card: dict[str, Any], *, show_hypothesis: bool, withheld_reason: str) -> str:
    """GitHub-flavoured markdown for a (possibly PUBLIC) PR body.

    Rendered only from server-computed fields. Agent / proposer free text (the hypothesis)
    appears only when ``show_hypothesis`` (the caller checked the proposing run read no
    non-public evidence) — fenced, labelled unverified and neutralised; otherwise the
    ``withheld_reason`` line. A non-runnable variant (unvalidated, proposer-supplied
    overrides) is not rendered. Status reasons, runner notes and errors are never rendered."""
    out = [
        *_header(card),
        *_readiness(card["readiness"]),
        *_identity(card["identity"]),
        *_hypothesis(card, show_hypothesis, withheld_reason),
        *_change(card["change"]),
        *_evidence(card["evidence_quality"]),
        *_thresholds(card["plan"]),
        *_results(card),
        *_promotion(card["promotion"], card["forward"]),
        *_caveats(card["caveats"]),
    ]
    return "\n".join(out).rstrip() + "\n"
