"""CLI entrypoint for the Intelligence API and utilities."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

import click
import uvicorn

from alt_agi.config import settings
from alt_agi.ops import issue_filer
from alt_agi.ops.artifacts import export_alert_rules, export_issue_filer
from alt_agi.ops.hermes_cron import INSTANCES, export_hermes_config, export_skills, gateway_client, sync


@click.group()
def cli():
    """Altoguarda Intelligence Engine CLI."""


@cli.command()
@click.option("--host", default=None)
@click.option("--port", default=None, type=int)
@click.option("--reload", is_flag=True, default=False)
def serve(host: str | None, port: int | None, reload: bool):
    """Start the Intelligence API server."""
    uvicorn.run(
        "alt_agi.main:app",
        host=host or settings.HOST,
        port=port or settings.PORT,
        reload=reload,
        log_level=settings.LOG_LEVEL.lower(),
    )


@cli.command()
def health():
    """Check API health."""
    from alt_agi.client import IntelligenceClient

    async def _run():
        client = IntelligenceClient()
        try:
            result = await client.health()
            click.echo(json.dumps(result, indent=2))
            sys.exit(0 if result.get("status") == "ok" else 1)
        except Exception as exc:
            click.echo(f"ERROR: {exc}", err=True)
            sys.exit(1)

    asyncio.run(_run())


@cli.command()
def skills():
    """List registered skills."""
    from alt_agi.client import IntelligenceClient

    async def _run():
        client = IntelligenceClient()
        result = await client.list_skills()
        for skill in result.get("skills", []):
            click.echo(f"  {skill['name']}  v{skill['version']}")

    asyncio.run(_run())


@cli.command()
@click.argument("session_date", default="2026-01-01")
def fixture_import(session_date: str):
    """Import synthetic fixture snapshots for a session date."""
    from alt_agi.adapters.fixture import FixtureAdapter
    from alt_agi.client import IntelligenceClient

    async def _run():
        adapter = FixtureAdapter()
        client = IntelligenceClient()
        for name, snap in [
            ("session", adapter.session_snapshot(session_date)),
            ("market", adapter.market_snapshot(session_date)),
            ("candidates", adapter.candidates_snapshot(session_date)),
            ("portfolio", adapter.portfolio_snapshot(session_date)),
            ("executions", adapter.executions_snapshot(session_date)),
            ("performance", adapter.performance_snapshot(session_date)),
        ]:
            try:
                result = await client.create_snapshot(snap)
                click.echo(f"  {name}: {result}")
            except Exception as exc:
                click.echo(f"  {name}: ERROR {exc}", err=True)

    asyncio.run(_run())


@cli.command("db-restore")
@click.option(
    "--from",
    "backup_path",
    required=True,
    type=click.Path(exists=True, file_okay=False),
    help="Backup directory created by POST /v1/db/backup (contains manifest.json)",
)
@click.option(
    "--to", "target", required=True, help="NEW DuckDB file to create, e.g. /data/intelligence.restored.duckdb"
)
def db_restore(backup_path: str, target: str):
    """Restore a backup into a new DuckDB file and verify row counts (run with alt-agi STOPPED)."""
    from alt_agi.storage.backup import BackupError, restore_backup

    try:
        result = restore_backup(backup_path, target)
    except (BackupError, OSError, ValueError) as exc:
        click.echo(f"RESTORE FAILED: {exc}", err=True)
        sys.exit(1)
    click.echo(json.dumps({"target": target, "verified": result["verified"], "tables": result["tables"]}, indent=2))


_NO_AGENT_URL = "ALT_AGI_AGENT_URL is not set"
_NO_ENGINEER_URL = "the engineer gateway URL is not set (--url or ALT_AGI_ENGINEER_AGENT_URL)"
# The engineer gateway is deploy tooling, not an alt-agi runtime dependency: plain env vars,
# no Settings fields (docs/concepts/agent-engineer.md).
ENGINEER_URL_ENV = "ALT_AGI_ENGINEER_AGENT_URL"
ENGINEER_KEY_ENV = "ALT_AGI_ENGINEER_AGENT_API_KEY"
_INSTANCE_OPTION = click.option(
    "--instance",
    type=click.Choice(sorted(INSTANCES)),
    default="trading",
    show_default=True,
    help="Which Hermes gateway: trading (alt-agi agent tier) or engineer (fix / skill-graduation PRs)",
)


def _gateway(instance: str, url: str | None) -> tuple[str, str]:
    if instance == "engineer":
        base = url or os.environ.get(ENGINEER_URL_ENV, "")
        if not base:
            raise click.ClickException(_NO_ENGINEER_URL)
        return base, os.environ.get(ENGINEER_KEY_ENV, "")
    base = url or settings.AGENT_URL
    if not base:
        raise click.ClickException(_NO_AGENT_URL)
    return base, settings.AGENT_API_KEY.get_secret_value()


@cli.command("hermes-cron-sync")
@click.option("--apply", is_flag=True, help="Execute the plan (default: print it only)")
@click.option("--prune", is_flag=True, help="Disable this instance's jobs that are no longer in its file")
@_INSTANCE_OPTION
@click.option("--url", default=None, help="Gateway base URL (default: ALT_AGI_AGENT_URL / ALT_AGI_ENGINEER_AGENT_URL)")
def hermes_cron_sync(apply: bool, prune: bool, instance: str, url: str | None):
    """Apply an instance's cron-jobs.yaml (agent-profiles/hermes/altagi[-engineer]/) to its
    Hermes gateway (/api/jobs)."""
    base, key = _gateway(instance, url)
    with gateway_client(key) as client:
        actions = sync(base, client, prune=prune, apply=apply, instance=INSTANCES[instance])
    for profile, action, ref, body in actions:
        click.echo(f"{'applied' if apply else 'plan'}: [{profile or 'default'}] {action} {ref} {sorted(body)}")
    if not actions:
        click.echo("Hermes jobs are up to date")


@cli.command("export-skills")
@click.argument("dest", type=click.Path(file_okay=False))
def export_skills_cmd(dest: str):
    """Copy this release's reviewed skills into DEST (mounted read-only into Hermes)."""
    names = export_skills(Path(dest))
    click.echo(f"exported {len(names)} skills to {dest}: {', '.join(names)}")


@cli.command("export-hermes-config")
@click.argument("dest", type=click.Path(file_okay=False))
@_INSTANCE_OPTION
def export_hermes_config_cmd(dest: str, instance: str):
    """Write the Hermes profile (DEST/config.yaml) and the reviewed skills (DEST/skills/) of
    this release — the deploy mounts them read-only into the Hermes pod."""
    out = export_hermes_config(Path(dest), instance=INSTANCES[instance])
    click.echo(
        f"exported profile {out['config']}, profiles {out['profiles']} and {len(out['skills'])} skills to {dest}"
    )


@cli.command("export-alert-rules")
@click.argument("dest", type=click.Path(file_okay=False))
def export_alert_rules_cmd(dest: str):
    """Write this release's Prometheus rules to DEST/alt-agi.rules.yml (alt-infra mounts them)."""
    click.echo(f"exported alert rules to {export_alert_rules(Path(dest))}")


@cli.command("export-issue-filer")
@click.argument("dest", type=click.Path(file_okay=False))
def export_issue_filer_cmd(dest: str):
    """Write the stdlib-only host issue filer to DEST/file_agent_issues.py (run with the host's gh)."""
    click.echo(f"exported issue filer to {export_issue_filer(Path(dest))}")


@cli.command(
    "file-agent-issues",
    context_settings={"ignore_unknown_options": True, "allow_extra_args": True, "help_option_names": []},
)
@click.argument("args", nargs=-1, type=click.UNPROCESSED)
def file_agent_issues_cmd(args: tuple[str, ...]):
    """File auto-escalated agent findings as GitHub issues (needs an authenticated gh); args pass through."""
    sys.exit(issue_filer.main(list(args)))


@cli.command(
    "engineer",
    context_settings={"ignore_unknown_options": True, "allow_extra_args": True, "help_option_names": []},
)
@click.argument("args", nargs=-1, type=click.UNPROCESSED)
def engineer_cmd(args: tuple[str, ...]):
    """The Pi engineer agent (run fix-pr|skill-graduation, scheduler, ...); args pass through."""
    from alt_agi.engineer.cli import main as engineer_main  # noqa: PLC0415 — stdlib-only, lazy

    sys.exit(engineer_main(list(args)))


if __name__ == "__main__":
    cli()
