"""No-op justification for experiment-proposing skills (SkillSpec.no_op_rule="experiment_queue").

A research run that proposes nothing is accepted only when its OWN evidence ledger (entries
the MCP tools minted server-side — the agent cannot write or edit them) shows one of:

* ``queue_full`` — ``create_experiment`` refused with ``queue_full`` (the server's agent queue
  cap), or a ``get_experiment_catalog`` / ``list_experiments`` read with ``queue.full == true``;
* ``no_catalog`` — a ``get_experiment_catalog`` read with ``catalog == null`` (nothing runnable);
* ``duplicate`` — ``create_experiment`` answered ``duplicate`` (identical variant exists). This
  one is weak: an agent can re-submit a variant it already knows exists. It is accepted only
  when the same run ALSO
    - read ``get_experiment_catalog`` with a published catalog,
    - read ``list_experiments``, and
    - read at least one recent session debrief / pipeline audit (a ``list_intelligence``
      result containing a REVIEW_SKILLS record, or ``get_intelligence`` of one),
  and only while the agents have fewer than ``EXPERIMENT_MAX_DUPLICATE_NO_OPS``
  duplicate-justified no-ops in the last ``EXPERIMENT_DUPLICATE_NO_OP_WINDOW_DAYS`` days.

Every accepted no-op records its ``justification`` in ``agent_runs.outcome_detail``; the value
hook (storage/experiments_eval.py) counts duplicate-justified no-ops separately as low quality.

Residual (honest): the server cannot prove that no runnable, non-duplicate variant existed —
the catalog's parameter space is large and "nothing worth testing" is a judgement. The required
reads prove the agent looked; the cap and the separate low-quality count stop the duplicate path
from becoming the default outcome, they do not stop an agent from using it lazily within the cap.
"""

from __future__ import annotations

from datetime import datetime, timedelta, UTC
from typing import Any


def _as_dict(value: Any) -> dict[str, Any]:
    """``value`` if it is a dict, else a new empty dict."""
    return value if isinstance(value, dict) else {}


# Skills whose published records count as "recent debrief / audit" evidence. pipeline-audit
# arrives with PR #7; listing it before then is harmless.
REVIEW_SKILLS = frozenset({"session-debrief", "pipeline-audit"})


def _payload(entry: dict[str, Any]) -> dict[str, Any] | None:
    p = entry.get("payload")
    return p if isinstance(p, dict) and entry.get("payload_kept") else None


def _queue_full(p: dict[str, Any]) -> bool:
    q = p.get("queue")
    return isinstance(q, dict) and q.get("full") is True


def _read_catalog(rows: list[dict[str, Any]]) -> bool:
    for r in rows:
        if r.get("tool") != "get_experiment_catalog":
            continue
        p = _payload(r)
        if p is None or p.get("catalog") is not None:  # digest-only (large) → a catalog was there
            return True
    return False


def _read_review(rows: list[dict[str, Any]]) -> bool:
    for r in rows:
        tool, p = r.get("tool"), _payload(r)
        args = _as_dict(r.get("args"))
        if tool == "list_intelligence":
            if p is None:  # digest-only = large = non-empty
                if args.get("skill_name") in REVIEW_SKILLS:
                    return True
                continue
            items = p.get("items")
            if isinstance(items, list) and any(
                isinstance(i, dict) and i.get("skill_name") in REVIEW_SKILLS for i in items
            ):
                return True
        if tool == "get_intelligence" and p is not None and p.get("skill_name") in REVIEW_SKILLS:
            return True
    return False


async def _recent_duplicate_no_ops(window_days: int) -> int:
    from alt_agi.storage.duckdb_database import get_duck  # noqa: PLC0415

    db = get_duck()
    since = datetime.now(UTC) - timedelta(days=window_days)

    def _do():
        return db._db.execute(
            "SELECT count(*) FROM agent_runs WHERE outcome='no_op' AND started_at >= ? "
            "AND json_extract_string(outcome_detail, '$.justification') = 'duplicate'",
            [since],
        ).fetchone()[0]

    return int(await db.run_async(_do) or 0)


async def assess_experiment_no_op(run_id: str, evidence_ids: list[str]) -> tuple[list[str], str | None]:
    """(problems, justification). ``problems == []`` → accepted; ``justification`` is one of
    queue_full | no_catalog | duplicate."""
    from alt_agi.agent_tier.evidence import ledger  # noqa: PLC0415
    from alt_agi.config import settings  # noqa: PLC0415

    cited = list(dict.fromkeys(evidence_ids))
    entries = await ledger().get_many(cited)
    unknown = [i for i in cited if i not in entries or entries[i]["run_id"] != run_id]
    problems = [f"evidence ids {unknown} are not in this run's ledger"] if unknown else []
    own_cited = [entries[i] for i in cited if i not in unknown]
    duplicate_cited = False
    for e in own_cited:
        p = _payload(e)
        if p is None:
            continue
        tool = e.get("tool")
        if tool == "create_experiment" and p.get("outcome") == "queue_full":
            return problems, "queue_full"
        if tool in ("get_experiment_catalog", "list_experiments") and _queue_full(p):
            return problems, "queue_full"
        if tool == "get_experiment_catalog" and "catalog" in p and p["catalog"] is None:
            return problems, "no_catalog"
        if tool == "create_experiment" and p.get("outcome") == "duplicate":
            duplicate_cited = True
    if duplicate_cited:
        run_rows = await ledger().list_for_run(run_id)
        missing = []
        if not _read_catalog(run_rows):
            missing.append("get_experiment_catalog (with a published catalog)")
        if not any(r.get("tool") == "list_experiments" for r in run_rows):
            missing.append("list_experiments")
        if not _read_review(run_rows):
            missing.append(
                f"a recent {' / '.join(sorted(REVIEW_SKILLS))} record (list_intelligence "
                "skill_name=<that skill> with >= 1 item, or get_intelligence of one)"
            )
        if missing:
            return problems + [
                "duplicate-justified no-op needs this run to have read: "
                + ", ".join(missing)
                + " — otherwise propose a runnable variant that is not a duplicate"
            ], None
        cap = settings.EXPERIMENT_MAX_DUPLICATE_NO_OPS
        window = settings.EXPERIMENT_DUPLICATE_NO_OP_WINDOW_DAYS
        used = await _recent_duplicate_no_ops(window)
        if used >= cap:
            return problems + [
                f"duplicate-justified no-op cap reached ({used}/{cap} in the last {window} days) — propose "
                "a runnable variant that is not a duplicate"
            ], None
        return problems, "duplicate"
    return problems + [
        "no-op not justified: cite the evidence_id of a create_experiment refusal (queue full, or a "
        "duplicate variant after reading the catalog, list_experiments and a recent debrief/audit) or of "
        "a get_experiment_catalog / list_experiments read showing queue.full=true or catalog=null — "
        "otherwise propose one runnable variant"
    ], None


async def experiment_queue_no_op_problems(run_id: str, evidence_ids: list[str]) -> list[str]:
    problems, _ = await assess_experiment_no_op(run_id, evidence_ids)
    return problems
