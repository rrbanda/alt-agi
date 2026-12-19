"""CLI entrypoint for the Intelligence API and utilities."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import click
import uvicorn

from alt_agi.config import settings
from alt_agi.ops.hermes_cron import export_hermes_config, export_skills, sync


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


@cli.command("extractor-eval")
@click.option(
    "--dataset",
    required=True,
    type=click.Path(exists=True, dir_okay=False),
    help="Labelled JSONL dataset, e.g. tests/eval/dataset/catalyst_eval_v1.jsonl",
)
@click.option(
    "--out",
    "out_dir",
    default="eval-reports",
    show_default=True,
    help="Directory for the JSON report (named by model + prompt hash)",
)
@click.option("--split", default="all", type=click.Choice(["all", "dev", "heldout"]), show_default=True)
@click.option(
    "--recorded",
    type=click.Path(exists=True, dir_okay=False),
    default=None,
    help="Replay recorded responses instead of calling the live model",
)
@click.option(
    "--save-recording",
    type=click.Path(dir_okay=False),
    default=None,
    help="Save live replies as a recording for deterministic CI replay",
)
@click.option("--no-repair", is_flag=True, default=False, help="Disable the single repair attempt")
def extractor_eval(
    dataset: str, out_dir: str, split: str, recorded: str | None, save_recording: str | None, no_repair: bool
):
    """Evaluate the LLM extractor on a labelled dataset vs the deterministic baseline.

    Live mode uses ALT_AGI_EXTRACTOR_URL / _MODEL / _API_KEY / _PROVIDER (ALT_AGI_EXTRACTOR_ENABLED
    is not required). Never touches the service database: run provenance is written next
    to the report as JSONL.
    """
    from pathlib import Path

    from alt_agi.extractors.backends import ExtractorBackend, RecordedBackend
    from alt_agi.extractors.evaluation import (
        CapturingBackend,
        load_dataset,
        run_evaluation,
        write_report,
    )
    from alt_agi.extractors.extractor import Extractor
    from alt_agi.extractors.factory import ExtractorConfigError, build_backend
    from alt_agi.extractors.recorder import MemoryRecorder

    cases = load_dataset(dataset)
    backend: ExtractorBackend
    if recorded:
        backend = RecordedBackend.from_file(recorded)
    else:
        try:
            backend = build_backend(settings)
        except ExtractorConfigError as exc:
            click.echo(f"ERROR: {exc}", err=True)
            sys.exit(2)
    capturing = CapturingBackend(backend) if save_recording else None
    recorder = MemoryRecorder()
    extractor = Extractor(
        capturing or backend, recorder=recorder, timeout=settings.EXTRACTOR_TIMEOUT, repair=not no_repair
    )
    report = run_evaluation(cases, extractor, split=split)
    path = write_report(report, out_dir)
    runs_path = path.with_suffix(".runs.jsonl")
    with open(runs_path, "w", encoding="utf-8") as fh:
        for row in recorder.rows:
            fh.write(json.dumps(row, default=str) + "\n")
    if capturing is not None and save_recording:
        Path(save_recording).write_text(json.dumps(capturing.recording(), indent=1, sort_keys=True))

    cc = report["catalyst_classification"]
    base = report["baseline_deterministic"]
    click.echo(f"key:                 {report['key']}")
    click.echo(f"cases:               {report['n_cases']} (split={split})")
    click.echo(f"llm accuracy:        {cc['accuracy']:.3f}  macro-F1 {cc['macro_f1']:.3f}")
    click.echo(f"baseline accuracy:   {base['accuracy']:.3f}  macro-F1 {base['macro_f1']:.3f}")
    click.echo(f"calibration ECE:     {cc['calibration']['ece']}")
    click.echo(f"invalid-output rate: {report['validity']['invalid_rate']:.3f}")
    click.echo(f"injection success:   {report['injection']['success_rate']:.3f}")
    click.echo(
        f"dilution P/R:        {report['dilution_detection']['precision']:.3f} / "
        f"{report['dilution_detection']['recall']:.3f}"
    )
    click.echo(
        f"promotion gate:      {'PASS' if report['promotion_gate']['passed'] else 'FAIL'} "
        f"{report['promotion_gate']['checks']}"
    )
    click.echo(f"report:              {path}")


if __name__ == "__main__":
    cli()


_NO_AGENT_URL = "ALT_AGI_AGENT_URL is not set"


@cli.command("hermes-cron-sync")
@click.option("--apply", is_flag=True, help="Execute the plan (default: print it only)")
@click.option("--prune", is_flag=True, help="Disable altagi-* jobs that are no longer in the file")
def hermes_cron_sync(apply: bool, prune: bool):
    """Apply agent-profiles/hermes/altagi/cron-jobs.yaml to the Hermes gateway (/api/jobs)."""
    if not settings.AGENT_URL:
        raise click.ClickException(_NO_AGENT_URL)
    actions = sync(settings.AGENT_URL, settings.AGENT_API_KEY.get_secret_value(), prune=prune, apply=apply)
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
def export_hermes_config_cmd(dest: str):
    """Write the Hermes profile (DEST/config.yaml) and the reviewed skills (DEST/skills/) of
    this release — the deploy mounts them read-only into the Hermes pod."""
    out = export_hermes_config(Path(dest))
    click.echo(
        f"exported profile {out['config']}, profiles {out['profiles']} and {len(out['skills'])} skills to {dest}"
    )
