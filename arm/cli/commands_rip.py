"""Foreground optical disc rip command with Rich progress and clean signal teardown."""

from __future__ import annotations

from datetime import datetime
import json
import os
import re
import signal
import subprocess
import sys
import time
from typing import Any

import click
from rich.console import Console
from rich.progress import BarColumn, Progress, SpinnerColumn, TextColumn
from rich.table import Table

import arm.db as arm_db
from arm.core.service import ArmService
from arm.core.utils import terminate_process_tree
from arm.models.job import Job, JobState
from arm.models.system_drives import SystemDrives
from arm.os_platform import get_platform


def _is_empty_macos_placeholder(devpath: str) -> bool:
    """Return True if ``devpath`` is a macOS empty-tray placeholder without a /dev/diskN node."""
    return devpath.startswith(("drutil:", "ioreg:"))


def _pick_drive_devpath(drives: list[dict[str, Any]], drive: str | None) -> str:
    if drive is not None:
        if drive.isdigit():
            drive_id = int(drive)
            for item in drives:
                if item.get("drive_id") == drive_id:
                    devpath = str(item.get("mount") or item.get("devpath") or "")
                    if devpath:
                        return devpath
            raise click.ClickException(f"Drive {drive} not found.")
        return drive

    available = [item for item in drives if not item.get("stale")]
    if not available:
        raise click.ClickException("No optical drives found. Specify a drive or run 'arm drives --scan'.")
    if len(available) > 1:
        raise click.ClickException("Multiple optical drives found. Specify a drive ID or device path.")
    devpath = str(available[0].get("mount") or available[0].get("devpath") or "")
    if not devpath:
        raise click.ClickException("Selected drive has no device path.")
    return devpath


def _resolve_drive_devpath(svc: ArmService, drive: str | None) -> str:
    drives = svc.list_drives()
    devpath = _pick_drive_devpath(drives, drive)
    if _is_empty_macos_placeholder(devpath):
        drives = svc.scan_drives()
        devpath = _pick_drive_devpath(drives, drive)
    elif drive is not None and not drive.isdigit():
        norm_target = _normalize_devpath(devpath)
        known = {_normalize_devpath(str(item.get("mount") or item.get("devpath") or "")) for item in drives}
        if norm_target not in known:
            svc.scan_drives()
    if _is_empty_macos_placeholder(devpath):
        raise click.ClickException("No disc inserted in drive (tray is empty). Insert a disc and try again.")
    return devpath


def _normalize_devpath(devpath: str | None) -> str:
    if not devpath:
        return ""
    raw = devpath.strip()
    if not raw.startswith("/dev/"):
        raw = f"/dev/{raw}"
    return re.sub(r"^(/dev/)r(disk\d+(?:s\d+)?)$", r"\1\2", raw)


def _spawn_rip_process(
    devpath: str,
    mode: str | None,
    skip_transcode: bool,
    no_eject: bool,
    suppress_output: bool = True,
) -> subprocess.Popen:
    cmd = [sys.executable, "-m", "arm.ripper.main", "-d", devpath]
    env = os.environ.copy()
    if mode is not None:
        norm_mode = mode.lower()
        if norm_mode in ("auto", "manual"):
            env["ARM_DRIVE_MODE"] = norm_mode
        elif norm_mode in ("mkv", "backup", "backup_dvd"):
            env["ARM_RIPMETHOD"] = norm_mode
    if skip_transcode:
        env["ARM_SKIP_TRANSCODE"] = "true"
    if no_eject:
        env["ARM_AUTO_EJECT"] = "false"
    kwargs: dict[str, Any] = {"env": env}
    if suppress_output:
        kwargs["stdout"] = subprocess.DEVNULL
        kwargs["stderr"] = subprocess.DEVNULL
    return subprocess.Popen(cmd, **kwargs)


def _install_signal_handlers() -> dict[int, Any]:
    previous: dict[int, Any] = {}

    def _handle_signal(_signum: int, _frame: Any) -> None:
        raise KeyboardInterrupt()

    for sig in (signal.SIGINT, signal.SIGTERM):
        previous[sig] = signal.getsignal(sig)
        signal.signal(sig, _handle_signal)
    return previous


def _restore_signal_handlers(previous: dict[int, Any]) -> None:
    for sig, handler in previous.items():
        signal.signal(sig, handler)


def _find_latest_job_for_rip(
    svc: ArmService,
    devpath: str,
    pid: int | None,
    pre_spawn_max_id: int = 0,
) -> dict[str, Any] | None:
    jobs = svc.list_jobs(limit=10)
    if pid is not None:
        for job in jobs:
            if job.get("pid") == pid:
                return job
    target = _normalize_devpath(devpath)
    for job in jobs:
        if _normalize_devpath(job.get("devpath")) != target:
            continue
        is_finished = bool(job.get("finished")) or job.get("status") in (
            JobState.SUCCESS.value,
            JobState.FAILURE.value,
        )
        if not is_finished or int(job.get("job_id") or 0) > pre_spawn_max_id:
            return job
    return None


def _prompt_manual_tracks(svc: ArmService, job: dict[str, Any], console: Console) -> None:
    tracks = job.get("tracks") or []
    if not tracks:
        return
    table = Table(title=f"Manual Track Selection (Job {job['job_id']})")
    table.add_column("ID", justify="right")
    table.add_column("Track #")
    table.add_column("Length (s)", justify="right")
    table.add_column("Main")
    table.add_column("Filename")

    all_ids: list[int] = []
    for track in tracks:
        tid = int(track["track_id"])
        all_ids.append(tid)
        table.add_row(
            str(tid),
            str(track.get("track_number") or "-"),
            str(track.get("length") or 0),
            "yes" if track.get("main_feature") else "no",
            str(track.get("filename") or track.get("basename") or "-"),
        )
    console.print(table)

    raw = click.prompt("Select track IDs to rip (comma-separated, or 'all')", default="all")
    if raw.strip().lower() == "all":
        selected_ids = all_ids
    else:
        selected_ids = [int(part.strip()) for part in raw.split(",") if part.strip().isdigit()]
    svc.select_tracks(int(job["job_id"]), selected_ids)


def _cleanup_interrupted_rip(
    svc: ArmService,
    devpath: str,
    pid: int | None,
    no_eject: bool,
) -> None:
    terminate_process_tree(pid)
    auto_eject = False if no_eject else bool(svc.get_config().get("AUTO_EJECT"))
    norm_devpath = _normalize_devpath(devpath)

    with arm_db.session_scope() as session:
        job = None
        if pid is not None:
            job = session.query(Job).filter(Job.pid == pid).order_by(Job.job_id.desc()).first()
        if job is None:
            candidates = (
                session.query(Job)
                .filter(~Job.finished)
                .order_by(Job.job_id.desc())
                .all()
            )
            for candidate in candidates:
                if _normalize_devpath(candidate.devpath) == norm_devpath:
                    job = candidate
                    break

        if job is not None:
            if job.pid and job.pid != pid:
                terminate_process_tree(job.pid)
            job.status = JobState.FAILURE.value
            job.stop_time = datetime.now()
            if not job.errors:
                job.errors = "Interrupted by user"

        drive = (job.drive if job is not None else None) or (
            session.query(SystemDrives).filter_by(mount=norm_devpath).first()
            or session.query(SystemDrives).filter_by(mount=devpath).first()
        )
        if drive is not None:
            drive.release_current_job()

        already_ejected = bool(job.ejected) if job is not None else False
        if auto_eject and not already_ejected:
            try:
                if get_platform().eject(devpath, mode="eject") and job is not None:
                    job.ejected = True
            except (ModuleNotFoundError, NotImplementedError, OSError):
                pass


def _poll_rip_loop(
    svc: ArmService,
    proc: subprocess.Popen,
    devpath: str,
    mode: str | None,
    as_json: bool,
    console: Console,
    pre_spawn_max_id: int = 0,
) -> int:
    prompted_jobs: set[int] = set()
    if as_json:
        while proc.poll() is None:
            time.sleep(0.5)
        return int(proc.wait() or 0)

    def _is_manual(job_dict: dict[str, Any]) -> bool:
        return mode == "manual" or bool(job_dict.get("manual_mode"))

    with Progress(
        SpinnerColumn(),
        TextColumn("[bold]{task.description}"),
        BarColumn(),
        TextColumn("{task.percentage:>5.1f}%"),
        TextColumn("{task.fields[eta]}"),
        console=console,
    ) as progress:
        task_id = progress.add_task(f"Ripping {devpath}", total=100.0, eta="")
        while proc.poll() is None:
            job = _find_latest_job_for_rip(svc, devpath, getattr(proc, "pid", None), pre_spawn_max_id)
            if job is not None:
                stage = job.get("stage") or job.get("status") or "working"
                pct = float(job.get("progress_percent") or 0.0)
                eta = f"ETA {job['eta']}" if job.get("eta") else ""
                progress.update(task_id, completed=pct, description=f"{devpath}: {stage}", eta=eta)
                if _is_manual(job) and job.get("status") == JobState.MANUAL_WAIT_STARTED.value:
                    jid = int(job["job_id"])
                    if jid not in prompted_jobs and job.get("tracks"):
                        prompted_jobs.add(jid)
                        progress.stop()
                        _prompt_manual_tracks(svc, job, console)
                        progress.start()
            time.sleep(0.5)
        rc = int(proc.wait() or 0)
        if rc == 0:
            progress.update(task_id, completed=100.0, eta="")
    return rc


@click.command("rip")
@click.argument("drive", required=False, default=None)
@click.option(
    "--mode",
    type=click.Choice(["auto", "manual", "backup", "backup_dvd", "mkv"], case_sensitive=False),
    default=None,
    help="Override rip mode for this run.",
)
@click.option("--skip-transcode", is_flag=True, help="Skip HandBrake transcoding after ripping.")
@click.option("--no-eject", is_flag=True, help="Do not eject the disc when finished or interrupted.")
@click.option("--json", "as_json", is_flag=True, help="Output final rip summary as JSON.")
def rip_cmd(
    drive: str | None,
    mode: str | None,
    skip_transcode: bool,
    no_eject: bool,
    as_json: bool,
) -> None:
    """Run a foreground disc rip on DRIVE (or the sole detected drive)."""
    svc = ArmService()
    devpath = _resolve_drive_devpath(svc, drive)
    norm_mode = mode.lower() if mode is not None else None
    console = Console(stderr=as_json)
    existing_jobs = svc.list_jobs(limit=1)
    pre_spawn_max_id = int(existing_jobs[0]["job_id"]) if existing_jobs else 0

    proc = _spawn_rip_process(devpath, norm_mode, skip_transcode, no_eject)
    prev_handlers = _install_signal_handlers()
    try:
        rc = _poll_rip_loop(svc, proc, devpath, norm_mode, as_json, console, pre_spawn_max_id)
    except KeyboardInterrupt as exc:
        _cleanup_interrupted_rip(svc, devpath, getattr(proc, "pid", None), no_eject)
        wait_fn = getattr(proc, "wait", None)
        if callable(wait_fn):
            try:
                wait_fn(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        raise click.ClickException("Rip interrupted.") from exc
    finally:
        _restore_signal_handlers(prev_handlers)

    job = _find_latest_job_for_rip(svc, devpath, getattr(proc, "pid", None), pre_spawn_max_id)
    if as_json:
        click.echo(json.dumps({"devpath": devpath, "exit_code": rc, "job": job}, indent=2))
    if rc != 0:
        raise click.ClickException(f"Rip failed with exit code {rc}.")
