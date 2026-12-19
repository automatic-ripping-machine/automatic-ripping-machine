"""Optical disc hotplug watcher command for the ARM CLI."""

from __future__ import annotations

import logging
from pathlib import Path
import signal
import threading
from typing import Any

import click
import psutil

from arm.config.config import default_config_paths
from arm.core.locks import DriveLockedError, acquire_drive_lock
from arm.core.service import ArmService
from arm.os_platform import get_platform
from arm.os_platform.macos_watcher import watch_drives_polling

logger = logging.getLogger(__name__)


def _default_lock_dir() -> Path:
    """Return the default directory for per-drive flock files."""
    return default_config_paths().runtime_dir / "locks"


def _is_drive_busy(svc: ArmService, devpath: str, lock_dir: Path) -> bool:
    """Return True if a drive lock is held or an active job is running on devpath."""
    try:
        with acquire_drive_lock(devpath, lock_dir=lock_dir):
            pass
    except DriveLockedError:
        return True

    for drive in svc.list_drives():
        drive_dev = drive.get("devpath") or drive.get("mount")
        if drive_dev != devpath or not drive.get("processing"):
            continue
        current_job = drive.get("current_job") or {}
        pid = current_job.get("pid")
        if pid is not None:
            try:
                proc = psutil.Process(int(pid))
                if proc.status() == psutil.STATUS_ZOMBIE:
                    continue
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, ValueError):
                continue
        return True
    return False


def _install_stop_handlers(stop_event: threading.Event) -> dict[int, Any]:
    """Register SIGINT/SIGTERM handlers that set ``stop_event``."""
    previous: dict[int, Any] = {}

    def _handle(_signum: int, _frame: Any) -> None:
        stop_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        previous[sig] = signal.getsignal(sig)
        signal.signal(sig, _handle)
    return previous


def _restore_stop_handlers(previous: dict[int, Any]) -> None:
    """Restore previously installed signal handlers."""
    for sig, handler in previous.items():
        signal.signal(sig, handler)


def _start_web_ui_thread(svc: ArmService) -> None:
    """Start the ARM Flask web UI in a background daemon thread."""
    from waitress import serve

    import arm.runui as runui
    from arm.ui import create_app

    cfg = svc.get_config()
    port = int(cfg.get("WEBSERVER_PORT") or 8080)
    app = create_app()
    runui.startup(app)
    host = runui.get_host()
    thread = threading.Thread(
        target=lambda: serve(app, host=host, port=port, threads=40),
        name="arm-web-ui",
        daemon=True,
    )
    thread.start()
    click.echo(f"Started ARM Web UI on http://{host}:{port}")


def _ensure_drive_known(svc: ArmService, devpath: str) -> None:
    """Scan optical drives when a hotplugged devpath has no active DB row yet."""
    known = {
        str(d.get("devpath") or d.get("mount") or "")
        for d in svc.list_drives()
        if not d.get("stale")
    }
    if devpath not in known:
        svc.scan_drives()


@click.command("watch")
@click.option("--poll", is_flag=True, help="Poll optical drives instead of using native OS events.")
@click.option("--with-web", is_flag=True, help="Also run the ARM Web UI in the background.")
def watch_cmd(poll: bool, with_web: bool) -> None:
    """Watch optical drives for disc insertions and spawn ripper workers."""
    svc = ArmService()
    if with_web:
        _start_web_ui_thread(svc)

    stop_event = threading.Event()
    prev_handlers = _install_stop_handlers(stop_event)
    lock_dir = _default_lock_dir()

    events = watch_drives_polling(stop_event) if poll else get_platform().watch_drives(stop_event)
    click.echo("Watching optical drives for disc events...")
    try:
        for event in events:
            if stop_event.is_set():
                break
            if event.event_type not in ("inserted", "add", "change"):
                continue
            if _is_drive_busy(svc, event.devpath, lock_dir):
                click.echo(f"Skipping {event.devpath}: drive is already busy.")
                continue
            _ensure_drive_known(svc, event.devpath)
            pid = svc.start_rip(event.devpath)
            label = event.volume_name or "unnamed"
            click.echo(f"Disc inserted on {event.devpath} ({label}); started rip pid {pid}.")
    finally:
        stop_event.set()
        _restore_stop_handlers(prev_handlers)
