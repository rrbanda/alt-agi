"""Strategy Lab trials (spec 0017): codegen handoff and the sandboxed trial queue.

The alt-backend host runner (an experiment-runner principal) drives it:

1. ``GET /v1/lab/specs``: approved specs and their handoff state. For one without an issue the runner
   files an ``agent-strategy`` issue on alt-backend (``POST /v1/lab/specs/{id}/issue``).
2. When the engineer's PR exists the runner registers its head commit (``POST .../build``, full sha):
   APPROVED → BUILDING and the development trial is queued.
3. ``POST /v1/lab/trials/claim`` hands out the oldest queued step with the spec, the commit and the pass
   rule (lease; at most 3 claims). The first development claim moves the idea to TESTING.
4. ``POST /v1/lab/trials/{id}/results``: alt-agi reads the verdict from the result (never a separate
   runner verdict). Development passed → the holdout is queued (only then). Any failed step → FAILED;
   holdout passed → PASSED. A runner error (no result) re-queues the step until its claims run out.
"""

from __future__ import annotations

import secrets
from typing import Any

from alt_agi.contracts.errors import Conflict, NotFound, ValidationFailed
from alt_agi.contracts.lab import BuildIn, IdeaState, IssueIn, TrialResultIn
from alt_agi.services import lab
from alt_agi.services.experiments.common import require_runner
from alt_agi.storage.repos.lab import MAX_ATTEMPTS

STRATEGY_REPO_NAME = "alt-backend"  # strategies live there (ADR-010); the owner is the install's own


async def list_specs(principal: Any) -> dict[str, Any]:
    require_runner(principal)
    out = []
    for s in await lab._repo().specs():
        idea = await lab._repo().idea(s["idea_id"])
        out.append({**s, "idea_state": (idea or {}).get("state")})
    return {"specs": out}


async def _spec(spec_id: str) -> dict[str, Any]:
    s = await lab._repo().spec(spec_id)
    if s is None:
        raise NotFound(detail=f"no approved spec {spec_id!r}")
    return s


async def set_issue(spec_id: str, body: dict[str, Any], principal: Any) -> dict[str, Any]:
    require_runner(principal)
    req = lab.parse(IssueIn, body)
    s = await _spec(spec_id)
    if s["issue_url"] and s["issue_url"] != req.issue_url:
        raise Conflict(detail={"error": "ISSUE_SET", "detail": f"{spec_id} already has {s['issue_url']}"})
    await lab._repo().set_issue(spec_id, req.issue_url)
    return await _spec(spec_id)


async def register_build(spec_id: str, body: dict[str, Any], principal: Any) -> dict[str, Any]:
    require_runner(principal)
    req = lab.parse(BuildIn, body)
    if req.repo().split("/")[1] != STRATEGY_REPO_NAME:
        raise ValidationFailed(
            detail=f"the PR must be on the install's {STRATEGY_REPO_NAME} repository, not {req.repo()}"
        )
    s = await _spec(spec_id)
    if s["commit_sha"]:
        if s["commit_sha"] == req.commit:
            return s
        raise Conflict(detail={"error": "BUILD_PINNED", "detail": f"{spec_id} is pinned to {s['commit_sha']}"})
    await lab.move(s["idea_id"], IdeaState.APPROVED, IdeaState.BUILDING)
    await lab._repo().set_build(spec_id, req.pr_url, req.commit)
    await lab._repo().insert_trial("trial_" + secrets.token_hex(8), spec_id, "development", lab._now())
    lab._run_now("report", await lab.get_idea(s["idea_id"]))
    return await _spec(spec_id)


async def _fail_exhausted() -> None:
    """A step whose claims ran out with no result fails its idea (it never hangs in TESTING)."""
    for t in await lab._repo().expire_exhausted(lab._now()):
        s = await _spec(t["spec_id"])
        idea = await lab._repo().idea(s["idea_id"])
        state = IdeaState((idea or {}).get("state", IdeaState.FAILED.value))
        if state in (IdeaState.BUILDING, IdeaState.TESTING):
            await lab.move(s["idea_id"], state, IdeaState.FAILED)
            lab._run_now("report", await lab.get_idea(s["idea_id"]))


async def claim(principal: Any) -> dict[str, Any] | None:
    name = require_runner(principal)
    await _fail_exhausted()
    lease = "lease_" + secrets.token_hex(8)
    t = await lab._repo().claim(name, lease, lab._now())
    if t is None:
        return None
    s = await _spec(t["spec_id"])
    idea = await lab._repo().idea(s["idea_id"])
    if t["step"] == "development" and idea and idea["state"] == IdeaState.BUILDING.value:
        await lab.move(s["idea_id"], IdeaState.BUILDING, IdeaState.TESTING)
    doc = s["spec"]
    return {
        "trial_id": t["trial_id"],
        "lease_id": lease,
        "attempt": t["attempts"],
        "step": t["step"],
        "spec_id": s["spec_id"],
        "idea_id": s["idea_id"],
        "spec_digest": s["digest"],
        "commit": s["commit_sha"],
        "pr_url": s["pr_url"],
        "package": doc["package"],
        "strategy_id": doc["strategy_id"],
        "template": doc["pass_rule"]["template"],
        "pass_overrides": doc["pass_rule"].get("overrides", {}),
        "global_trials": await lab.global_trials(),
    }


def verdict(result: dict[str, Any]) -> tuple[bool | None, str]:
    """(passed, why) from the runner's document; passed None = a runner error (re-queue)."""
    status = result.get("status")
    if status == "completed":
        inner = result.get("result") or {}
        return bool(inner.get("pass") is True), "completed"
    if status in ("invalid", "refused"):
        return False, f"{status}: {result.get('reason') or 'conformance or gate failed'}"
    return None, f"runner error: {result.get('reason') or status}"


async def post_result(trial_id: str, body: dict[str, Any], principal: Any) -> dict[str, Any]:
    require_runner(principal)
    req = lab.parse(TrialResultIn, body)
    repo = lab._repo()
    t = await repo.trial(trial_id)
    if t is None:
        raise NotFound(detail=f"no trial {trial_id!r}")
    s = await _spec(t["spec_id"])
    if req.result.get("commit") not in (None, s["commit_sha"]):
        raise Conflict(
            detail={
                "error": "COMMIT_MISMATCH",
                "detail": f"the result is for {req.result.get('commit')}, the trial is pinned to {s['commit_sha']}",
            }
        )
    passed, why = verdict(req.result)
    if passed and req.result.get("commit") != s["commit_sha"]:
        passed, why = False, "a passing result must name the pinned commit"
    if passed is None and t["attempts"] < MAX_ATTEMPTS:
        if not await repo.requeue(trial_id, req.lease_id):
            raise Conflict(detail={"error": "LEASE", "detail": "not claimed under this lease"})
        return {"trial_id": trial_id, "requeued": True, "why": why}
    if not await repo.finish(trial_id, req.lease_id, bool(passed), req.result, lab._now()):
        raise Conflict(detail={"error": "LEASE", "detail": "not claimed under this lease"})
    if passed and t["step"] == "development":
        await repo.insert_trial("trial_" + secrets.token_hex(8), s["spec_id"], "holdout", lab._now())
    else:
        await lab.move(s["idea_id"], IdeaState.TESTING, IdeaState.PASSED if passed else IdeaState.FAILED)
    idea = await lab.get_idea(s["idea_id"])
    lab._run_now("report", idea)
    return {"trial_id": trial_id, "passed": bool(passed), "why": why, "idea": idea}
