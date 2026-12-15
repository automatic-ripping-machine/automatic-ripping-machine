"""Job listing, log streaming, and job abandonment commands for the ARM CLI."""

from __future__ import annotations

import json
import time
from typing import Any

import click
from rich.console import Console
from rich.table import Table

from arm.core.service import ArmService
from arm.models.job import JobState


def _resolve_status_filter(active: bool, failed: bool, success: bool, show_all: bool) -> str | None:
    selected = [
        value
        for enabled, value in (
            (active, JobState.IDLE.value),
            (failed, JobState.FAILURE.value),
            (success, JobState.SUCCESS.value),
            (show_all, "__all__"),
        )
        if enabled
    ]
    if len(selected) > 1:
        raise click.UsageError("Specify at most one of --active, --failed, --success, or --all.")
    if not selected or selected[0] == "__all__":
        return None
    return selected[0]


def _format_progress(job: dict[str, Any]) -> str:
    pct = job.get("progress_percent")
    if pct is None:
        return "-"
    return f"{float(pct):.1f}%"


@click.command("jobs")
@click.option("--active", is_flag=True, help="Show only active jobs.")
@click.option("--failed", is_flag=True, help="Show only failed jobs.")
@click.option("--success", is_flag=True, help="Show only successful jobs.")
@click.option("--all", "show_all", is_flag=True, help="Show all jobs (default).")
@click.option("--limit", type=int, default=50, show_default=True, help="Maximum number of jobs to show.")
@click.option("--json", "as_json", is_flag=True, help="Output job list as JSON.")
def jobs_cmd(
    active: bool,
    failed: bool,
    success: bool,
    show_all: bool,
    limit: int,
    as_json: bool,
) -> None:
    """List ARM jobs."""
    status_filter = _resolve_status_filter(active, failed, success, show_all)
    jobs = ArmService().list_jobs(status=status_filter, limit=limit)
    if as_json:
        click.echo(json.dumps(jobs, indent=2))
        return

    if not jobs:
        click.echo("No jobs found.")
        return

    console = Console()
    table = Table(title="ARM Jobs")
    table.add_column("ID", justify="right")
    table.add_column("Title")
    table.add_column("Status")
    table.add_column("Stage")
    table.add_column("Progress", justify="right")
    table.add_column("Disc")
    table.add_column("Started")

    for job in jobs:
        table.add_row(
            str(job.get("job_id", "")),
            str(job.get("title") or job.get("label") or "-"),
            str(job.get("status") or "-"),
            str(job.get("stage") or "-"),
            _format_progress(job),
            str(job.get("disctype") or "-"),
            str(job.get("start_time") or "-"),
        )
    console.print(table)


def _resolve_logfile(svc: ArmService, job_id_or_file: str) -> str:
    if job_id_or_file.isdigit():
        job = svc.get_job(int(job_id_or_file))
        if job is None:
            raise click.ClickException(f"Job {job_id_or_file} not found.")
        logfile = job.get("logfile")
        if not logfile:
            raise click.ClickException(f"Job {job_id_or_file} has no log file recorded.")
        return str(logfile)
    return job_id_or_file


@click.command("logs")
@click.argument("job_id_or_file")
@click.option("--follow", "-f", is_flag=True, help="Follow log output as new lines are written.")
@click.option("--arm-only", is_flag=True, help="Show only lines containing 'ARM:'.")
def logs_cmd(job_id_or_file: str, follow: bool, arm_only: bool) -> None:
    """View or follow the log file for a job ID or log filename."""
    svc = ArmService()
    logfile = _resolve_logfile(svc, job_id_or_file)
    mode = "armcat" if arm_only else "full"
    offset = 0
    file_id: str | None = None

    try:
        while True:
            try:
                chunk = svc.read_log_chunk(logfile, offset=offset, file_id=file_id, mode=mode)
            except (FileNotFoundError, ValueError) as exc:
                raise click.ClickException(str(exc)) from exc

            content = chunk.get("content", "")
            if content:
                click.echo(content, nl=False)

            next_offset = int(chunk.get("next_offset", offset))
            file_id = chunk.get("file_id")
            size = chunk.get("size")

            if not follow:
                if size is None or next_offset >= int(size) or (next_offset == offset and not chunk.get("rotated")):
                    break
            else:
                if next_offset == offset and not chunk.get("rotated"):
                    time.sleep(0.5)
            offset = next_offset
    except KeyboardInterrupt:
        return


@click.command("abandon")
@click.argument("job_id", type=int)
def abandon_cmd(job_id: int) -> None:
    """Abandon an active job, mark it failed, release its drive, and eject if configured."""
    if not ArmService().abandon_job(job_id):
        raise click.ClickException(f"Job {job_id} not found.")
    click.echo(f"Job {job_id} abandoned.")
