"""``python -m alt_agi.engineer <command>`` (the engineer image's entrypoint; stdlib only).

Commands: ``scheduler`` | ``run fix-pr|skill-graduation|implement-strategy [--dry-run]`` | ``mint-once`` |
``mint-loop`` | ``models-json`` | ``next-runs``.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from alt_agi.engineer import config, pi, scheduler
from alt_agi.engineer.redact import redact


def _engineer_dir() -> Path:
    """engineer/ (prompts, schedule, git configs): /app/engineer in the image, the repo's otherwise."""
    image = config.APP_DIR / "engineer"
    return image if image.is_dir() else Path(__file__).resolve().parents[2] / "engineer"


def _log(event: str, **fields) -> None:
    print(redact(json.dumps({"ts": datetime.now(ZoneInfo("UTC")).isoformat(), "event": event, **fields})), flush=True)


def run_task(task: str, dry_run: bool = False) -> int:
    from alt_agi.engineer import tasks  # noqa: PLC0415
    from alt_agi.engineer.github import GitHub, SafetyError, token_from_netrc  # noqa: PLC0415

    settings = config.load()
    eng = _engineer_dir()
    try:
        token = token_from_netrc(settings.netrc)
        deps = tasks.Deps(
            settings=settings,
            github=GitHub(token),
            prompts_dir=eng / "prompts",
            app_engineer_dir=eng,
            strategy_github=GitHub(token, repo=config.STRATEGY_REPO),
        )
        outcome = tasks.TASKS[task](deps, dry_run)
    except SafetyError as exc:
        _log("refused", task=task, reason=str(exc))
        return 3
    except Exception as exc:  # noqa: BLE001 — one failed run must never kill the scheduler
        _log("error", task=task, error=f"{type(exc).__name__}: {exc}")
        return 1
    _log("outcome", task=task, status=outcome.status, detail=outcome.detail, pr=outcome.pr_url)
    return 0 if outcome.status in ("opened", "dry-run", "skipped", "declined") else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m alt_agi.engineer", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("scheduler", help="run the tasks on engineer/schedule.toml")
    run = sub.add_parser("run", help="run one task now")
    run.add_argument("task", choices=["fix-pr", "skill-graduation", "implement-strategy"])
    run.add_argument("--dry-run", action="store_true", help="everything except push and PR")
    sub.add_parser("mint-once", help="mint one App token (init container)")
    sub.add_parser("mint-loop", help="re-mint every 30 min (sidecar)")
    sub.add_parser("models-json", help="write the Pi agent dir (models.json, rules) and exit")
    sub.add_parser("next-runs", help="print the next run time of each scheduled task")
    args = ap.parse_args(argv)

    if args.cmd == "run":
        return run_task(args.task, args.dry_run)
    if args.cmd in ("mint-once", "mint-loop"):
        from alt_agi.engineer import mint_token  # noqa: PLC0415

        return mint_token.main(loop=args.cmd == "mint-loop")
    if args.cmd == "models-json":
        out = pi.write_agent_dir(config.load().pi_agent_dir, (_engineer_dir() / "prompts" / "system.md").read_text())
        _log("models-json", path=str(out / "models.json"))
        return 0
    schedule = _engineer_dir() / "schedule.toml"
    if args.cmd == "next-runs":
        tz, jobs = scheduler.load(schedule)
        now = datetime.now(tz)
        for job in jobs:
            print(f"{job.task}: {scheduler.next_run(job, now, tz).isoformat()}")
        return 0
    settings = config.load()
    _log("scheduler-start", schedule=str(schedule), paused=settings.paused)
    scheduler.loop(
        schedule, lambda task: _log("run", task=task, exit=run_task(task)), paused=lambda: config.load().paused
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
